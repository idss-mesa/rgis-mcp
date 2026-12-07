"""GstoreClient against the recorded GSToRE fixtures (no network)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from rgis_mcp.context import UpstreamStats
from rgis_mcp.errors import RgisApiError, ToolError, map_api_error
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.client import GstoreClient, endpoint_label, ows_exception, user_agent
from rgis_mcp.sanitize import LEAK_MARKERS
from tests.conftest import FakeTime
from tests.fixture_router import (
    BASE,
    IMAGE_LAYER,
    IMAGE_UUID,
    MISSING_UUID,
    VECTOR_TYPENAME,
    VECTOR_UUID,
    FixtureRouter,
    Reply,
    key_for,
)

MakeClient = Callable[..., GstoreClient]
SEARCH_URL = BASE + "search/datasets.json"
VECTOR_1 = {"taxonomy": "vector", "limit": 1}


def stats(limit: int | None = 8) -> UpstreamStats:
    return UpstreamStats(max_requests=limit)


def search_key(**params: object) -> str:
    return key_for("GET", SEARCH_URL, {"version": "3", **{k: str(v) for k, v in params.items()}})


# --------------------------------------------------------------------------- basics


def test_user_agent_and_labels() -> None:
    assert user_agent().startswith("rgis-mcp/") and "github.com/idss-mesa/rgis-mcp" in user_agent()
    assert user_agent("ops\n team ").endswith(" ops team")
    assert user_agent("   ") == user_agent()
    assert (
        endpoint_label("get", "https://GSTORE.unm.edu/apps/rgis/folders.json?x=1#y")
        == "GET gstore.unm.edu/apps/rgis/folders.json"
    )
    assert (
        endpoint_label("head", "https://Gstore.EDACNM.org/apps/rgis/folders.json")
        == "HEAD gstore.edacnm.org/apps/rgis/folders.json"
    )


def test_ows_exception_detection() -> None:
    report = (
        b'<?xml version="1.0"?>\n<ows:ExceptionReport xmlns:ows="x"><ows:Exception>'
        b"<ows:ExceptionText>WFS Server does not support VERSION 2.0.0</ows:ExceptionText>"
        b"</ows:Exception></ows:ExceptionReport>"
    )
    assert ows_exception(report) == "WFS Server does not support VERSION 2.0.0"
    legacy = b"<ServiceExceptionReport><ServiceException>msWMSLoadGetMapParams(): bad"
    assert ows_exception(legacy + b"</ServiceException></ServiceExceptionReport>")
    caps = b'<?xml version="1.0"?><WMT_MS_Capabilities><Exception><Format>x</Format></Exception>'
    assert ows_exception(caps) is None
    assert ows_exception(b"\x89PNG\r\n") is None


async def test_search_sends_version_3_and_caches(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    client = make_client()
    s = stats()
    body = await client.get_json(ep.SEARCH_DATASETS, stats=s, params=VECTOR_1, required=("total",))
    assert body["total"] == 956 and body["results"][0]["uuid"] == VECTOR_UUID
    assert router.keys() == [search_key(taxonomy="vector", limit=1)]
    assert s.requests == 1 and s.backend == "gstore"
    assert s.endpoints == ["GET gstore.edacnm.org/apps/rgis/search/datasets.json"]
    again = await client.get_json(ep.SEARCH_DATASETS, stats=s, params=VECTOR_1)
    assert again == body and s.requests == 1 and s.cache_hits == 1
    assert len(router.calls) == 1


async def test_caller_cannot_override_fixed_version(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    client = make_client()
    await client.get_json(
        ep.SEARCH_DATASETS, stats=stats(), params={**VECTOR_1, "version": "2"}, use_cache=False
    )
    assert "version=3" in router.keys()[0] and "version=2" not in router.keys()[0]


async def test_none_params_are_dropped(make_client: MakeClient, router: FixtureRouter) -> None:
    client = make_client()
    await client.get_json(
        ep.SEARCH_DATASETS, stats=stats(), params={**VECTOR_1, "title": None}, use_cache=False
    )
    assert router.keys() == [search_key(taxonomy="vector", limit=1)]


async def test_drift_is_detected_and_not_cached(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    client = make_client()
    with pytest.raises(RgisApiError) as info:
        await client.get_json(
            ep.SEARCH_DATASETS, stats=stats(), params=VECTOR_1, required=("total", "facets")
        )
    assert info.value.kind == "drift" and info.value.missing == ["facets"]
    with pytest.raises(RgisApiError):
        await client.get_json(ep.SEARCH_DATASETS, stats=stats(), params=VECTOR_1, expect=list)
    assert len(router.calls) == 2  # neither failure was cached


async def test_not_json_is_a_decode_error(make_client: MakeClient, router: FixtureRouter) -> None:
    router.inject(Reply(200, b"{truncated", "application/json"))
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.FOLDERS, stats=stats())
    assert info.value.kind == "decode"


# --------------------------------------------------------------------------- errors


RAW_520 = (
    b"<html><head><title>520 Unknown Error</title></head><body><h1>520 Unknown Error</h1>"
    b'<p>{"error":"SearchPhaseExecutionException[Failed to execute phase [query], all shards '
    b"failed; shardFailures {[xO-4_6hnQ6mFLV0H4pIZNg][gstore][2]: RemoteTransportException"
    b"[[node][inet[/10.20.30.40:9300]][search/phase/query]]; nested: SearchParseException["
    b'Parse Failure [No mapping found for [date_added] in order to sort on]]; }]"}</p>'
    b"<p>/geodata/rgis/lidar/abc.tif</p></body></html>"
)


async def test_html_404_maps_to_not_found(make_client: MakeClient, router: FixtureRouter) -> None:
    router.inject(
        Reply(
            404,
            b"<html><body><h1>404 Not Found</h1><p>at /geodata/x/y</p></body></html>",
            "text/html",
        )
    )
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.SERVICES, stats=stats(), parts={"uuid": MISSING_UUID})
    exc = info.value
    assert exc.status == 404 and exc.detail == "404 Not Found at <path>"
    err = map_api_error(exc, entity="dataset", identifier=MISSING_UUID)
    assert err.code == "not_found" and MISSING_UUID in err.message


async def test_recorded_404_fixture_maps_to_not_found(make_client: MakeClient) -> None:
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.SERVICES, stats=stats(), parts={"uuid": MISSING_UUID})
    assert map_api_error(info.value).code == "not_found"


async def test_raw_520_is_sanitized_by_the_client(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(Reply(520, RAW_520, "text/html"))
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.SEARCH_DATASETS, stats=stats(), params=VECTOR_1)
    assert len(router.calls) == 1, "a 520 must never be retried"
    exc = info.value
    text = f"{exc} {exc.detail} {map_api_error(exc).to_payload()}"
    for marker in (*LEAK_MARKERS, "xO-4_6hn", "gstore][", "10.20.30.40", "date_added", "<p>"):
        assert marker not in text, marker
    assert map_api_error(exc).code == "upstream_error"


async def test_recorded_520_fixture_is_not_retried(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    with pytest.raises(RgisApiError):
        await make_client().get_json(
            ep.GAZETTEER,
            stats=stats(),
            parts={"name": "nm_places"},
            params={"query": "x", "limit": 1},
        )
    assert len(router.calls) == 1


async def test_large_error_bodies_keep_their_status(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    big = b"<html>" + b"x" * 70_000 + b"</html>"
    router.inject(Reply(404, big, "text/html"))
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.SERVICES, stats=stats(), parts={"uuid": MISSING_UUID})
    assert info.value.kind == "http" and map_api_error(info.value).code == "not_found"
    router.inject(Reply(429, big, "text/plain", {"retry-after": "9"}))
    with pytest.raises(RgisApiError) as info:
        await make_client(max_attempts=1).get_json(ep.FOLDERS, stats=stats())
    err = map_api_error(info.value)
    assert err.code == "rate_limited" and err.details["retryAfterSeconds"] == 9


async def test_ows_exception_with_http_200(make_client: MakeClient, router: FixtureRouter) -> None:
    # v0.2: the client no longer sends WFS 2.0.0 (D5 parameter rules), so the recorded
    # 2.0.0 ExceptionReport is served for an allowed request instead.
    recorded = {
        "SERVICE": "WFS",
        "VERSION": "2.0.0",
        "REQUEST": "GetFeature",
        "TYPENAMES": VECTOR_TYPENAME,
        "COUNT": "1",
    }
    url = BASE + f"datasets/{VECTOR_UUID}/services/ogc/wfs"
    entry = router.manifest[key_for("GET", url, recorded)]
    body = (Path(__file__).parents[1] / "fixtures" / entry["file"]).read_bytes()
    params = {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": VECTOR_TYPENAME,
        "MAXFEATURES": "1",
    }
    router.add(key_for("GET", url, params), Reply(200, body, "text/xml"))
    s = stats()
    with pytest.raises(RgisApiError) as info:
        await make_client().get_text(ep.WFS, stats=s, parts={"uuid": VECTOR_UUID}, params=params)
    assert info.value.kind == "ows" and "2.0.0" in info.value.detail
    assert map_api_error(info.value).code == "upstream_error"
    assert s.backend == "ogc"


async def test_body_cap(make_client: MakeClient) -> None:
    client = make_client(max_response_bytes=2048)
    with pytest.raises(RgisApiError) as info:
        await client.get_json(ep.FOLDERS, stats=stats())
    assert info.value.kind == "decode" and "cap" in info.value.detail


# --------------------------------------------------------------------------- retries


async def test_503_is_retried_once(
    make_client: MakeClient, router: FixtureRouter, fake: FakeTime
) -> None:
    router.inject(Reply(503, b"busy", "text/plain"))
    s = stats()
    body = await make_client().get_json(ep.SEARCH_DATASETS, stats=s, params=VECTOR_1)
    assert body["total"] == 956
    assert s.requests == 2 and len(router.calls) == 2 and fake.sleeps


async def test_429_honours_retry_after(
    make_client: MakeClient, router: FixtureRouter, fake: FakeTime
) -> None:
    router.inject(Reply(429, b"slow down", "text/plain", {"retry-after": "7"}))
    await make_client().get_json(ep.SEARCH_DATASETS, stats=stats(), params=VECTOR_1)
    assert len(router.calls) == 2
    assert any(abs(sl - 7) < 0.01 for sl in fake.sleeps)


async def test_network_errors_exhaust_attempts(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(httpx.ConnectError, times=2)
    s = stats()
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.FOLDERS, stats=s)
    assert info.value.kind == "transport" and s.requests == 2
    assert map_api_error(info.value).code == "upstream_unavailable"


# --------------------------------------------------------------------------- budget


async def test_call_budget(make_client: MakeClient, router: FixtureRouter) -> None:
    client = make_client()
    s = stats(limit=1)
    await client.get_json(ep.SEARCH_DATASETS, stats=s, params=VECTOR_1)
    with pytest.raises(ToolError) as info:
        await client.get_json(ep.FOLDERS, stats=s)
    assert info.value.code == "call_budget_exceeded"
    assert len(router.calls) == 1, "no request may be sent past the budget"
    # A cache hit costs nothing.
    await client.get_json(ep.SEARCH_DATASETS, stats=s, params=VECTOR_1)


async def test_retries_count_against_the_budget(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(Reply(503, b"busy", "text/plain"))
    with pytest.raises(ToolError) as info:
        await make_client().get_json(ep.FOLDERS, stats=stats(limit=1))
    assert info.value.code == "call_budget_exceeded" and len(router.calls) == 1


async def test_background_work_has_no_budget(make_client: MakeClient) -> None:
    client = make_client()
    s = stats(limit=None)
    await client.get_json(ep.FOLDERS, stats=s, use_cache=False)
    await client.get_json(ep.FOLDERS, stats=s, use_cache=False)
    assert s.requests == 2


# --------------------------------------------------------------------------- redirects


async def test_redirect_on_the_allow_list_is_followed(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(Reply(302, b"", "", {"location": BASE + "folders.json"}))
    s = stats()
    body = await make_client().get_json(ep.CATEGORIES, stats=s, use_cache=False)
    assert isinstance(body, dict) and "children" in body
    assert s.requests == 2


async def test_off_list_redirect_is_refused_without_echoing_location(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(Reply(301, b"", "", {"location": "https://10.20.30.40/geodata/rgis/x.tif"}))
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.FOLDERS, stats=stats())
    assert len(router.calls) == 1
    text = f"{info.value} {info.value.detail} {map_api_error(info.value).to_payload()}"
    assert "10.20.30.40" not in text and "geodata" not in text
    assert "outside the allow-list" in info.value.detail


async def test_redirect_loop_is_bounded(make_client: MakeClient, router: FixtureRouter) -> None:
    router.inject(Reply(302, b"", "", {"location": BASE + "folders.json"}), times=5)
    with pytest.raises(RgisApiError) as info:
        await make_client(max_redirects=2).get_json(ep.FOLDERS, stats=stats())
    assert "redirect" in info.value.detail and len(router.calls) == 3


# --------------------------------------------------------------------------- other reads


async def test_png_is_cached_in_memory_only(make_client: MakeClient, tmp_path: Path) -> None:
    disk = tmp_path / "png-cache"
    client = make_client(disk=disk)
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.1.1",
        "REQUEST": "GetMap",
        "LAYERS": IMAGE_LAYER,
        "STYLES": "",
        "SRS": "EPSG:4326",
        "BBOX": "-108.5,33.9,-108.4,34.0",
        "WIDTH": "64",
        "HEIGHT": "64",
        "FORMAT": "image/png",
    }
    s = stats()
    png = await client.get_bytes(ep.WMS, stats=s, parts={"uuid": IMAGE_UUID}, params=params)
    assert png.body.startswith(b"\x89PNG") and png.content_type == "image/png"
    again = await client.get_bytes(ep.WMS, stats=s, parts={"uuid": IMAGE_UUID}, params=params)
    assert again is png and s.requests == 1
    assert not (disk / "maps").exists()


async def test_head_reports_size_without_body(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    info = await make_client().head(
        ep.DOWNLOAD,
        stats=stats(),
        parts={"uuid": IMAGE_UUID, "name": IMAGE_LAYER, "kind": "original", "ext": "sid"},
    )
    assert info["contentLength"] == "23714807719"
    assert router.calls[0].method == "HEAD"


async def test_metadata_xml_survives_a_restart_via_disk(
    make_client: MakeClient, router: FixtureRouter, tmp_path: Path
) -> None:
    disk = tmp_path / "disk"
    parts = {"uuid": VECTOR_UUID, "standard": "FGDC-STD-001-1998", "fmt": "xml"}
    first = await make_client(disk=disk).get_text(ep.METADATA, stats=stats(), parts=parts)
    assert "<metadata" in first
    s = stats()
    second = await make_client(disk=disk).get_text(ep.METADATA, stats=s, parts=parts)
    assert second == first and s.requests == 0 and s.cache_hits == 1
    assert len(router.calls) == 1


async def test_stale_if_error(
    make_client: MakeClient, router: FixtureRouter, fake: FakeTime
) -> None:
    client = make_client(max_attempts=1)
    await client.get_json(ep.FOLDERS, stats=stats())
    fake.advance(86_400 + 1)
    router.inject(Reply(503, b"down", "text/plain"))
    s = stats()
    body = await client.get_json(ep.FOLDERS, stats=s)
    assert "children" in body and s.stale_served == 1
    assert s.as_meta()["staleServed"] == 1


# --------------------------------------------------------------------------- breakers


async def test_520_opens_service_wide_breaker(
    make_client: MakeClient, router: FixtureRouter, fake: FakeTime
) -> None:
    client = make_client()
    kw = {"parts": {"name": "nm_places"}, "params": {"query": "x", "limit": 1}}
    for _ in range(3):
        with pytest.raises(RgisApiError):
            await client.get_json(ep.GAZETTEER, stats=stats(), **kw)  # type: ignore[arg-type]
    with pytest.raises(ToolError) as info:
        await client.get_json(ep.GAZETTEER, stats=stats(), **kw)  # type: ignore[arg-type]
    assert info.value.code == "upstream_unavailable"
    assert info.value.details["family"] == "gazetteer"
    assert len(router.calls) == 3
    status = {b.family: b for b in client.breaker_status()}
    assert status["gazetteer"].state == "open"
    # Other families are unaffected.
    await client.get_json(ep.FOLDERS, stats=stats())
    # After the cool-down one trial goes through; a success closes the breaker.
    fake.advance(121)
    await client.get_json(
        ep.GAZETTEER,
        stats=stats(),
        parts={"name": "nm_counties"},
        params={"query": "bernalillo", "limit": 5},
    )
    assert {b.family: b.state for b in client.breaker_status()}["gazetteer"] == "closed"


async def test_per_dataset_520_does_not_open_breaker(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    client = make_client()
    for _ in range(4):
        router.inject(Reply(520, b"<html>520 Unknown Error</html>", "text/html"))
        with pytest.raises(RgisApiError):
            await client.get_json(
                ep.SERVICES, stats=stats(), parts={"uuid": VECTOR_UUID}, use_cache=False
            )
    assert {b.family: b.state for b in client.breaker_status()}["records"] == "closed"


async def test_stale_value_served_while_breaker_open(
    make_client: MakeClient, router: FixtureRouter, fake: FakeTime
) -> None:
    client = make_client(max_attempts=1, breaker_failures=1)
    await client.get_json(ep.FOLDERS, stats=stats())
    fake.advance(86_401)
    router.inject(Reply(502, b"bad gateway", "text/plain"))
    s = stats()
    assert "children" in await client.get_json(ep.FOLDERS, stats=s)  # refresh fails: stale
    assert s.stale_served == 1
    s2 = stats()
    assert "children" in await client.get_json(ep.FOLDERS, stats=s2)  # breaker open: stale
    assert s2.requests == 0 and len(router.calls) == 2


def test_client_refuses_an_off_list_base() -> None:
    from rgis_mcp.config import UpstreamConfig

    cfg = UpstreamConfig()
    object.__setattr__(cfg, "base_url", "https://example.org/")
    with pytest.raises(ep.EndpointRefused):
        GstoreClient(cfg)


def test_route_keys_match_the_recorder() -> None:
    """The client and the recorder must build identical canonical keys."""
    from scripts.record_fixtures import scenario_keys

    assert search_key(taxonomy="vector", limit=1) in set(scenario_keys())


# --------------------------------------------------------------------------- review fixes


class _SlowBody(httpx.AsyncByteStream):
    def __init__(self, tracker: dict[str, int], fail: bool = False) -> None:
        self.tracker = tracker
        self.fail = fail

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        import asyncio

        self.tracker["now"] += 1
        self.tracker["peak"] = max(self.tracker["peak"], self.tracker["now"])
        try:
            yield b"{"
            await asyncio.sleep(0.01)
            if self.fail:
                raise httpx.ReadTimeout("stalled")
            yield b'"children": []}'
        finally:
            self.tracker["now"] -= 1


async def test_concurrency_slot_covers_the_body(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    import asyncio

    tracker = {"now": 0, "peak": 0}

    def slow(call: object) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "application/json"}, stream=_SlowBody(tracker)
        )

    client = make_client(max_concurrency=1)
    client._http._transport = httpx.MockTransport(slow)  # type: ignore[attr-defined]
    await asyncio.gather(
        *(client.get_json(ep.FOLDERS, stats=stats(None), use_cache=False) for _ in range(3))
    )
    assert tracker["peak"] == 1


async def test_body_read_failures_are_retried_and_counted(make_client: MakeClient) -> None:
    tracker = {"now": 0, "peak": 0}
    calls: list[int] = []

    def stalls(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200, headers={"content-type": "application/json"}, stream=_SlowBody(tracker, fail=True)
        )

    client = make_client()
    client._http._transport = httpx.MockTransport(stalls)  # type: ignore[attr-defined]
    s = stats()
    with pytest.raises(RgisApiError) as info:
        await client.get_json(ep.SEARCH_DATASETS, stats=s, params=VECTOR_1)
    assert info.value.kind == "transport" and len(calls) == 2 and s.requests == 2
    [breaker] = client.breaker_status()
    assert breaker.consecutive_failures == 2 and breaker.last_error == "ReadTimeout"


@pytest.mark.parametrize("family_route", ["wms", "head"])
async def test_maps_and_heads_are_never_retried(
    make_client: MakeClient, router: FixtureRouter, family_route: str
) -> None:
    router.inject(Reply(503, b"busy", "text/plain"), times=2)
    client = make_client()
    with pytest.raises(RgisApiError):
        if family_route == "wms":
            await client.get_bytes(
                ep.WMS, stats=stats(), parts={"uuid": IMAGE_UUID}, params={"REQUEST": "GetMap"}
            )
        else:
            await client.head(
                ep.DOWNLOAD,
                stats=stats(),
                parts={"uuid": IMAGE_UUID, "name": IMAGE_LAYER, "kind": "original", "ext": "sid"},
            )
    assert len(router.calls) == 1


async def test_head_reports_head_endpoints_only(make_client: MakeClient) -> None:
    client = make_client()
    parts = {"uuid": IMAGE_UUID, "name": IMAGE_LAYER, "kind": "original", "ext": "sid"}
    s = stats()
    await client.head(ep.DOWNLOAD, stats=s, parts=parts)
    s2 = stats()
    await client.head(ep.DOWNLOAD, stats=s2, parts=parts)
    for st in (s, s2):
        assert st.endpoints and all(e.startswith("HEAD ") for e in st.endpoints)
    assert s2.cache_hits == 1


def test_ows_root_regex_is_not_exponential() -> None:
    import time

    body = b"<?xml version='1.0'?>" + b"<!-- a -->" * 40 + b"<WMT_MS_Capabilities/>"
    started = time.perf_counter()
    assert ows_exception(body) is None
    assert time.perf_counter() - started < 0.2
    report = b"<!-- c -->" * 3 + b"<ServiceExceptionReport><ServiceException>x</ServiceException>"
    assert ows_exception(report) == "x"


# ---------------------------------------------------------------- charset (M4)


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        (
            {"content-type": "text/xml; charset=ISO-8859-1"},
            "Doña Ana".encode("latin-1"),
            "Doña Ana",
        ),
        (
            {"content-type": "text/xml"},
            b"<?xml version='1.0' encoding=\"ISO-8859-1\" ?><a>Espa\xf1ola</a>",
            "Española",
        ),
        ({}, "Española".encode(), "Española"),
        ({"content-type": "text/xml; charset=bogus-9"}, "ñ".encode(), "ñ"),
    ],
)
def test_fetched_text_honours_the_declared_charset(
    headers: dict[str, str], body: bytes, expected: str
) -> None:
    from rgis_mcp.gstore.client import Fetched

    assert expected in Fetched(body, 200, None, "wfs", headers).text
