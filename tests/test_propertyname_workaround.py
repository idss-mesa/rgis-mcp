"""The WFS PROPERTYNAME workaround (RESEARCH.md E30): ``upstream.wfs_propertyname``.

The relocated host answers every WFS GetFeature that carries PROPERTYNAME with HTTP 520,
so by default no request carries it: ``rgis_preview_features`` fetches full features and
selects the same fields locally, and the PLSS section lookup reads FRSTDIVID from full
attributes. With the switch on (the old host's behaviour) PROPERTYNAME is sent, and a 520
on such a request is retried once without it before any stream fallback.

Outputs of the default path are compared with the PROPERTYNAME path's on the recorded
county and NM911 fixtures: the old path is served the recorded PROPERTYNAME bodies, the new
one a "full" body built from the same recording (the other attributes, a per-feature
``gml:boundedBy`` and a geometry added) or the recorded full NM911 body. All hermetic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from rgis_mcp.access.gml import parse_feature_collection
from rgis_mcp.access.ogc import parse_describe_feature_type
from rgis_mcp.config import Config, UpstreamConfig, load_config
from rgis_mcp.context import UpstreamStats
from rgis_mcp.errors import RgisApiError
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.client import GstoreClient
from rgis_mcp.places import plss
from rgis_mcp.places.plss import build_table, section_probe_box, section_window_box
from rgis_mcp.places.plss_wfs import PROBE_MAX_FEATURES, WINDOW_MAX_FEATURES, section_params
from rgis_mcp.server import RgisServer
from rgis_mcp.tools.features import (
    PROPERTYNAME_OFF_NOTE,
    PROPERTYNAME_RETRY_NOTE,
    _auto_propertyname,
    _propertyname_refused,
)
from scripts import record_fixtures as rf
from tests.fixture_router import (
    BASE,
    FIXTURES,
    VECTOR_TYPENAME,
    VECTOR_UUID,
    FixtureRouter,
    Reply,
    key_for,
)
from tests.helpers import call_err, call_ok
from tests.test_plss import (
    SECTION_15_BOX,
    SECTION_URL,
    _dispatch,
    gml,
    probe_key,
    section_sample,
    synthetic_table,
    window_key,
    xml,
)

COUNTY_UUID = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
COUNTY_TYPENAME = "tl_2020_35_county20"
ABQ = [-106.70, 35.05, -106.60, 35.12]
ABQ_SENT = "-106.7,35.05,-106.6,35.12"
NM911_PN = "ADD_NUMBER,STR_NAME,msGeometry"
FAILED_520 = Reply(
    520, b"Unknown Error 'utf-8' codec can't decode byte 0xc0 in position 107", "text/plain"
)
#: A small polygon (inside the ABQ box) and its per-feature box, for widened county bodies.
_POLYGON = (
    '<gml:boundedBy><gml:Box srsName="EPSG:4326"><gml:coordinates>-106.69,35.06 '
    "-106.61,35.11</gml:coordinates></gml:Box></gml:boundedBy><ms:msGeometry>"
    '<gml:Polygon srsName="EPSG:4326"><gml:outerBoundaryIs><gml:LinearRing>'
    "<gml:coordinates>-106.69,35.06 -106.61,35.06 -106.61,35.11 -106.69,35.11 "
    "-106.69,35.06</gml:coordinates></gml:LinearRing></gml:outerBoundaryIs></gml:Polygon>"
    "</ms:msGeometry>"
)
#: A 200 OGC exception report, as MapServer sends one.
OGC_EXCEPTION = Reply(
    200,
    b"<ServiceExceptionReport><ServiceException>msWFSGetFeature(): bad"
    b"</ServiceException></ServiceExceptionReport>",
    "text/xml",
)
#: NM911 attributes the PROPERTYNAME request left out (real field names, made-up values).
_NM911_EXTRA = (
    "<ms:STRUCT_ID>0</ms:STRUCT_ID><ms:ADD_SUFFIX>59</ms:ADD_SUFFIX>"
    "<ms:MSAG_COMM>ALBUQUERQUE</ms:MSAG_COMM>"
)


def wfs_url(uuid: str) -> str:
    return BASE + f"datasets/{uuid}/services/ogc/wfs"


def wfs_key(uuid: str, **params: str) -> str:
    return key_for("GET", wfs_url(uuid), {"SERVICE": "WFS", "VERSION": "1.0.0", **params})


def get_feature_key(uuid: str, typename: str, max_features: int, **extra: str) -> str:
    return wfs_key(
        uuid,
        REQUEST="GetFeature",
        TYPENAME=typename,
        BBOX=ABQ_SENT,
        MAXFEATURES=str(max_features),
        **extra,
    )


def recorded_body(router: FixtureRouter, key: str) -> bytes:
    return (FIXTURES / router.manifest[key]["file"]).read_bytes()


def widen(body: bytes, typename: str, extra: str, *, geometry: bool) -> bytes:
    """``body`` as a request without PROPERTYNAME would answer it: the other attributes
    (and, for an attributes-only recording, a per-feature box and geometry) added."""
    head = f"<ms:{typename}>"
    added = (_POLYGON if geometry else "") + extra
    assert body.count(head.encode()) >= 1
    return body.replace(head.encode(), (head + added).encode("latin-1"))


def county_fields(router: FixtureRouter) -> list[str]:
    """The county layer's attribute fields, from the recorded DescribeFeatureType."""
    key = wfs_key(COUNTY_UUID, REQUEST="DescribeFeatureType", TYPENAME=COUNTY_TYPENAME)
    schema = parse_describe_feature_type(
        recorded_body(router, key).decode("iso-8859-1"), COUNTY_TYPENAME
    )
    auto = _auto_propertyname(schema)
    assert auto is not None
    return auto.split(",")


