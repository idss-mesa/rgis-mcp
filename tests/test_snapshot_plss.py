"""``scripts/snapshot_static.py refresh plss`` against a fake GSToRE (no network).

The township layer is simulated: a synthetic 16 x 12 grid of made-up townships over the
real layer extent, answered per BBOX (intersecting boxes, so tiles share their edge
townships). Capabilities come from the recorded township GetCapabilities fixture.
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
        problems = ss.refresh_plss(client, sleep=sleeps.append, out=out)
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
    assert doc["source"].startswith("GET gstore.unm.edu/apps/rgis/datasets/c2bc5cff")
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
        problems = ss.refresh_plss(client, sleep=lambda _s: None, out=tmp_path / "c.gz")
    assert "the township count failed" in problems[0]

    def count_error(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("RESULTTYPE") == "hits":
            return httpx.Response(503, content=b"maintenance")
        return FakeLayer(synthetic_townships())(request)

    with httpx.Client(transport=httpx.MockTransport(count_error)) as client:
        problems = ss.refresh_plss(client, sleep=lambda _s: None, out=tmp_path / "d.gz")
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
