"""``scripts/snapshot_static.py refresh plss`` against fakes (no network).

``--plss-source gstore`` (the first part): the RGIS township layer is simulated, a
synthetic 16 x 12 grid of made-up townships over the real layer extent, answered per BBOX
(intersecting boxes, so tiles share their edge townships). Capabilities come from the
recorded township GetCapabilities fixture.

``--plss-source blm`` (the default, the second part): BLM's CadNSDI ArcGIS REST layer is
simulated with synthetic JSON pages of the same made-up townships (no real BLM body).
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from rgis_mcp import snapshots
from rgis_mcp.gstore.endpoints import check_url
from rgis_mcp.places import plss
from rgis_mcp.places.plss import encode_plssid
from scripts import snapshot_static as ss
from tests.fixture_router import BASE, FIXTURES, FixtureRouter, key_for

EXTENT = (-109.05, 31.3322, -103.002, 37.0002)
COLS, ROWS = 16, 12


def synthetic_townships() -> list[tuple[str, str, list[float]]]:
    w, s, e, n = EXTENT
    dx, dy = (e - w) / COLS, (n - s) / ROWS
    out = []
    for r in range(ROWS):
        for c in range(COLS):
            box = [round(w + c * dx, 6), round(s + r * dy, 6)]
            box += [round(w + (c + 1) * dx, 6), round(s + (r + 1) * dy, 6)]
            out.append((encode_plssid("23", r + 1, "N", c + 1, "E"), f"{r + 1}N {c + 1}E", box))
    return out


def member(plssid: str, label: str, box: list[float], *, bounded: bool = True) -> str:
    w, s, e, n = box
    head = (
        f"<gml:boundedBy><gml:Box><gml:coordinates>{w},{s} {e},{n}</gml:coordinates>"
        "</gml:Box></gml:boundedBy>"
        if bounded
        else ""
    )
    return (
        f"<gml:featureMember><ms:PLSSTownship>{head}<ms:msGeometry><gml:Polygon>"
        "<gml:outerBoundaryIs><gml:LinearRing><gml:coordinates>"
        f"{w},{s} {e},{s} {e},{n} {w},{n} {w},{s}</gml:coordinates></gml:LinearRing>"
        "</gml:outerBoundaryIs></gml:Polygon></ms:msGeometry>"
        f"<ms:PLSSID>{plssid}</ms:PLSSID><ms:TWNSHPLAB>{label}</ms:TWNSHPLAB>"
        f"<ms:PRINMERCD>{plssid[2:4]}</ms:PRINMERCD></ms:PLSSTownship></gml:featureMember>"
    )


def collection(members: list[str]) -> bytes:
    return (
        "<?xml version='1.0' encoding=\"ISO-8859-1\" ?><wfs:FeatureCollection "
        'xmlns:ms="http://mapserver.gis.umn.edu/mapserver" '
        'xmlns:wfs="http://www.opengis.net/wfs" xmlns:gml="http://www.opengis.net/gml">'
        + "".join(members)
        + "</wfs:FeatureCollection>"
    ).encode("latin-1")


class FakeLayer:
    """Answers the build's requests; records them."""

    def __init__(self, townships: list[tuple[str, str, list[float]]], hits: int | None = None):
        self.townships = townships
        self.hits = len(townships) if hits is None else hits
        self.requests: list[httpx.Request] = []
        self.tile_override: Callable[[dict[str, str]], httpx.Response | None] | None = None
        url = BASE + f"datasets/{plss.TOWNSHIP_UUID}/services/ogc/wfs"
        caps_key = key_for(
            "GET", url, {"SERVICE": "WFS", "VERSION": "1.0.0", "REQUEST": "GetCapabilities"}
        )
        self.caps = (FIXTURES / FixtureRouter().manifest[caps_key]["file"]).read_bytes()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.method == "GET"
        check_url("GET", str(request.url))
        q = dict(parse_qsl(urlsplit(str(request.url)).query))
        assert not {"FILTER", "FEATUREID", "STARTINDEX"} & set(q)
        if q["REQUEST"] == "GetCapabilities":
            return httpx.Response(200, content=self.caps)
        if q.get("RESULTTYPE") == "hits":
            body = (
                '<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs" '
                f'numberOfFeatures="{self.hits}"/>'
            )
            return httpx.Response(200, content=body.encode())
        if self.tile_override is not None and (reply := self.tile_override(q)) is not None:
            return reply
        w, s, e, n = (float(v) for v in q["BBOX"].split(","))
        cap = int(q["MAXFEATURES"])
        inside = [
            t
            for t in self.townships
            if t[2][0] <= e and t[2][2] >= w and t[2][1] <= n and t[2][3] >= s
        ]
        return httpx.Response(200, content=collection([member(*t) for t in inside[:cap]]))


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic layer has 192 townships, not 3,300."""
    monkeypatch.setattr(ss, "PLSS_MIN", 100)


def run(layer: FakeLayer, out: Path) -> tuple[list[str], list[float]]:
    sleeps: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(layer)) as client:
        problems = ss.refresh_plss(client, source="gstore", sleep=sleeps.append, out=out)
    return problems, sleeps


def read(out: Path) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(gzip.decompress(out.read_bytes()))
    return doc


def test_build_writes_a_deduplicated_complete_snapshot(small: None, tmp_path: Path) -> None:
    layer = FakeLayer(synthetic_townships())
    out = tmp_path / ss.PLSS_FILE
    problems, sleeps = run(layer, out)
    assert problems == []
    assert len(layer.requests) == 18 and sleeps == [1.0] * 17
    doc = read(out)
    assert doc["format"] == 1 and doc["retrieved"] and doc["hits"] == 192
    assert doc["features"] == 192 and doc["multipart"] == 0 and len(doc["data"]) == 192
    assert doc["meridians"] == {"23": 192}
    assert doc["dataset"] == {"uuid": plss.TOWNSHIP_UUID, "typename": "PLSSTownship"}
    assert doc["source"].startswith("GET gstore.edacnm.org/apps/rgis/datasets/c2bc5cff")
    assert len(doc["query"]["tiles"]) == 16
    assert [r[0] for r in doc["data"]] == sorted(r[0] for r in doc["data"])
    first = doc["data"][0]
    assert first[:3] == ["NM230010N0010E0", "1N 1E", "23"]
    assert ss._check_plss(doc["data"]) == []
    tiles = [r for r in layer.requests if r.url.params.get("BBOX")]
    assert all(
        r.url.params["PROPERTYNAME"] == "PLSSID,TWNSHPLAB,PRINMERCD,msGeometry" for r in tiles
    )
    assert all(r.url.params["MAXFEATURES"] == str(ss.PLSS_MAXFEATURES) for r in tiles)
    agent = layer.requests[0].headers.get("user-agent", "")
    assert agent  # httpx default here; refresh() sets the snapshot-refresh User-Agent
    # Loadable by the server as an optional gzipped snapshot.
    table = plss.build_table(doc["data"], retrieved=doc["retrieved"])
    assert len(table.by_id) == 192


def test_saturated_tile_fails(small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ss, "PLSS_MAXFEATURES", 10)
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run(FakeLayer(synthetic_townships()), out)
    assert problems and "saturated MAXFEATURES" in problems[0]
    assert not out.exists()


def test_fewer_features_than_hits_fails(small: None, tmp_path: Path) -> None:
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run(FakeLayer(synthetic_townships(), hits=193), out)
    assert problems == ["plss: 192 townships read but the layer reports 193"]
    assert not out.exists()


@pytest.mark.parametrize(
    ("attribute", "message"),
    [
        ("PLSS_TILE_MAX_BYTES", "a tile is larger than"),  # tiles are ~14 KB here
        ("PLSS_TOTAL_MAX_BYTES", "the tiles are larger than"),  # ~220 KB in all
    ],
)
def test_byte_ceilings_fail(
    small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attribute: str, message: str
) -> None:
    monkeypatch.setattr(ss, attribute, 5_000 if attribute == "PLSS_TILE_MAX_BYTES" else 50_000)
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run(FakeLayer(synthetic_townships()), out)
    assert problems and message in problems[0]
    assert not out.exists()


def test_request_ceiling_fails(
    small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ss, "PLSS_MAX_REQUESTS", 5)
    layer = FakeLayer(synthetic_townships())
    problems, _ = run(layer, tmp_path / ss.PLSS_FILE)
    assert problems == ["plss: more than 5 requests"] and len(layer.requests) == 5


def test_multipart_townships_are_joined(small: None, tmp_path: Path) -> None:
    towns = synthetic_townships()
    plssid, label, box = towns[0]
    half = [box[0], box[1], box[2], round((box[1] + box[3]) / 2, 6)]
    rest = [box[0], half[3], box[2], box[3]]
    towns = [(plssid, label, half), (plssid, label, rest), *towns[1:]]
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run(FakeLayer(towns), out)
    assert problems == []
    doc = read(out)
    assert doc["multipart"] == 1 and len(doc["data"]) == 192
    assert doc["data"][0][3:] == box


def test_feature_without_bounded_by_uses_its_coordinates(small: None, tmp_path: Path) -> None:
    layer = FakeLayer(synthetic_townships())

    def tile(q: dict[str, str]) -> httpx.Response | None:
        if q["BBOX"] != ss.plss_tiles(EXTENT)[0]:
            return None
        w, s, e, n = (float(v) for v in q["BBOX"].split(","))
        inside = [
            t
            for t in layer.townships
            if t[2][0] <= e and t[2][2] >= w and t[2][1] <= n and t[2][3] >= s
        ]
        return httpx.Response(200, content=collection([member(*t, bounded=False) for t in inside]))

    layer.tile_override = tile
    out = tmp_path / ss.PLSS_FILE
    assert run(layer, out)[0] == []
    assert read(out)["data"][0][3:] == synthetic_townships()[0][2]


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (httpx.Response(520, content=b"<html>down</html>"), "HTTP 520 on a tile"),
        (
            httpx.Response(
                200,
                content=b"<ServiceExceptionReport><ServiceException>x"
                b"</ServiceException></ServiceExceptionReport>",
            ),
            "a tile answered 'ServiceExceptionReport'",
        ),
        (httpx.Response(200, content=b"<wfs:FeatureCollection"), "not well-formed"),
        (
            httpx.Response(
                200, content=collection(["<gml:featureMember><ms:X/></gml:featureMember>"])
            ),
            "without a PLSSID or a box",
        ),
        (
            httpx.Response(
                200,
                content=b'<!DOCTYPE x [<!ENTITY a "b">]><wfs:FeatureCollection xmlns:wfs="w"/>',
            ),
            "not well-formed",
        ),
    ],
)
def test_bad_tiles_fail(small: None, tmp_path: Path, reply: httpx.Response, message: str) -> None:
    layer = FakeLayer(synthetic_townships())
    layer.tile_override = lambda q: reply
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run(layer, out)
    assert problems and message in problems[0]
    assert not out.exists()


def test_capabilities_and_count_failures(small: None, tmp_path: Path) -> None:
    layer = FakeLayer(synthetic_townships())
    layer.caps = layer.caps.replace(b"PLSSTownship", b"Other").replace(
        b"</FeatureTypeList>", b"<FeatureType><Name>Second</Name></FeatureType></FeatureTypeList>"
    )
    assert "not in GetCapabilities" in run(layer, tmp_path / "a.gz")[0][0]
    layer = FakeLayer(synthetic_townships())
    layer.caps = b"<html>no</html>"
    assert "capabilities unreadable" in run(layer, tmp_path / "b.gz")[0][0]

    def no_count(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("RESULTTYPE") == "hits":
            return httpx.Response(200, content=b"<wfs:FeatureCollection xmlns:wfs='w'/>")
        return FakeLayer(synthetic_townships())(request)

    with httpx.Client(transport=httpx.MockTransport(no_count)) as client:
        problems = ss.refresh_plss(
            client, source="gstore", sleep=lambda _s: None, out=tmp_path / "c.gz"
        )
    assert "the township count failed" in problems[0]

    def count_error(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("RESULTTYPE") == "hits":
            return httpx.Response(503, content=b"maintenance")
        return FakeLayer(synthetic_townships())(request)

    with httpx.Client(transport=httpx.MockTransport(count_error)) as client:
        problems = ss.refresh_plss(
            client, source="gstore", sleep=lambda _s: None, out=tmp_path / "d.gz"
        )
    assert problems == ["plss: HTTP 503 on GetFeature"]


def test_leaks_and_shape_problems_block_the_write(
    small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    towns = synthetic_townships()
    towns[0] = (towns[0][0], "10.0.0.1 /geodata/x", towns[0][2])
    monkeypatch.setattr(ss, "leaks", lambda text: ["fake"] if "/geodata/" in text else [])
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run(FakeLayer(towns), out)
    assert problems == ["plss: upstream leak /fake/"] and not out.exists()


def test_check_plss_shapes(small: None) -> None:
    good = [[p, label, "23", *box] for p, label, box in synthetic_townships()]
    assert ss._check_plss(good) == []
    assert ss._check_plss(good[:50]) == ["plss: fewer than 100 townships"]
    assert "malformed row" in ss._check_plss([*good, [1, 2]])[0]
    assert "bad PLSSID" in ss._check_plss([*good, ["X", "", "23", 0, 0, 1, 1]])[0]
    assert "duplicate" in ss._check_plss([*good, good[0]])[0]
    bad_code = ["NM220010N0010E0", "1N 1E", "23", -108.0, 33.0, -107.9, 33.1]
    assert "disagrees" in ss._check_plss([*good, bad_code])[0]
    outside = ["NM230990N0990E0", "", "23", 10.0, 10.0, 10.1, 10.1]
    assert "outside New Mexico" in ss._check_plss([*good, outside])[0]
    wide = ["NM230990N0990E0", "", "23", -108.0, 33.0, -107.0, 33.1]
    assert "too large" in ss._check_plss([*good, wide])[0]
    nan = ["NM230990N0990E0", "", "23", float("nan"), 33.0, -107.0, 33.1]
    assert "bad box" in ss._check_plss([*good, nan])[0]
    assert "bad label" in ss._check_plss([*good, ["NM230990N0990E0", 5, "23", 0, 0, 1, 1]])[0]


def test_check_validates_the_snapshot_only_when_present(
    small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ss.snapshot_path
    target = tmp_path / ss.PLSS_FILE
    monkeypatch.setattr(ss, "snapshot_path", lambda n: target if n == "plss" else original(n))
    assert ss.check() == []  # absent: fine
    good = [[p, label, "23", *box] for p, label, box in synthetic_townships()]
    ss._write_doc(target, {"format": 1, "retrieved": "2026-12-05", "data": good})
    assert ss.check() == []
    ss._write_doc(target, {"format": 1, "retrieved": "2026-12-05", "data": good[:3]})
    assert ss.check() == [f"{ss.PLSS_FILE}: plss: fewer than 100 townships"]
    assert original("plss").name == "plss_townships.snapshot.json.gz"
    assert "plss" in ss.EXPLICIT_ONLY and "plss" in ss.OPTIONAL


def test_server_reads_a_gzipped_optional_snapshot(
    small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [[p, label, "23", *box] for p, label, box in synthetic_townships()]
    ss._write_doc(
        tmp_path / ss.PLSS_FILE,
        {"format": 1, "source": "GET test", "retrieved": "2026-12-05", "hits": 192, "data": rows},
    )
    monkeypatch.setattr(snapshots, "STATIC_DIR", tmp_path)
    snapshots.snapshot.cache_clear()
    plss.townships.cache_clear()
    try:
        assert snapshots.snapshot_exists(plss.SNAPSHOT_NAME)
        table = plss.townships()
        assert table is not None and len(table.by_id) == 192
        assert table.retrieved == "2026-12-05" and table.meta["hits"] == 192
        monkeypatch.setattr(snapshots, "STATIC_DIR", tmp_path / "empty")
        plss.townships.cache_clear()
        assert plss.townships() is None
        with pytest.raises(FileNotFoundError):
            snapshots.snapshot("nothing_here")
    finally:
        snapshots.snapshot.cache_clear()
        plss.townships.cache_clear()


# ------------------------------------------------------------- BLM CadNSDI (default)

BLM_LAYER_URL = ss.BLM_BASE + "1"
BLM_QUERY_URL = ss.BLM_BASE + "1/query"


def blm_layer_meta(**override: Any) -> dict[str, Any]:
    """A synthetic ArcGIS layer resource (only the keys the build reads)."""
    meta: dict[str, Any] = {
        "id": 1,
        "name": "PLSS Township",
        "type": "Feature Layer",
        "geometryType": "esriGeometryPolygon",
        "maxRecordCount": 2000,
        "fields": [
            {"name": n, "type": "esriFieldTypeString"}
            for n in ("OBJECTID", "PLSSID", "TWNSHPLAB", "PRINMERCD", "STATEABBR")
        ],
    }
    meta.update(override)
    return meta


def blm_feature(plssid: str, label: str, box: list[float]) -> dict[str, Any]:
    w, s, e, n = box
    mid = round((w + e) / 2, 6)  # an extra vertex, as generalized rings keep some
    return {
        "attributes": {"PLSSID": plssid, "TWNSHPLAB": label, "PRINMERCD": plssid[2:4]},
        "geometry": {"rings": [[[w, s], [w, n], [mid, n], [e, n], [e, s], [w, s]]]},
    }


class FakeBlm:
    """Answers the BLM build's requests from synthetic townships; records them."""

    def __init__(
        self,
        townships: list[tuple[str, str, list[float]]],
        *,
        count: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.features = [blm_feature(*t) for t in townships]
        self.count = len(self.features) if count is None else count
        self.meta = blm_layer_meta() if meta is None else meta
        self.requests: list[httpx.Request] = []
        self.page_override: Callable[[dict[str, str]], httpx.Response | None] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.method == "GET"
        ss.check_blm_url("GET", str(request.url))
        q = dict(request.url.params)
        assert q["f"] == "json"
        if str(request.url).split("?")[0] == BLM_LAYER_URL:
            return httpx.Response(200, json=self.meta)
        assert str(request.url).split("?")[0] == BLM_QUERY_URL
        assert q["where"] == "STATEABBR='NM'"
        if q.get("returnCountOnly") == "true":
            return httpx.Response(200, json={"count": self.count})
        if self.page_override is not None and (reply := self.page_override(q)) is not None:
            return reply
        assert q["outFields"] == "PLSSID,TWNSHPLAB,PRINMERCD"
        assert q["returnGeometry"] == "true" and q["outSR"] == "4326"
        assert q["maxAllowableOffset"] == "0.0001" and q["geometryPrecision"] == "6"
        assert q["orderByFields"] == "PLSSID"
        ordered = sorted(self.features, key=lambda f: str(f["attributes"]["PLSSID"]))
        start, size = int(q["resultOffset"]), int(q["resultRecordCount"])
        size = min(size, int(self.meta.get("maxRecordCount") or size))
        page = ordered[start : start + size]
        body: dict[str, Any] = {
            "objectIdFieldName": "OBJECTID",
            "geometryType": "esriGeometryPolygon",
            "spatialReference": {"wkid": 4326, "latestWkid": 4326},
            "fields": [],
            "features": page,
        }
        if start + size < len(ordered):
            body["exceededTransferLimit"] = True
        return httpx.Response(200, json=body)


@pytest.fixture
def pages_of_50(small: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """192 synthetic townships in pages of 50 (four pages)."""
    monkeypatch.setattr(ss, "BLM_PAGE_SIZE", 50)


def run_blm(fake: FakeBlm, out: Path) -> tuple[list[str], list[float]]:
    sleeps: list[float] = []
    with ss.blm_client(httpx.MockTransport(fake)) as client:
        problems = ss.refresh_plss(client, source="blm", sleep=sleeps.append, out=out)
    return problems, sleeps


def test_blm_build_pages_and_writes_the_snapshot(pages_of_50: None, tmp_path: Path) -> None:
    fake = FakeBlm(synthetic_townships())
    out = tmp_path / ss.PLSS_FILE
    problems, sleeps = run_blm(fake, out)
    assert problems == []
    # metadata, count, then pages at offsets 0, 50, 100, 150; one request per second.
    assert len(fake.requests) == 6 and sleeps == [1.0] * 5
    offsets = [r.url.params.get("resultOffset") for r in fake.requests[2:]]
    assert offsets == ["0", "50", "100", "150"]
    assert all(r.url.params["resultRecordCount"] == "50" for r in fake.requests[2:])
    assert all(r.url.host == "gis.blm.gov" for r in fake.requests)
    assert "snapshot-refresh" in fake.requests[0].headers["user-agent"]
    doc = read(out)
    assert doc["format"] == 1 and doc["retrieved"] and doc["hits"] == 192
    assert doc["features"] == 192 and doc["multipart"] == 0 and len(doc["data"]) == 192
    assert doc["source"] == (
        "GET gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1/query"
        " (STATEABBR='NM')"
    )
    assert doc["dataset"]["layer"] == 1 and doc["dataset"]["name"] == "PLSS Township"
    assert "0.0001 degrees" in doc["note"] and "about 10 m" in doc["note"]
    assert doc["query"]["maxAllowableOffset"] == "0.0001" and doc["query"]["pages"] == 4
    assert doc["sections"]["uuid"] == plss.SECTION_UUID
    assert doc["meridians"] == {"23": 192}
    assert doc["data"][0] == ["NM230010N0010E0", "1N 1E", "23", *synthetic_townships()[0][2]]
    assert [r[0] for r in doc["data"]] == sorted(r[0] for r in doc["data"])
    assert ss._check_plss(doc["data"]) == []


def test_blm_page_size_follows_a_smaller_max_record_count(
    small: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeBlm(synthetic_townships(), meta=blm_layer_meta(maxRecordCount=100))
    problems, _ = run_blm(fake, tmp_path / ss.PLSS_FILE)
    assert problems == []
    assert [r.url.params.get("resultRecordCount") for r in fake.requests[2:]] == ["100", "100"]


def test_blm_multipart_townships_are_merged(pages_of_50: None, tmp_path: Path) -> None:
    towns = synthetic_townships()
    plssid, label, box = towns[60]
    lower = [box[0], box[1], box[2], round((box[1] + box[3]) / 2, 6)]
    upper = [box[0], lower[3], box[2], box[3]]
    towns = [*towns[:60], (plssid, label, lower), (plssid, label, upper), *towns[61:]]
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(FakeBlm(towns), out)
    assert problems == []
    doc = read(out)
    assert doc["features"] == 193 and doc["multipart"] == 1 and len(doc["data"]) == 192
    assert next(r for r in doc["data"] if r[0] == plssid)[3:] == box


def test_blm_count_mismatch_writes_nothing(pages_of_50: None, tmp_path: Path) -> None:
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(FakeBlm(synthetic_townships(), count=193), out)
    assert problems == ["plss: 192 townships read but BLM reports 193"]
    assert not out.exists()
    problems, _ = run_blm(FakeBlm(synthetic_townships(), count=150), out)
    assert problems == ["plss: 192 townships read but BLM reports 150"]
    assert not out.exists()


def test_blm_error_json_with_http_200_fails(pages_of_50: None, tmp_path: Path) -> None:
    fake = FakeBlm(synthetic_townships())
    error = {"error": {"code": 400, "message": "Unable to complete operation.", "details": []}}
    fake.page_override = lambda q: (
        httpx.Response(200, json=error) if q["resultOffset"] == "50" else None
    )
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(fake, out)
    assert problems == ["plss: ArcGIS error 400 on 1/query: Unable to complete operation."]
    assert not out.exists()


def test_blm_exceeded_transfer_limit_without_progress_fails(
    pages_of_50: None, tmp_path: Path
) -> None:
    fake = FakeBlm(synthetic_townships())
    stuck = {
        "spatialReference": {"wkid": 4326},
        "features": [],
        "exceededTransferLimit": True,
    }
    fake.page_override = lambda q: (
        httpx.Response(200, json=stuck) if q["resultOffset"] == "100" else None
    )
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(fake, out)
    assert problems == ["plss: BLM reports exceededTransferLimit without progress"]
    assert not out.exists()


def test_blm_request_cap(
    pages_of_50: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ss, "PLSS_MAX_REQUESTS", 4)
    fake = FakeBlm(synthetic_townships())
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(fake, out)
    assert problems == ["plss: more than 4 requests"] and len(fake.requests) == 4
    assert not out.exists()


def test_blm_endless_paging_hits_the_request_cap(pages_of_50: None, tmp_path: Path) -> None:
    """A server that keeps saying 'more' with the same rows is stopped by the cap or the
    duplicate check, never looped on."""
    fake = FakeBlm(synthetic_townships())
    first = blm_feature(*synthetic_townships()[0])
    again = {"spatialReference": {"wkid": 4326}, "features": [first], "exceededTransferLimit": True}
    fake.page_override = lambda q: httpx.Response(200, json=again)
    problems, _ = run_blm(fake, tmp_path / ss.PLSS_FILE)
    assert problems == ["plss: township NM230010N0010E0 was returned twice (unstable paging)"]
    assert len(fake.requests) == 4


@pytest.mark.parametrize(
    "url",
    [
        "https://gis.blm.gov/arcgis/rest/services/Cadastral/Other/MapServer/1",
        "https://gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/../x",
        "https://gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/%2e%2e/x",
        "http://gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1",
        "https://gis.blm.gov:8443/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1",
        # userinfo before the host (built with chr(64) so no address-like text is committed)
        "https://user"
        + chr(64)
        + "gis.blm.gov/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1",
        "https://gis.blm.gov.example.org/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1",
        "https://gstore.edacnm.org/apps/rgis/folders.json",
        "https://example.org/arcgis/rest/services/Cadastral/BLM_Natl_PLSS_CadNSDI/MapServer/1",
    ],
)
def test_blm_allow_list_refuses_other_hosts_and_paths(url: str) -> None:
    with pytest.raises(ss.PlssBuildError, match="refused by the BLM build allow-list"):
        ss.check_blm_url("GET", url)


def test_blm_allow_list_is_get_only_and_separate_from_the_runtime_one() -> None:
    ss.check_blm_url("GET", BLM_QUERY_URL + "?f=json")
    with pytest.raises(ss.PlssBuildError):
        ss.check_blm_url("POST", BLM_QUERY_URL)
    with pytest.raises(ss.PlssBuildError):
        ss.check_blm_url("HEAD", BLM_QUERY_URL)
    # The server's runtime allow-list stays GSToRE-only (D1, D2).
    with pytest.raises(Exception):  # noqa: B017 - check_url's own error type
        check_url("GET", BLM_QUERY_URL + "?f=json")


def test_blm_client_refuses_a_redirect_and_any_hop_off_the_list(
    pages_of_50: None, tmp_path: Path
) -> None:
    fake = FakeBlm(synthetic_townships())
    fake.page_override = lambda q: httpx.Response(
        302, headers={"Location": "https://example.org/elsewhere"}
    )
    problems, _ = run_blm(fake, tmp_path / ss.PLSS_FILE)
    assert problems == ["plss: HTTP 302 from BLM on 1/query"]

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("the guard must refuse before any transport call")

    with ss.blm_client(httpx.MockTransport(handler)) as client:
        with pytest.raises(ss.PlssBuildError, match="allow-list"):
            client.get("https://example.org/arcgis/rest/services/x")
        with pytest.raises(ss.PlssBuildError, match="allow-list"):
            client.post(BLM_QUERY_URL)


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        (blm_layer_meta(name="PLSS Section"), "is 'PLSS Section', not 'PLSS Township'"),
        (blm_layer_meta(fields=[{"name": "PLSSID"}]), "lacks field(s)"),
        (blm_layer_meta(maxRecordCount=None), "no usable maxRecordCount"),
        (blm_layer_meta(maxRecordCount=True), "no usable maxRecordCount"),
        (blm_layer_meta(geometryType="esriGeometryPoint"), "not a polygon layer"),
    ],
)
def test_blm_layer_metadata_is_confirmed(
    pages_of_50: None, tmp_path: Path, meta: dict[str, Any], message: str
) -> None:
    fake = FakeBlm(synthetic_townships(), meta=meta)
    problems, _ = run_blm(fake, tmp_path / ss.PLSS_FILE)
    assert len(problems) == 1 and message in problems[0]
    assert len(fake.requests) == 1  # nothing queried past the metadata


def page(features: list[Any], **extra: Any) -> httpx.Response:
    return httpx.Response(
        200, json={"spatialReference": {"wkid": 4326}, "features": features, **extra}
    )


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (httpx.Response(503, text="<html>maintenance</html>"), "HTTP 503 from BLM on 1/query"),
        (httpx.Response(200, text="<html>not json</html>"), "is not JSON"),
        (httpx.Response(200, json=[1, 2]), "is not a JSON object"),
        (httpx.Response(200, content=b'{"features": "\xff"}'), "is not UTF-8"),
        (httpx.Response(200, json={"count": 3}), "has no feature list"),
        (
            httpx.Response(
                200,
                json={
                    "spatialReference": {"wkid": 102100},
                    "features": [blm_feature(*synthetic_townships()[0])],
                },
            ),
            "not in EPSG:4326",
        ),
        (page([{"attributes": {"PLSSID": "XX"}, "geometry": {"rings": []}}]), "malformed PLSSID"),
        (page([{"geometry": {"rings": []}}]), "without attributes"),
        (
            page([{"attributes": {"PLSSID": "NM230010N0010E0"}, "geometry": {"rings": []}}]),
            "has no geometry",
        ),
        (
            page([{"attributes": {"PLSSID": "NM230010N0010E0"}, "geometry": {"rings": [[[1]]]}}]),
            "malformed vertex",
        ),
        (
            page(
                [{"attributes": {"PLSSID": "NM230010N0010E0"}, "geometry": {"rings": [[["a", 1]]]}}]
            ),
            "non-numeric coordinate",
        ),
        (
            httpx.Response(
                200,
                content=b'{"spatialReference": {"wkid": 4326}, "features": [{"attributes": '
                b'{"PLSSID": "NM230010N0010E0"}, "geometry": {"rings": [[[1e999, 1]]]}}]}',
            ),
            "non-finite coordinate",
        ),
        (page([], note="see /geodata/x/"), "leak marker"),
    ],
)
def test_blm_bad_pages_fail(
    pages_of_50: None, tmp_path: Path, reply: httpx.Response, message: str
) -> None:
    fake = FakeBlm(synthetic_townships())
    fake.page_override = lambda q: reply
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(fake, out)
    assert len(problems) == 1 and message in problems[0]
    assert not out.exists()