def sent_params(router: FixtureRouter) -> list[dict[str, str]]:
    return [{k.upper(): v for k, v in parse_qsl(urlsplit(c.url).query)} for c in router.calls]


def assert_no_propertyname(router: FixtureRouter) -> None:
    assert router.calls
    for params in sent_params(router):
        assert "PROPERTYNAME" not in params
        assert not {"FILTER", "FEATUREID", "STARTINDEX"} & set(params)


def same_output(old: dict[str, Any], new: dict[str, Any]) -> None:
    """The default path's result equals the PROPERTYNAME path's, plus its one note."""
    for name in ("features", "fields", "returned", "truncated", "partial", "typename", "bbox"):
        assert new.get(name) == old.get(name), name
    for name in ("geometryType", "nextBoxes", "count", "countStatus", "via", "areaApplied"):
        assert new.get(name) == old.get(name), name
    assert [n for n in new["notes"] if n != PROPERTYNAME_OFF_NOTE] == old["notes"]
    assert PROPERTYNAME_OFF_NOTE in new["notes"] and PROPERTYNAME_OFF_NOTE not in old["notes"]


# ====================================================================== config and client


def test_switch_is_off_by_default_and_names_the_bug() -> None:
    assert UpstreamConfig().wfs_propertyname is False
    assert Config().upstream.wfs_propertyname is False
    on = load_config(env={"RGIS_MCP_UPSTREAM__WFS_PROPERTYNAME": "true"})
    assert on.upstream.wfs_propertyname is True
    description = UpstreamConfig.model_fields["wfs_propertyname"].description or ""
    assert "520" in description and "E30" in description and "EDAC fixes" in description
    example = (Path(__file__).parents[1] / "config.yaml.example").read_text(encoding="utf-8")
    assert "wfs_propertyname: false" in example


async def test_client_refuses_propertyname_while_off(
    make_client: Callable[..., GstoreClient], router: FixtureRouter
) -> None:
    params = {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": VECTOR_TYPENAME,
        "BBOX": ABQ_SENT,
        "MAXFEATURES": "50",
        "propertyName": NM911_PN,  # any spelling
    }
    off = make_client()
    with pytest.raises(ep.EndpointRefused, match="PROPERTYNAME"):
        await off.get_text(
            ep.WFS, stats=UpstreamStats(max_requests=8), parts={"uuid": VECTOR_UUID}, params=params
        )
    assert router.calls == []
    # On, the same request goes out (the recorded old-host answer).
    params["PROPERTYNAME"] = params.pop("propertyName")
    on = make_client(wfs_propertyname=True)
    text = await on.get_text(
        ep.WFS, stats=UpstreamStats(max_requests=8), parts={"uuid": VECTOR_UUID}, params=params
    )
    assert "<ms:STR_NAME>" in text and len(router.calls) == 1


