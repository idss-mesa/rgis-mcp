"""Per-route query parameter rules (D4, D5): checked before any socket, on every hop.

The WFS takes only SERVICE, VERSION, REQUEST, TYPENAME, BBOX, MAXFEATURES and PROPERTYNAME
(names in any case); counts (RESULTTYPE=hits, WFS 1.1.0 only) use their own ``wfs-hits``
route. FILTER, FEATUREID, RESOURCEID and STARTINDEX are never sent. The feature stream
(``dataset.geojson``, E18) takes only ``limit`` (required, 1-51) and ``offset``, and its
redirects are never followed: a hop that dropped ``limit`` would stream the whole dataset.
"""

from __future__ import annotations

import typing
from collections.abc import Callable
from urllib.parse import parse_qsl, urlsplit

import pytest

from rgis_mcp.config import UpstreamConfig
from rgis_mcp.context import UpstreamStats
from rgis_mcp.errors import RgisApiError, map_api_error
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.client import CACHE_FAMILY, GstoreClient
from tests.fixture_router import BASE, VECTOR_TYPENAME, VECTOR_UUID, FixtureRouter, Reply

MakeClient = Callable[..., GstoreClient]
WFS_URL = BASE + f"datasets/{VECTOR_UUID}/services/ogc/wfs"
STREAM_URL = BASE + f"datasets/{VECTOR_UUID}/dataset.geojson"
GET_FEATURE = [
    ("SERVICE", "WFS"),
    ("VERSION", "1.0.0"),
    ("REQUEST", "GetFeature"),
    ("TYPENAME", VECTOR_TYPENAME),
    ("BBOX", "-106.7,35.05,-106.6,35.12"),
    ("MAXFEATURES", "5"),
]
HITS = [
    ("SERVICE", "WFS"),
    ("VERSION", "1.1.0"),
    ("REQUEST", "GetFeature"),
    ("TYPENAME", VECTOR_TYPENAME),
    ("BBOX", "-106.7,35.05,-106.6,35.12"),
    ("RESULTTYPE", "hits"),
]


def stats() -> UpstreamStats:
    return UpstreamStats(max_requests=8)


def _replace(params: list[tuple[str, str]], **changes: str | None) -> list[tuple[str, str]]:
    out = [(k, v) for k, v in params if k not in changes]
    return out + [(k, v) for k, v in changes.items() if v is not None]


# ------------------------------------------------------------------ check_params (pure)


@pytest.mark.parametrize(
    "params",
    [
        GET_FEATURE,
        _replace(GET_FEATURE, PROPERTYNAME="ADD_NUMBER,STR_NAME,msGeometry"),
        [("SERVICE", "WFS"), ("VERSION", "1.0.0"), ("REQUEST", "GetCapabilities")],
        [
            ("SERVICE", "WFS"),
            ("VERSION", "1.0.0"),
            ("REQUEST", "DescribeFeatureType"),
            ("TYPENAME", VECTOR_TYPENAME),
        ],
        # Names and enumerated values are case-insensitive on MapServer.
        [("service", "wfs"), ("version", "1.0.0"), ("request", "getcapabilities")],
    ],
)
def test_wfs_allows_what_the_tools_send(params: list[tuple[str, str]]) -> None:
    ep.check_params("wfs", params)


@pytest.mark.parametrize(
    "name", ["FILTER", "filter", "FeatureId", "RESOURCEID", "STARTINDEX", "startIndex"]
)
@pytest.mark.parametrize("family", ["wfs", "wfs-hits"])
def test_wfs_never_sends_the_broken_parameters(family: ep.Family, name: str) -> None:
    base = GET_FEATURE if family == "wfs" else HITS
    with pytest.raises(ep.EndpointRefused, match="never sent"):
        ep.check_params(family, [*base, (name, "1")])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"SORTBY": "NAME"}, "not allowed"),
        ({"SRSNAME": "EPSG:4326"}, "not allowed"),
        ({"OUTPUTFORMAT": "GML2"}, "not allowed"),
        ({"TYPENAMES": VECTOR_TYPENAME}, "not allowed"),
        ({"COUNT": "1"}, "not allowed"),
        ({"VERSION": "2.0.0"}, "not allowed"),
        ({"SERVICE": "WMS"}, "not allowed"),
        ({"REQUEST": "Transaction"}, "not allowed"),
        ({"RESULTTYPE": "results"}, "not allowed"),
        ({"MAXFEATURES": None}, "requires MAXFEATURES"),
        ({"MAXFEATURES": "0"}, "integer"),
        ({"MAXFEATURES": "1001"}, "integer"),
        ({"MAXFEATURES": "-1"}, "integer"),
        ({"MAXFEATURES": "5x"}, "integer"),
        ({"SERVICE": None}, "requires SERVICE"),
    ],
)
def test_wfs_refuses_anything_else(changes: dict[str, str | None], message: str) -> None:
    with pytest.raises(ep.EndpointRefused, match=message):
        ep.check_params("wfs", _replace(GET_FEATURE, **changes))