@pytest.mark.parametrize(
    ("count", "message"),
    [({"count": "many"}, "count is missing"), ({}, "count is missing")],
)
def test_blm_count_must_be_an_integer(
    pages_of_50: None, tmp_path: Path, count: dict[str, Any], message: str
) -> None:
    fake = FakeBlm(synthetic_townships())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("returnCountOnly") == "true":
            return httpx.Response(200, json=count)
        return fake(request)

    with ss.blm_client(httpx.MockTransport(handler)) as client:
        problems = ss.refresh_plss(client, sleep=lambda _s: None, out=tmp_path / "x.gz")
    assert len(problems) == 1 and message in problems[0]


@pytest.mark.parametrize(
    ("attribute", "value", "message"),
    [
        ("PLSS_TILE_MAX_BYTES", 2_000, "a BLM response is larger than"),
        ("PLSS_TOTAL_MAX_BYTES", 20_000, "the BLM responses are larger than"),
    ],
)
def test_blm_byte_ceilings(
    pages_of_50: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attribute: str,
    value: int,
    message: str,
) -> None:
    monkeypatch.setattr(ss, attribute, value)
    out = tmp_path / ss.PLSS_FILE
    problems, _ = run_blm(FakeBlm(synthetic_townships()), out)
    assert len(problems) == 1 and message in problems[0]
    assert not out.exists()


