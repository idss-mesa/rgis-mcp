"""Every allow-listed GSToRE base (RESEARCH.md E28: the 2026-12 move to gstore.edacnm.org).

The new host and its rgis.unm.edu/gstoredev proxy, and the pre-move gstore.unm.edu and
rgis.unm.edu/gstore, serve the same GSToRE v3 app. Each is allow-listed and a valid
``upstream.base_url``; the default is the new host. Route matching works on all of them,
and a redirect may cross from one base to another only within the same route family.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable

import pytest

from rgis_mcp.config import GSTORE_BASE_URL, RGIS_PROXY_BASE_URL, Config
from rgis_mcp.context import UpstreamStats
from rgis_mcp.crosswalk import stac
from rgis_mcp.errors import RgisApiError
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.client import GstoreClient
from tests.fixture_router import VECTOR_UUID, FixtureRouter, Reply

MakeClient = Callable[..., GstoreClient]
NEW, PROXY, OLD, OLD_PROXY = ep.GSTORE_BASES


def test_bases_and_defaults() -> None:
    assert NEW == GSTORE_BASE_URL == "https://gstore.edacnm.org/apps/rgis/"
    assert PROXY == RGIS_PROXY_BASE_URL == "https://rgis.unm.edu/gstoredev/"
    assert (OLD, OLD_PROXY) == ("https://gstore.unm.edu/apps/rgis/", "https://rgis.unm.edu/gstore/")
    assert Config().upstream.base_url == NEW
    # The crosswalk keeps its own copy (D8: stdlib only); it must name the same bases.
    assert set(stac.KNOWN_BASES) == set(ep.GSTORE_BASES) and stac.GSTORE_BASE == NEW


@pytest.mark.parametrize("base", ep.GSTORE_BASES)
@pytest.mark.parametrize(
    ("route", "parts", "family"),
    [
        (ep.SEARCH_DATASETS, {}, "search"),
        (ep.FOLDERS, {}, "folders"),
        (ep.SERVICES, {"uuid": VECTOR_UUID}, "records"),
        (ep.WMS, {"uuid": VECTOR_UUID}, "wms"),
        (ep.WFS, {"uuid": VECTOR_UUID}, "wfs"),
        (
            ep.DOWNLOAD,
            {"uuid": VECTOR_UUID, "name": "a", "kind": "original", "ext": "zip"},
            "downloads-head",
        ),
        (ep.STREAM, {"uuid": VECTOR_UUID, "fmt": "geojson"}, "stream"),
    ],
)
def test_every_route_matches_on_every_base(
    base: str, route: ep.Route, parts: dict[str, str], family: ep.Family
) -> None:
    url = base + route.path(**parts)
    ep.check_url("GET", url)
    assert family in ep.route_families(url)
    assert ep.split_base(url) == (base, route.path(**parts))


@pytest.mark.parametrize(
    "url",
    [
        "https://gstore.edacnm.org/apps/epscor/search/datasets.json",
        "https://gstore.edacnm.org/apps/rgis/../epscor/x",
        "https://gstore.edacnm.org/apps/rgis/%2e%2e/admin",
        "https://gstore.edacnm.org:8443/apps/rgis/folders.json",
        "http://gstore.edacnm.org/apps/rgis/folders.json",
        "https://u:p@gstore.edacnm.org/apps/rgis/folders.json",
        "https://gstore.edacnm.org/apps/rgis/search/tileindexes.json",
        "https://rgis.unm.edu/gstoredevx/folders.json",
        "https://rgis.unm.edu/gstoredev",
        "https://rgis.edacnm.org/apps/rgis/folders.json",
        "https://edacnm.org/apps/rgis/folders.json",
        "https://gstore.edacnm.org.evil.example/apps/rgis/folders.json",
    ],
)
def test_new_hosts_keep_every_guard(url: str) -> None:
    with pytest.raises(ep.EndpointRefused):
        ep.check_url("GET", url)


def test_post_is_refused_on_the_new_host() -> None:
    with pytest.raises(ep.EndpointRefused):
        ep.check_url("POST", NEW + "folders.json")


@pytest.mark.parametrize(("source", "target"), list(itertools.permutations(ep.GSTORE_BASES, 2)))
def test_redirects_cross_bases_only_within_a_family(source: str, target: str) -> None:
    """Each direction between two bases: the same route follows, another family never."""
    del source  # check_redirect judges the target; the source names the original family
    ep.check_redirect("GET", "folders", target + "folders.json")
    ep.check_redirect("GET", "records", target + f"datasets/{VECTOR_UUID}/services.json")
    with pytest.raises(ep.EndpointRefused, match="leaves"):
        ep.check_redirect("GET", "folders", target + f"datasets/{VECTOR_UUID}/services.json")
    with pytest.raises(ep.EndpointRefused, match=r"leaves|download"):
        ep.check_redirect("GET", "records", target + f"datasets/{VECTOR_UUID}/a.original.zip")
    ep.check_redirect("HEAD", "downloads-head", target + f"datasets/{VECTOR_UUID}/a.original.zip")


@pytest.mark.parametrize(
    "target",
    [
        "https://example.org/apps/rgis/folders.json",
        "https://rgis.unm.edu/wp-json/folders.json",
        "https://gstore.edacnm.org/apps/epscor/folders.json",
        "http://gstore.edacnm.org/apps/rgis/folders.json",
    ],
)
def test_off_list_redirect_targets_are_refused(target: str) -> None:
    with pytest.raises(ep.EndpointRefused):
        ep.check_redirect("GET", "folders", target)


@pytest.mark.parametrize(
    ("source", "target"), [(NEW, OLD), (OLD, NEW), (NEW, PROXY), (PROXY, OLD_PROXY)]
)
async def test_client_follows_a_cross_base_redirect_in_the_same_family(
    make_client: MakeClient, router: FixtureRouter, source: str, target: str
) -> None:
    router.inject(Reply(301, b"", "", {"location": target + "folders.json"}))
    stats = UpstreamStats(max_requests=8)
    body = await make_client(base_url=source).get_json(ep.FOLDERS, stats=stats, use_cache=False)
    assert isinstance(body, dict) and "children" in body
    assert [c.url for c in router.calls] == [source + "folders.json", target + "folders.json"]
    assert stats.requests == 2


async def test_client_refuses_a_cross_base_redirect_into_another_family(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(Reply(302, b"", "", {"location": OLD + f"datasets/{VECTOR_UUID}/a.original.zip"}))
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.FOLDERS, stats=UpstreamStats(max_requests=8))
    assert "outside the allow-list" in info.value.detail and len(router.calls) == 1


async def test_client_refuses_an_off_list_hop_from_the_new_host(
    make_client: MakeClient, router: FixtureRouter
) -> None:
    router.inject(Reply(302, b"", "", {"location": "https://gstore.edacnm.org.example/apps/rgis/"}))
    with pytest.raises(RgisApiError) as info:
        await make_client().get_json(ep.FOLDERS, stats=UpstreamStats(max_requests=8))
    assert "outside the allow-list" in info.value.detail and len(router.calls) == 1
    assert "example" not in f"{info.value} {info.value.detail}"


@pytest.mark.parametrize("base", ep.GSTORE_BASES)
async def test_the_recordings_serve_every_base(
    make_client: MakeClient, router: FixtureRouter, base: str
) -> None:
    client = make_client(base_url=base)
    assert client.base_url == base
    body = await client.get_json(ep.FOLDERS, stats=UpstreamStats(max_requests=8))
    assert isinstance(body, dict) and "children" in body
    assert router.calls[-1].url == base + "folders.json"


@pytest.mark.parametrize("found_on", ep.GSTORE_BASES)
@pytest.mark.parametrize("base", ep.GSTORE_BASES)
def test_rebase_url_moves_links_on_any_base(found_on: str, base: str) -> None:
    tail = f"datasets/{VECTOR_UUID}/services/ogc/wms?SERVICE=WMS&REQUEST=GetCapabilities#x"
    assert ep.rebase_url(found_on + tail, base) == base + tail
    assert ep.rebase_url(found_on.replace(".edu", ".EDU") + "a%20b.xml", base) == base + "a%20b.xml"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/apps/rgis/folders.json",
        "http://gstore.unm.edu/apps/rgis/folders.json",
        "https://u:p@gstore.unm.edu/apps/rgis/folders.json",
        "https://gstore.unm.edu:8443/apps/rgis/folders.json",
        "https://gstore.unm.edu:bad/apps/rgis/folders.json",
        "https://gstore.unm.edu/apps/epscor/folders.json",
        "https://rgis.unm.edu/wp-json/",
        "not a url",
    ],
)
def test_rebase_url_leaves_other_urls_alone(url: str) -> None:
    assert ep.rebase_url(url, NEW) == url


@pytest.mark.parametrize("found_on", ep.GSTORE_BASES)
def test_downloads_on_any_base_are_rebuilt_on_the_configured_one(found_on: str) -> None:
    from types import SimpleNamespace
    from typing import Any

    from rgis_mcp.access.services import downloads_of

    base = OLD_PROXY

    def url(route: ep.Route, **parts: str) -> str:
        return base + route.path(**parts)

    ctx: Any = SimpleNamespace(gstore=SimpleNamespace(url=url))
    link = f"{found_on}datasets/{VECTOR_UUID}/NM911.original.zip"
    found, notes = downloads_of(ctx, {"downloads": [{"zip": link}]}, VECTOR_UUID)
    assert notes == [] and [d.url for d in found] == [
        f"{base}datasets/{VECTOR_UUID}/NM911.original.zip"
    ]


async def test_metadata_links_follow_the_configured_base(
    srv: object, router: FixtureRouter
) -> None:
    """NM911's FGDC (recorded on gstore.unm.edu) lists GSToRE links: shown on the new base."""
    from tests.helpers import call_ok

    out = await call_ok(srv, "rgis_get_dataset", {"uuid": VECTOR_UUID})  # type: ignore[arg-type]
    links = out["metadata"]["onlineLinks"]
    assert links and all(link.startswith(NEW) for link in links)


@pytest.mark.parametrize(
    "text",
    ["conn_10.20.30.40 failed", "server10.20.30.40", "addr=10.20.30.40x", "end 10.1.2.3."],
)
def test_sanitize_redacts_ipv4_glued_to_words(text: str) -> None:
    """Host-switch review #0: an IPv4 address next to a word character is still redacted."""
    from rgis_mcp.sanitize import sanitize

    out = sanitize(text)
    assert "10.20.30.40" not in out and "10.1.2.3" not in out and "<host>" in out


def test_sanitize_keeps_short_version_numbers() -> None:
    from rgis_mcp.sanitize import sanitize

    assert sanitize("ver 1.2.3 and 3.14") == "ver 1.2.3 and 3.14"