def test_a_parameter_given_twice_is_refused() -> None:
    with pytest.raises(ep.EndpointRefused, match="more than once"):
        ep.check_params("wfs", [*GET_FEATURE, ("bbox", "0,0,1,1")])


@pytest.mark.parametrize(
    "changes",
    [
        {"RESULTTYPE": None},
        {"VERSION": "1.0.0"},
        {"MAXFEATURES": "5"},
        {"PROPERTYNAME": "NAME"},
        {"TYPENAME": None},
    ],
)
def test_hits_route_is_a_count_only(changes: dict[str, str | None]) -> None:
    ep.check_params("wfs-hits", HITS)
    with pytest.raises(ep.EndpointRefused):
        ep.check_params("wfs-hits", _replace(HITS, **changes))


@pytest.mark.parametrize(
    "params",
    [[("limit", "1")], [("limit", "51")], [("limit", "3"), ("offset", "0")]],
)
def test_stream_allows_a_small_limit(params: list[tuple[str, str]]) -> None:
    ep.check_params("stream", params)
    ep.check_params("stream", [("limit", "3"), ("offset", str(ep.STREAM_MAX_OFFSET))])


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ([], "requires limit"),
        ([("offset", "2")], "requires limit"),
        ([("limit", "0")], "integer"),
        ([("limit", "52")], "integer"),
        ([("limit", "-1")], "integer"),
        ([("limit", "1e1")], "integer"),
        ([("limit", " 3")], "integer"),
        ([("limit", "3"), ("offset", "-1")], "integer"),
        ([("limit", "3"), ("offset", str(ep.STREAM_MAX_OFFSET + 1))], "integer"),
        # GSToRE ignores a spelling it does not know, so LIMIT would mean "no limit".
        ([("LIMIT", "3")], "not allowed"),
        ([("limit", "3"), ("bbox", "-107,34,-106,35")], "not allowed"),
        ([("limit", "3"), ("epsg", "4326")], "not allowed"),
        ([("limit", "3"), ("Limit", "4")], "more than once"),
    ],
)
def test_stream_refuses_a_missing_or_large_limit(
    params: list[tuple[str, str]], message: str
) -> None:
    with pytest.raises(ep.EndpointRefused, match=message):
        ep.check_params("stream", params)


def test_families_without_rules_pass_anything() -> None:
    ep.check_params("search", [("version", "3"), ("query", "x"), ("anything", "y")])
    assert ep.follows_redirects("search") and ep.follows_redirects("wfs")
    assert not ep.follows_redirects("stream")


def test_every_family_has_a_timeout_a_cache_entry_and_one_rule_set() -> None:
    client = GstoreClient(UpstreamConfig())
    for family in typing.get_args(ep.Family):
        assert client.timeout_for(family) > 0
        assert family in CACHE_FAMILY
    by_family: dict[str, set[int]] = {}
    for route in ep.ROUTES:
        by_family.setdefault(route.family, set()).add(id(route.rules))
    assert all(len(ids) == 1 for ids in by_family.values())
    assert {"geojson"} == ep.STREAM_FORMATS


def test_route_families_of_the_new_routes() -> None:
    assert ep.route_families(STREAM_URL) == {"stream"}
    assert ep.route_families(WFS_URL) == {"wfs", "wfs-hits"}
    # dataset.geojson has one dot: it is not a {name}.{kind}.{ext} download.
    assert "downloads-head" not in ep.route_families(STREAM_URL)


def test_recorded_fixtures_against_the_rules(router: FixtureRouter) -> None:
    """Every recorded WFS/stream key passes, except the D6 guard evidence and the 2.0.0 pin."""
    refused: list[str] = []
    for key in router.manifest:
        _method, _, url = key.partition(" ")
        families = ep.route_families("https://" + url)
        query = parse_qsl(urlsplit("https://" + url).query, keep_blank_values=True)
        checked = families & {"wfs", "wfs-hits", "stream"}
        accepted = []
        for family in checked:
            try:
                ep.check_params(family, query)
            except ep.EndpointRefused:
                continue
            accepted.append(family)
        if checked and not accepted:  # a count passes on wfs-hits only
            refused.append(key)
    assert refused, "the guard evidence fixtures should exist"
    for key in refused:
        assert "STARTINDEX=" in key or "VERSION=2.0.0" in key, key


# ------------------------------------------------------------------ the client