async def test_client_refuses_a_redirect_that_adds_propertyname(
    make_client: Callable[..., GstoreClient], router: FixtureRouter
) -> None:
    key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 5)
    target = wfs_url(VECTOR_UUID) + (
        "?SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME=x&MAXFEATURES=5"
        "&PROPERTYNAME=STR_NAME"
    )
    router.add(key, Reply(302, b"", "text/plain", headers={"Location": target}))
    client = make_client()
    with pytest.raises(RgisApiError):
        await client.get_text(
            ep.WFS,
            stats=UpstreamStats(max_requests=8),
            parts={"uuid": VECTOR_UUID},
            params=dict(parse_qsl(urlsplit("https://" + key.split(" ", 1)[1]).query)),
        )
    assert len(router.calls) == 1  # the hop was never followed


def _get_feature_params(**extra: str) -> dict[str, str | int | None]:
    return {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": VECTOR_TYPENAME,
        "BBOX": ABQ_SENT,
        "MAXFEATURES": "50",
        **extra,
    }


async def test_client_refuses_propertyname_even_when_its_answer_is_cached(
    make_client: Callable[..., GstoreClient], router: FixtureRouter
) -> None:
    """The cached-read guard (``_params``): a cached PROPERTYNAME answer is not served."""
    params = _get_feature_params(PROPERTYNAME=NM911_PN)
    client = make_client(wfs_propertyname=True)
    first = UpstreamStats(max_requests=8)
    await client.get_text(ep.WFS, stats=first, parts={"uuid": VECTOR_UUID}, params=params)
    assert len(router.calls) == 1
    again = UpstreamStats(max_requests=8)
    await client.get_text(ep.WFS, stats=again, parts={"uuid": VECTOR_UUID}, params=params)
    assert again.cache_hits == 1 and len(router.calls) == 1  # the answer is cached
    client.config.wfs_propertyname = False
    stats = UpstreamStats(max_requests=8)
    with pytest.raises(ep.EndpointRefused, match="PROPERTYNAME"):
        await client.get_text(ep.WFS, stats=stats, parts={"uuid": VECTOR_UUID}, params=params)
    assert stats.cache_hits == 0 and stats.requests == 0 and len(router.calls) == 1


async def test_request_refuses_propertyname_on_its_own(
    make_client: Callable[..., GstoreClient], router: FixtureRouter
) -> None:
    """The uncached guard (``request()``), reached directly, without ``_params``."""
    client = make_client()
    stats = UpstreamStats(max_requests=8)
    query = "&".join(f"{k}={v}" for k, v in _get_feature_params(PROPERTYNAME=NM911_PN).items())
    with pytest.raises(ep.EndpointRefused, match="PROPERTYNAME"):
        await client.request("GET", f"{wfs_url(VECTOR_UUID)}?{query}", family="wfs", stats=stats)
    with pytest.raises(ep.EndpointRefused, match="PROPERTYNAME"):
        await client.request(
            "GET",
            wfs_url(VECTOR_UUID),
            family="wfs",
            stats=stats,
            params=[(k, str(v)) for k, v in _get_feature_params(PropertyName="STR_NAME").items()],
        )
    assert router.calls == [] and stats.requests == 0