def test_blm_labels_are_sanitized_and_shape_checked(pages_of_50: None, tmp_path: Path) -> None:
    towns = synthetic_townships()
    towns[0] = (towns[0][0], "  1N\n 1E  ", towns[0][2])
    towns[1] = (towns[1][0], "see 10.0.0.7", towns[1][2])
    out = tmp_path / ss.PLSS_FILE
    assert run_blm(FakeBlm(towns), out)[0] == []
    rows = {r[0]: r for r in read(out)["data"]}
    assert rows[towns[0][0]][1] == "1N 1E"
    assert "10.0.0.7" not in rows[towns[1][0]][1]


def test_blm_integer_meridian_codes_are_normalized(pages_of_50: None, tmp_path: Path) -> None:
    fake = FakeBlm(synthetic_townships())
    for feature in fake.features:
        feature["attributes"]["PRINMERCD"] = 23
    out = tmp_path / ss.PLSS_FILE
    assert run_blm(fake, out)[0] == []
    assert {r[2] for r in read(out)["data"]} == {"23"}


def test_blm_snapshot_is_read_unchanged_by_the_server(
    pages_of_50: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rgis_mcp import resources

    fake = FakeBlm(synthetic_townships())
    assert run_blm(fake, tmp_path / ss.PLSS_FILE)[0] == []
    original = ss.snapshot_path
    monkeypatch.setattr(
        ss, "snapshot_path", lambda n: tmp_path / ss.PLSS_FILE if n == "plss" else original(n)
    )
    assert ss.check() == []
    monkeypatch.setattr(snapshots, "STATIC_DIR", tmp_path)
    snapshots.snapshot.cache_clear()
    plss.townships.cache_clear()
    try:
        table = plss.townships()
        assert table is not None and len(table.by_id) == 192
        assert table.source.startswith("GET gis.blm.gov/arcgis/rest/services/Cadastral/")
        ref = resources.plss_reference()
        assert ref["available"] is True and ref["source"] == table.source
        assert ref["townshipsDataset"]["name"] == "PLSS Township"
        assert ref["townshipsDataset"]["layer"] == 1
        assert "0.0001 degrees" in ref["note"]
        assert ref["sectionsDataset"]["uuid"] == plss.SECTION_UUID
    finally:
        snapshots.snapshot.cache_clear()
        plss.townships.cache_clear()


def test_refresh_plss_rejects_an_unknown_source(tmp_path: Path) -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as client:
        assert ss.refresh_plss(client, source="ftp", out=tmp_path / "x.gz") == [
            "plss: unknown source 'ftp'; choose from ['blm', 'gstore']"
        ]


def test_cli_defaults_to_blm_and_accepts_gstore(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, bool]] = []

    def fake_refresh(client: httpx.Client, *, source: str = "blm", **_: Any) -> list[str]:
        guarded = _blm_guard_installed(client)
        seen.append((source, guarded))
        return []

    monkeypatch.setattr(ss, "refresh_plss", fake_refresh)
    assert ss.main(["refresh", "plss"]) == 0
    assert ss.main(["refresh", "plss", "--plss-source", "gstore"]) == 0
    assert ss.main(["refresh", "plss", "--plss-source=blm"]) == 0
    assert seen == [("blm", True), ("gstore", False), ("blm", True)]
    assert ss.main(["refresh", "plss", "--plss-source", "ftp"]) == 2
    assert ss.main(["refresh", "plss", "--plss-source"]) == 2
    assert ss.main(["refresh", "plss", "--bogus"]) == 2
    assert ss.refresh(["plss"], plss_source="ftp") == 2
    assert len(seen) == 3


def _blm_guard_installed(client: httpx.Client) -> bool:
    return ss._blm_guard in client.event_hooks["request"]