async def test_client_refuses_before_any_socket(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    client = make_client()
    s = stats()
    with pytest.raises(ep.EndpointRefused):
        await client.get_text(
            ep.WFS,
            stats=s,
            parts={"uuid": VECTOR_UUID},
            params={**dict(GET_FEATURE), "FILTER": "x"},
        )
    with pytest.raises(ep.EndpointRefused):
        await client.get_text(
            ep.WFS,
            stats=s,
            parts={"uuid": VECTOR_UUID},
            params={**dict(GET_FEATURE), "STARTINDEX": 4},
        )
    with pytest.raises(ep.EndpointRefused):
        await client.get_json(ep.STREAM, stats=s, parts={"uuid": VECTOR_UUID, "fmt": "geojson"})
    with pytest.raises(ep.EndpointRefused):
        await client.get_json(
            ep.STREAM, stats=s, parts={"uuid": VECTOR_UUID, "fmt": "geojson"}, params={"limit": 52}
        )
    with pytest.raises(ep.EndpointRefused):
        await client.request("GET", STREAM_URL + "?offset=3", family="stream", stats=s)
    with pytest.raises(ep.EndpointRefused):
        await client.request(
            "GET", WFS_URL, family="wfs", stats=s, params=[*GET_FEATURE, ("featureid", "a.1")]
        )
    assert router.calls == [] and s.requests == 0


def _redirect(location: str) -> Reply:
    return Reply(302, b"", "", {"location": location})


@pytest.mark.parametrize(
    "query",
    [
        "SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME=x&MAXFEATURES=5&FILTER=%3Cx%2F%3E",
        "SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME=x&MAXFEATURES=5&filter=a",
        "SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME=x&MAXFEATURES=5&FEATUREID=x.1",
        "SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=x&MAXFEATURES=5&STARTINDEX=4",
        # A hop that drops MAXFEATURES would return the whole layer.
        "SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME=x",
        "",
    ],
)
async def test_wfs_redirect_hop_is_checked(
    make_client: MakeClient, router: FixtureRouter, query: str
) -> None:
    router.inject(_redirect(f"/apps/rgis/datasets/{VECTOR_UUID}/services/ogc/wfs?{query}"))
    with pytest.raises(RgisApiError) as info:
        await make_client().request("GET", WFS_URL, family="wfs", stats=stats(), params=GET_FEATURE)
    assert len(router.calls) == 1  # the second hop never left the client
    assert "outside the allow-list" in info.value.detail
    assert "FILTER" not in str(map_api_error(info.value).to_payload())


async def test_wfs_redirect_with_allowed_parameters_is_followed(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    query = "service=WFS&version=1.0.0&request=GetFeature&typename=x&maxfeatures=5"
    router.inject(_redirect(f"/apps/rgis/datasets/{VECTOR_UUID}/services/ogc/wfs?{query}"))
    router.inject(Reply(200, b"<wfs:FeatureCollection xmlns:wfs='w'/>", "text/xml"))
    fetched = await make_client().request(
        "GET", WFS_URL, family="wfs", stats=stats(), params=GET_FEATURE
    )
    assert fetched.status == 200 and len(router.calls) == 2
    assert router.calls[1].url.endswith(query)


@pytest.mark.parametrize(
    "location",
    [
        f"/apps/rgis/datasets/{VECTOR_UUID}/dataset.geojson",  # limit dropped: whole dataset
        f"/apps/rgis/datasets/{VECTOR_UUID}/dataset.geojson?limit=3",  # even a valid hop
        f"/apps/rgis/datasets/{VECTOR_UUID}/roads.original.zip",
    ],
)
async def test_stream_redirects_are_never_followed(
    make_client: MakeClient, router: FixtureRouter, location: str
) -> None:
    router.inject(_redirect(location))
    s = stats()
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(
            ep.STREAM,
            stats=s,
            parts={"uuid": VECTOR_UUID, "fmt": "geojson"},
            params={"limit": 3},
            required=("features",),
        )
    assert len(router.calls) == 1 and s.requests == 1
    assert "redirect refused" in info.value.detail
    assert "dataset.geojson?limit" not in str(map_api_error(info.value).to_payload())


async def test_hits_redirect_hop_is_checked(make_client: MakeClient, router: FixtureRouter) -> None:
    hop = "SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=x&RESULTTYPE=results"
    router.inject(_redirect(f"/apps/rgis/datasets/{VECTOR_UUID}/services/ogc/wfs?{hop}"))
    with pytest.raises(RgisApiError):
        await make_client().request("GET", WFS_URL, family="wfs-hits", stats=stats(), params=HITS)
    assert len(router.calls) == 1


async def test_stream_json_rejects_nan_and_deep_nesting(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    client = make_client()
    parts = {"uuid": VECTOR_UUID, "fmt": "geojson"}
    router.inject(Reply(200, b'{"type":"FeatureCollection","features":[{"x":NaN}]}'))
    with pytest.raises(RgisApiError) as info:
        await client.get_json(
            ep.STREAM, stats=stats(), parts=parts, params={"limit": 2}, strict_numbers=True
        )
    assert info.value.kind == "decode"
    router.inject(Reply(200, b"[" * 100_000 + b"]" * 100_000))
    with pytest.raises(RgisApiError) as info:
        await client.get_json(ep.STREAM, stats=stats(), parts=parts, params={"limit": 4})
    assert info.value.kind == "decode"
    router.inject(Reply(200, b'{"features":[]}' + b" " * 5000))
    with pytest.raises(RgisApiError) as info:
        await client.get_json(
            ep.STREAM, stats=stats(), parts=parts, params={"limit": 5}, max_bytes=1024
        )
    assert info.value.kind == "decode" and "cap" in info.value.detail