async def test_endpoint_status_and_cookbook_describe_the_workaround(srv: RgisServer) -> None:
    """E16 no longer claims previews send PROPERTYNAME; E30 is listed as worked around;
    the cookbook has one PROPERTYNAME bullet that does not say it works on the default host."""
    from rgis_mcp import resources

    ctx = srv.tool_context("resources/read")
    status = await resources.read_resource("rgis://reference/endpoint-status", ctx, server=srv)
    issues = json.loads(status.text)["knownIssues"]
    [e16] = [i for i in issues if i["ref"] == "E16"]
    assert "Previews use BBOX and MAXFEATURES only" in e16["detail"]
    assert "upstream.wfs_propertyname" in e16["detail"] and "520" in e16["detail"]
    assert "MAXFEATURES and PROPERTYNAME" not in e16["detail"]
    [e30] = [i for i in issues if i["ref"] == "E30"]
    assert e30["status"] == "worked around"
    assert e30["route"] == "datasets/{uuid}/services/ogc/wfs"
    assert "520" in e30["detail"] and "upstream.wfs_propertyname" in e30["detail"]
    cookbook = await resources.read_resource("rgis://guide/ogc-cookbook", ctx, server=srv)
    text = " ".join(cookbook.text.split())
    assert "PROPERTYNAME` work" not in text
    bullets = [b for b in cookbook.text.split("\n- ") if "`PROPERTYNAME`" in b]
    assert len(bullets) == 1
    [bullet] = bullets
    assert "gstore.edacnm.org" in bullet and "520" in bullet and "case-sensitive" in bullet


def test_hits_never_carry_propertyname() -> None:
    """with_count's 1.1.0 RESULTTYPE=hits route does not even allow it (unchanged)."""
    assert "PROPERTYNAME" not in ep.WFS_HITS_RULES.allowed
    assert "PROPERTYNAME" in ep.WFS_RULES.allowed  # kept for the switch


# ====================================================================== rgis_preview_features


async def test_county_properties_attributes_only_match_the_old_path(
    srv: RgisServer, srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    args = {
        "uuid": COUNTY_UUID,
        "bbox": ABQ,
        "limit": 5,
        "properties": ["name20", "GEOID20"],
        "include_geometry": False,
    }
    old = await call_ok(srv_propertyname, "rgis_preview_features", args)
    pn_key = get_feature_key(COUNTY_UUID, COUNTY_TYPENAME, 5, PROPERTYNAME="NAME20,GEOID20")
    assert router.calls[-1].key == pn_key
    others = "".join(
        f"<ms:{name}>x</ms:{name}>"
        for name in county_fields(router)
        if name not in ("NAME20", "GEOID20")
    )
    full = widen(recorded_body(router, pn_key), COUNTY_TYPENAME, others, geometry=True)
    router.add(get_feature_key(COUNTY_UUID, COUNTY_TYPENAME, 5), Reply(200, full, "text/xml"))
    router.calls.clear()
    new = await call_ok(srv, "rgis_preview_features", args)
    assert_no_propertyname(router)
    same_output(old, new)
    [county] = new["features"]
    assert county["properties"] == {"GEOID20": "35001", "NAME20": "Bernalillo"}
    assert "geometry" not in county and "bbox" not in county


async def test_auto_attributes_only_matches_the_old_path(
    srv: RgisServer, srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    """include_geometry=false without properties: the automatic PROPERTYNAME (every
    attribute field) is applied locally; the DescribeFeatureType is still read."""
    names = county_fields(router)
    values = "".join(f"<ms:{n}>{n.lower()}</ms:{n}>" for n in names)
    member = f"<gml:featureMember><ms:{COUNTY_TYPENAME}>{values}</ms:{COUNTY_TYPENAME}>"
    body = recorded_body(
        router, get_feature_key(COUNTY_UUID, COUNTY_TYPENAME, 5, PROPERTYNAME="NAME20,GEOID20")
    )
    attrs_only = re.sub(rb"<gml:featureMember>.*</gml:featureMember>", b"", body, flags=re.S)
    attrs_only = attrs_only.replace(
        b"</wfs:FeatureCollection>",
        (member + "</gml:featureMember></wfs:FeatureCollection>").encode(),
    )
    router.add(
        get_feature_key(COUNTY_UUID, COUNTY_TYPENAME, 4, PROPERTYNAME=",".join(names)),
        Reply(200, attrs_only, "text/xml"),
    )
    # Without PROPERTYNAME MapServer adds the box, the geometry and (here) a stray element.
    full = widen(attrs_only, COUNTY_TYPENAME, "<ms:NOT_A_FIELD>1</ms:NOT_A_FIELD>", geometry=True)
    router.add(get_feature_key(COUNTY_UUID, COUNTY_TYPENAME, 4), Reply(200, full, "text/xml"))
    args = {"uuid": COUNTY_UUID, "bbox": ABQ, "limit": 4, "include_geometry": False}
    old = await call_ok(srv_propertyname, "rgis_preview_features", args)
    router.calls.clear()
    new = await call_ok(srv, "rgis_preview_features", args)
    assert_no_propertyname(router)
    assert any(p.get("REQUEST") == "DescribeFeatureType" for p in sent_params(router))
    same_output(old, new)
    [county] = new["features"]
    assert set(county["properties"]) == set(names) and "geometry" not in county


async def test_nm911_properties_with_geometry_match_the_old_path(
    srv: RgisServer, srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    args = {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 50, "properties": ["add_number", "STR_NAME"]}
    old = await call_ok(srv_propertyname, "rgis_preview_features", args)
    pn_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN)
    assert router.calls[-1].key == pn_key
    full = widen(recorded_body(router, pn_key), VECTOR_TYPENAME, _NM911_EXTRA, geometry=False)
    router.add(get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50), Reply(200, full, "text/xml"))
    router.calls.clear()
    new = await call_ok(srv, "rgis_preview_features", args)
    assert_no_propertyname(router)
    same_output(old, new)
    assert new["returned"] == 50 and new["truncated"] is True and new["nextBoxes"]
    for feature in new["features"]:
        assert set(feature["properties"]) == {"ADD_NUMBER", "STR_NAME"}
        assert feature["geometry"]["type"] == "Point"


async def test_nm911_where_matches_the_old_path(
    srv: RgisServer, srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    args = {
        "uuid": VECTOR_UUID,
        "bbox": ABQ,
        "properties": ["add_number", "str_name"],
        "where": {"str_name": "central"},
        "limit": 10,
    }
    old = await call_ok(srv_propertyname, "rgis_preview_features", args)
    pn_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN)
    full = widen(recorded_body(router, pn_key), VECTOR_TYPENAME, _NM911_EXTRA, geometry=False)
    router.add(get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50), Reply(200, full, "text/xml"))
    router.calls.clear()
    new = await call_ok(srv, "rgis_preview_features", args)
    assert_no_propertyname(router)
    same_output(old, new)
    assert new["partial"] is True and new["features"]
    assert {f["properties"]["STR_NAME"] for f in new["features"]} == {"CENTRAL"}


async def test_recorded_full_nm911_body_is_projected_locally(
    srv: RgisServer, router: FixtureRouter
) -> None:
    """The recorded GetFeature without PROPERTYNAME (all attributes and geometry)."""
    args = {
        "uuid": VECTOR_UUID,
        "bbox": ABQ,
        "limit": 5,
        "properties": ["ADD_NUMBER", "str_name"],
        "include_geometry": False,
    }
    out = await call_ok(srv, "rgis_preview_features", args)
    assert router.calls[-1].key == get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 5)
    assert_no_propertyname(router)
    rows = [(f["properties"]["ADD_NUMBER"], f["properties"]["STR_NAME"]) for f in out["features"]]
    assert rows == [("217", "SUNSET")] * 3 + [("2403", "CENTRAL"), ("1430", "PHOENIX")]
    for feature in out["features"]:
        assert set(feature["properties"]) == {"ADD_NUMBER", "STR_NAME"}
        assert "geometry" not in feature and "bbox" not in feature
    assert PROPERTYNAME_OFF_NOTE in out["notes"]
    # The same page with geometry: points, from the same cached answer.
    calls = len(router.calls)
    with_geometry = await call_ok(srv, "rgis_preview_features", {**args, "include_geometry": True})
    assert {f["geometry"]["type"] for f in with_geometry["features"]} == {"Point"}
    assert len(router.calls) == calls


async def test_plain_preview_has_no_note(srv: RgisServer, router: FixtureRouter) -> None:
    """Nothing to select: no PROPERTYNAME either way, and no note about it."""
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 5}
    )
    assert PROPERTYNAME_OFF_NOTE not in out["notes"]
    assert len(out["features"][0]["properties"]) > 2


def test_truncation_counted_only_for_selected_fields() -> None:
    long = "x" * 800
    body = (
        '<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs" '
        'xmlns:gml="http://www.opengis.net/gml" xmlns:ms="http://mapserver.gis.umn.edu/mapserver">'
        f"<gml:featureMember><ms:t><ms:NAME>Foo</ms:NAME><ms:COMMENTS>{long}</ms:COMMENTS>"
        "</ms:t></gml:featureMember></wfs:FeatureCollection>"
    )
    every = parse_feature_collection(body, include_geometry=False)
    assert every.warnings == ["1 property value(s) were truncated to 500 characters."]
    kept = parse_feature_collection(body, include_geometry=False, select=["name"])
    assert kept.warnings == []
    assert (
        kept.features[0]["properties"]["COMMENTS"] == every.features[0]["properties"]["COMMENTS"]
    )  # the value is still capped; only the count follows the selection
    counted = parse_feature_collection(body, include_geometry=False, select=["Comments"])
    assert counted.warnings == every.warnings


async def test_long_unselected_field_gives_no_truncation_warning(
    srv: RgisServer, router: FixtureRouter
) -> None:
    """Full features carry fields PROPERTYNAME would have left out: a long one of those
    must not produce a truncation warning, while a long selected one still does."""
    pn_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN)
    long = "<ms:COMNAME>" + "A" * 800 + "</ms:COMNAME>"
    full = widen(recorded_body(router, pn_key), VECTOR_TYPENAME, long, geometry=False)
    router.add(get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50), Reply(200, full, "text/xml"))
    args = {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 50, "properties": ["ADD_NUMBER", "STR_NAME"]}
    out = await call_ok(srv, "rgis_preview_features", args)
    assert_no_propertyname(router)
    assert out["returned"] == 50
    assert not any("truncated to" in w for w in out.get("warnings", [])), out.get("warnings")
    selected = await call_ok(srv, "rgis_preview_features", {**args, "properties": ["COMNAME"]})
    assert any("truncated to 500" in w for w in selected["warnings"])


@pytest.mark.parametrize(
    ("failure", "cause"),
    [(Reply(500, b"boom", "text/plain"), "HTTP 500"), (OGC_EXCEPTION, "an OGC exception")],
)
async def test_off_note_is_absent_on_the_stream_fallback(
    srv: RgisServer, router: FixtureRouter, failure: Reply, cause: str
) -> None:
    """No WFS features were fetched, so the note about selecting them does not apply."""
    router.add(get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 2), failure)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 2, "include_geometry": False},
    )
    assert out["via"] == "stream" and out["areaApplied"] is False
    assert any(cause in n for n in out["notes"]), out["notes"]
    assert PROPERTYNAME_OFF_NOTE not in out["notes"]
    assert_no_propertyname(router)
    assert "dataset.geojson" in router.calls[-1].url


# ---------------------------------------------------------------------- switch on: 520 retry


async def test_520_with_propertyname_is_retried_once_without_it(
    srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    pn_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN)
    full = widen(recorded_body(router, pn_key), VECTOR_TYPENAME, _NM911_EXTRA, geometry=False)
    plain_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50)
    router.add(pn_key, FAILED_520)
    router.add(plain_key, Reply(200, full, "text/xml"))
    out = await call_ok(
        srv_propertyname,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 50, "properties": ["ADD_NUMBER", "STR_NAME"]},
    )
    assert out["via"] == "wfs" and out["areaApplied"] is True and out["returned"] == 50
    assert PROPERTYNAME_RETRY_NOTE in out["notes"] and PROPERTYNAME_OFF_NOTE not in out["notes"]
    for feature in out["features"]:
        assert set(feature["properties"]) == {"ADD_NUMBER", "STR_NAME"}
    keys = [c.key for c in router.calls]
    assert keys[-2:] == [pn_key, plain_key] and len(keys) == 4  # caps, schema, 520, retry
    assert not router.calls_to("dataset.geojson")
    assert "codec" not in str(out)


async def test_failed_retry_then_falls_back_to_the_stream(
    srv_propertyname: RgisServer, router: FixtureRouter
) -> None:
    pn_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN)
    plain_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50)
    router.add(pn_key, FAILED_520)
    router.add(plain_key, FAILED_520)
    stream = key_for("GET", BASE + f"datasets/{VECTOR_UUID}/dataset.geojson", {"limit": "3"})
    entry = router.manifest[stream]
    router.add(
        key_for("GET", BASE + f"datasets/{VECTOR_UUID}/dataset.geojson", {"limit": "51"}),
        Reply(200, (FIXTURES / entry["file"]).read_bytes(), "application/json"),
    )
    out = await call_ok(
        srv_propertyname,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 50, "properties": ["ADD_NUMBER", "STR_NAME"]},
    )
    assert out["via"] == "stream" and out["areaApplied"] is False
    assert PROPERTYNAME_RETRY_NOTE not in out["notes"]
    keys = [c.key for c in router.calls]
    assert keys[2:4] == [pn_key, plain_key] and len(keys) == 5  # the stream comes last
    assert "dataset.geojson" in router.calls[-1].url


@pytest.mark.parametrize(
    "failure",
    [
        Reply(500, b"boom", "text/plain"),
        Reply(503, b"busy", "text/plain"),
        OGC_EXCEPTION,
        httpx.ReadTimeout,
    ],
    ids=["500", "503", "ogc-exception", "timeout"],
)
async def test_only_a_520_is_retried_without_propertyname(
    srv_propertyname: RgisServer, router: FixtureRouter, failure: Any
) -> None:
    """Any other failure of the PROPERTYNAME request is not retried without it: the
    plain GetFeature is never asked for (the router would fail the test if it were)."""
    pn_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN)
    plain_key = get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50)
    router.add(pn_key, failure)
    stream = key_for("GET", BASE + f"datasets/{VECTOR_UUID}/dataset.geojson", {"limit": "3"})
    router.add(
        key_for("GET", BASE + f"datasets/{VECTOR_UUID}/dataset.geojson", {"limit": "51"}),
        Reply(200, recorded_body(router, stream), "application/json"),
    )
    outcome = await srv_propertyname.call(
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 50, "properties": ["ADD_NUMBER", "STR_NAME"]},
    )
    keys = [c.key for c in router.calls]
    assert plain_key not in keys
    assert keys[2] == pn_key and set(keys[2:]) <= {pn_key, keys[-1]}
    assert PROPERTYNAME_RETRY_NOTE not in str(outcome.payload)
    if not outcome.is_error:  # a dataset-local failure: straight to the stream
        assert outcome.payload["via"] == "stream"
        assert "dataset.geojson" in router.calls[-1].url


def test_refused_needs_an_http_520() -> None:
    """The retry guard itself: an HTTP 520 only (a 520 status of another kind does not
    occur upstream, but the guard does not rely on that)."""
    ctx: Any = type("Ctx", (), {"stats": UpstreamStats(max_requests=8)})()
    params: dict[str, str | int | None] = {"PROPERTYNAME": "A"}

    def err(status: int, kind: Any = "http") -> RgisApiError:
        return RgisApiError(status, "x", "GET wfs", kind=kind)

    assert _propertyname_refused(ctx, err(520), params)
    assert not _propertyname_refused(ctx, err(520), {})
    for status in (500, 502, 503, 504, 0):
        assert not _propertyname_refused(ctx, err(status), params)
    for kind in ("transport", "decode", "ows", "drift"):
        assert not _propertyname_refused(ctx, err(520, kind), params)
    ctx.stats.requests = 8
    assert not _propertyname_refused(ctx, err(520), params)


async def test_no_retry_without_budget(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "upstream": {
                "requests_per_second": 5,
                "burst": 10,
                "max_requests_per_call": 3,
                "wfs_propertyname": True,
            },
            "catalog": {"index_refresh": False},
        }
    )
    server = make_server(config=cfg, handler=router.handle)
    router.add(get_feature_key(VECTOR_UUID, VECTOR_TYPENAME, 50, PROPERTYNAME=NM911_PN), FAILED_520)
    error = await call_err(
        server,
        "rgis_preview_features",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 50, "properties": ["ADD_NUMBER", "STR_NAME"]},
        "upstream_error",
    )
    assert len(router.calls) == 3
    assert "skipped" in str(error["details"]["fallback"]["status"])


# ====================================================================== PLSS sections


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> plss.PlssTable:
    t = synthetic_table()
    monkeypatch.setattr(plss, "townships", lambda: t)
    return t


def test_recorder_keys_follow_the_switch() -> None:
    """Default scenarios carry no PROPERTYNAME; the E30 520 recordings are kept as evidence."""
    keys = list(rf.scenario_keys())
    assert probe_key() in keys and window_key() in keys
    assert "PROPERTYNAME" not in probe_key() and "PROPERTYNAME" not in window_key()
    evidence = [
        key_for(
            "GET",
            SECTION_URL,
            section_params("PLSSFirstDivision", box, cap, propertyname=True),
        )
        for box, cap in (
            (section_probe_box(rf.PLSS_E30_EVIDENCE_BOX, 15), PROBE_MAX_FEATURES),
            (section_window_box(rf.PLSS_E30_EVIDENCE_BOX, 15), WINDOW_MAX_FEATURES),
        )
    ]
    manifest = FixtureRouter().manifest
    for key in evidence:
        assert key in keys and manifest[key]["status"] == 520
    for key in (probe_key(), window_key()):
        assert key in rf.PENDING_KEYS or key in manifest


async def test_section_lookup_sends_no_propertyname(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    router.add(probe_key(), xml(gml([])))
    router.add(window_key(), xml(section_sample()))  # full attributes, as served without it
    out = await call_ok(srv, "rgis_resolve_place", {"name": "T10N R4E S15"})
    best = out["candidates"][0]
    assert best["source"] == "wfs" and best["bbox"] == list(SECTION_15_BOX)
    assert best["firstDivisionId"] == "NM230100N0040E0SN150"
    assert len(router.calls) == 3
    assert_no_propertyname(router)
    caps = [p["MAXFEATURES"] for p in sent_params(router) if p.get("REQUEST") == "GetFeature"]
    assert caps == [str(PROBE_MAX_FEATURES), str(WINDOW_MAX_FEATURES)]


async def test_section_lookup_with_the_switch_on_meets_the_recorded_520(
    srv_propertyname: RgisServer, router: FixtureRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old request on the relocated host (recorded E30 evidence): the computed cell.

    The evidence was recorded from the RGIS township box (old host), so the table here
    carries that box for T10N R4E.
    """
    from tests.test_plss import REAL_ID

    old = build_table(
        [[REAL_ID, "10N 4E", "23", *rf.PLSS_E30_EVIDENCE_BOX]],
        retrieved="2026-12-03",
        source="rgis",
    )
    monkeypatch.setattr(plss, "townships", lambda: old)
    out = await call_ok(srv_propertyname, "rgis_resolve_place", {"name": "T10N R4E S15"})
    best = out["candidates"][0]
    assert best["source"] == "grid" and best["approximate"] is True
    assert "PLSS sections WFS lookup failed (http 520)" in best["notes"][0]
    assert sent_params(router)[-1]["PROPERTYNAME"] == "FRSTDIVID,msGeometry"
    assert "codec" not in str(out)


async def test_preview_with_a_section_place_and_count_stays_in_budget(
    srv: RgisServer, router: FixtureRouter, table: plss.PlssTable
) -> None:
    """Probe miss + window hit (3) and the preview's capabilities, field list, GetFeature
    and count (4): 7 of 8, none carrying PROPERTYNAME."""
    overrides = {probe_key(): xml(gml([])), window_key(): xml(section_sample())}
    router.inject(_dispatch(router, overrides), times=12)
    out = await call_ok(
        srv,
        "rgis_preview_features",
        {
            "uuid": VECTOR_UUID,
            "place": "T10N R4E S15",
            "with_count": True,
            "properties": ["ADD_NUMBER"],
            "include_geometry": False,
        },
    )
    assert "T10N R4E S15" in out["resolvedPlace"] and out["countStatus"] == "ok"
    assert len(router.calls) == 7 <= 8
    assert_no_propertyname(router)
    assert sum(p.get("RESULTTYPE") == "hits" for p in sent_params(router)) == 1
