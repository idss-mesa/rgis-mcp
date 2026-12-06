#!/usr/bin/env python3
"""Refresh the bundled GSToRE snapshots in ``src/rgis_mcp/resources_static/``.

    uv run python scripts/snapshot_static.py check              # offline: snapshots well formed
    uv run python scripts/snapshot_static.py refresh [NAME...]  # LIVE; default: every snapshot

The snapshots are the offline fallbacks of DESIGN.md section 5:

* ``folders``: the theme folder tree (``folders.json``; 1 GET).
* ``categories``: the top level of the legacy category tree (1 GET).
* ``counties``: the 33 county extents (``search/nm_counties.json``; 1 GET).
* ``tribal``: the extents of the 38 tribal areas in the 2020 Census AIANNH layer, from
  one streamed WFS GetFeature of about 2.3 MB (1 GET). No gazetteer has tribal areas
  (RESEARCH.md E11).
* ``index``: the D13 local index of every vector and file record (about 21 GETs of 100
  records, 5-20 s each), gzipped. It is the fallback until the server's own crawl lands.
* ``plss``: the PLSS township boxes of BLM CadNSDI 2021 (about 3,300 rows, gzipped as
  ``plss_townships.snapshot.json.gz``): one GetCapabilities (D7), one ``RESULTTYPE=hits``
  count and a 4 x 4 grid of streamed GetFeature tiles (18 GETs, a one-off layer harvest of
  roughly 20 MB). Never part of the default refresh: name it explicitly. Optional: the
  server works without it (PLSS lookups then say so) and ``check`` validates it only
  when present.

They are flagged stale by the tools that serve them. Every GET is checked against the
allow-list and paced at one request per second or slower (DESIGN.md D9). A snapshot is
written only when its shape checks pass and it carries no upstream leak.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import io
import json
import math
import re
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as DET
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from rgis_mcp.access.ogc import (  # noqa: E402
    OgcError,
    parse_hits,
    parse_wfs_capabilities,
    pick_layer,
)
from rgis_mcp.access.ogc_fetch import fmt_bbox, wfs_capabilities_params  # noqa: E402
from rgis_mcp.catalog.index import SNAPSHOT_PATH as INDEX_PATH  # noqa: E402
from rgis_mcp.catalog.index import DatasetIndex, crawl  # noqa: E402
from rgis_mcp.config import GSTORE_BASE_URL, CacheConfig, UpstreamConfig  # noqa: E402
from rgis_mcp.gstore import endpoints as ep  # noqa: E402
from rgis_mcp.gstore.client import GstoreClient, endpoint_label, user_agent  # noqa: E402
from rgis_mcp.places import plss  # noqa: E402
from scripts.record_fixtures import leaks  # noqa: E402

STATIC = ROOT / "src" / "rgis_mcp" / "resources_static"
SNAPSHOT_FORMAT = 1
NM_COUNTIES = 33


def _count_nodes(node: Any) -> int:
    if not isinstance(node, dict):
        return 0
    return 1 + sum(_count_nodes(c) for c in node.get("children") or [])


def _check_folders(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("children"), list):
        return ["folders: root is not a node with children"]
    nodes = _count_nodes(data)
    return [] if nodes >= 100 else [f"folders: only {nodes} nodes"]


def _check_categories(data: Any) -> list[str]:
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return ["categories: no results"]
    if not all(isinstance(r, dict) and isinstance(r.get("text"), str) for r in rows):
        return ["categories: a result without text"]
    return []


def _check_counties(data: Any) -> list[str]:
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) != NM_COUNTIES:
        return [f"counties: expected {NM_COUNTIES} results"]
    for row in rows:
        box = row.get("box") if isinstance(row, dict) else None
        if not (isinstance(box, list) and len(box) == 4 and box[0] < box[2] and box[1] < box[3]):
            return [f"counties: bad box for {row!r:.60}"]
    return []


#: The 2020 Census AIANNH layer for New Mexico (search ``title=AIANNH``; RESEARCH.md E25).
TRIBAL_UUID = "c8d1a36f-5db3-4dd5-a140-1be1adbc5a13"
TRIBAL_TYPENAME = "tl_2020_35_aiannh20"
TRIBAL_FIELDS = ("NAMELSAD20", "NAME20", "GEOID20", "LSAD20", "AIANNHNS20")
TRIBAL_MIN = 30
TRIBAL_MAX_BYTES = 16 * 1024 * 1024
INDEX_MIN_RECORDS = 1500


def _check_tribal(data: Any) -> list[str]:
    if not isinstance(data, list) or len(data) < TRIBAL_MIN:
        return [f"tribal: fewer than {TRIBAL_MIN} areas"]
    for row in data:
        box = row.get("bbox") if isinstance(row, dict) else None
        if not (isinstance(row.get("name"), str) and row["name"]):
            return ["tribal: an area without a name"]
        if not (isinstance(box, list) and len(box) == 4 and box[0] <= box[2] and box[1] <= box[3]):
            return [f"tribal: bad box for {row.get('name')!r:.60}"]
        if not (box[0] >= -109.1 and box[2] <= -102.8 and box[1] >= 31.3 and box[3] <= 37.1):
            return [f"tribal: box outside New Mexico for {row.get('name')!r:.60}"]
    return []


def _check_index(data: Any) -> list[str]:
    if not isinstance(data, list) or len(data) < INDEX_MIN_RECORDS:
        return [f"index: fewer than {INDEX_MIN_RECORDS} records"]
    taxonomies = {row.get("taxonomy") for row in data if isinstance(row, dict)}
    if not taxonomies <= {"vector", "file"}:
        return [f"index: unexpected taxonomies {sorted(map(str, taxonomies))}"]
    uuids = [row.get("uuid") for row in data]
    if len(set(uuids)) != len(uuids):
        return ["index: duplicate uuids"]
    return []


#: name -> (route, route parts, query, shape check)
SNAPSHOTS: dict[
    str, tuple[ep.Route, dict[str, str], dict[str, str], Callable[[Any], list[str]]]
] = {
    "folders": (ep.FOLDERS, {}, {}, _check_folders),
    "categories": (ep.CATEGORIES, {}, {}, _check_categories),
    "counties": (ep.GAZETTEER, {"name": "nm_counties"}, {"limit": "40"}, _check_counties),
}


# ---------------------------------------------------------------------- PLSS townships

PLSS_FILE = f"{plss.SNAPSHOT_NAME}.snapshot.json.gz"
PLSS_FIELDS = ("PLSSID", "TWNSHPLAB", "PRINMERCD")
#: Tiles per side over the layer extent (16 tiles: about 200 townships, 1-2 MB each).
PLSS_GRID = 4
PLSS_MAXFEATURES = 1000
PLSS_TILE_MAX_BYTES = 8 * 1024 * 1024
PLSS_TOTAL_MAX_BYTES = 40_000_000
#: GetCapabilities + hits + 16 tiles = 18; anything past this aborts the build.
PLSS_MAX_REQUESTS = 20
PLSS_MIN = 3000
PLSS_MAX_SPAN = 0.5


def _check_plss(data: Any) -> list[str]:
    """Rows ``[PLSSID, TWNSHPLAB, PRINMERCD, west, south, east, north]``, unique, in NM."""
    if not isinstance(data, list) or len(data) < PLSS_MIN:
        return [f"plss: fewer than {PLSS_MIN} townships"]
    seen: set[str] = set()
    lw, ls, le, ln = plss.NM_LIMITS
    for row in data:
        if not (isinstance(row, list) and len(row) == 7 and isinstance(row[0], str)):
            return [f"plss: malformed row {row!r:.60}"]
        plssid, label, code, *box = row
        if plss.decode_plssid(plssid) is None:
            return [f"plss: bad PLSSID {plssid!r:.30}"]
        if plssid in seen:
            return [f"plss: duplicate PLSSID {plssid}"]
        seen.add(plssid)
        if not (isinstance(label, str) and len(label) <= 40):
            return [f"plss: bad label for {plssid}"]
        if code != plssid[2:4]:
            return [f"plss: meridian code {code!r:.8} disagrees with {plssid}"]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in box):
            return [f"plss: bad box for {plssid}"]
        w, s, e, n = box
        if not (lw <= w < e <= le and ls <= s < n <= ln):
            return [f"plss: box outside New Mexico for {plssid}"]
        if e - w > PLSS_MAX_SPAN or n - s > PLSS_MAX_SPAN:
            return [f"plss: box too large for {plssid}"]
    return []


class PlssBuildError(Exception):
    """The PLSS build stops; nothing is written."""


class _Budget:
    def __init__(self, sleep: Callable[[float], None]) -> None:
        self.requests = 0
        self.bytes = 0
        self.sleep = sleep

    def count(self) -> None:
        if self.requests >= PLSS_MAX_REQUESTS:
            raise PlssBuildError(f"more than {PLSS_MAX_REQUESTS} requests")
        if self.requests:
            self.sleep(1.0)  # one request per second or slower (D9)
        self.requests += 1


class _Body(io.RawIOBase):
    """A streamed response body for ``iterparse``, refusing it past the byte ceilings."""

    def __init__(self, chunks: Iterator[bytes], budget: _Budget) -> None:
        self._chunks = chunks
        self._pending = b""
        self._budget = budget
        self.size = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while not self._pending:
            chunk = next(self._chunks, None)
            if chunk is None:
                return 0
            self.size += len(chunk)
            self._budget.bytes += len(chunk)
            if self.size > PLSS_TILE_MAX_BYTES:
                raise PlssBuildError(f"a tile is larger than {PLSS_TILE_MAX_BYTES} bytes")
            if self._budget.bytes > PLSS_TOTAL_MAX_BYTES:
                raise PlssBuildError(f"the tiles are larger than {PLSS_TOTAL_MAX_BYTES} bytes")
            self._pending = chunk
        n = min(len(buffer), len(self._pending))
        buffer[:n] = self._pending[:n]
        self._pending = self._pending[n:]
        return n


def _plss_request(
    client: httpx.Client, route: ep.Route, params: dict[str, str], budget: _Budget
) -> httpx.Request:
    request = client.build_request(
        "GET", GSTORE_BASE_URL + route.path(uuid=plss.TOWNSHIP_UUID), params=params
    )
    ep.check_url("GET", str(request.url))
    ep.check_params(route.family, list(request.url.params.multi_items()))
    budget.count()
    return request


def _plss_text(
    client: httpx.Client, route: ep.Route, params: dict[str, str], budget: _Budget
) -> str:
    request = _plss_request(client, route, params, budget)
    response = client.send(request)
    print(f"  {response.status_code} {endpoint_label('GET', str(request.url))}")
    if response.status_code != 200:
        raise PlssBuildError(f"HTTP {response.status_code} on {params.get('REQUEST')}")
    if len(response.content) > PLSS_TILE_MAX_BYTES:
        raise PlssBuildError("a capabilities or count answer is too large")
    return response.text


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _coordinates(text: str) -> list[tuple[float, float]]:
    out = []
    for pair in text.split():
        x, y = pair.split(",")[:2]
        out.append((float(x), float(y)))
    return out


def _plss_member(member: Any) -> tuple[str, str, str, list[float]] | None:
    """PLSSID, label, meridian code and the feature's ``gml:boundedBy`` box (present
    because the geometry is requested), else the extent of its coordinates."""
    feature = next(iter(member), None)
    if feature is None:
        return None
    fields: dict[str, str] = {}
    bounded: list[tuple[float, float]] = []
    every: list[tuple[float, float]] = []
    for child in feature:
        name = _local(child.tag)
        if name == "boundedBy":
            for el in child.iter():
                if _local(el.tag) == "coordinates" and el.text:
                    bounded += _coordinates(el.text)
        elif name in PLSS_FIELDS:
            fields[name] = (child.text or "").strip()
        else:
            for el in child.iter():
                if _local(el.tag) == "coordinates" and el.text:
                    every += _coordinates(el.text)
    points = bounded or every
    plssid = fields.get("PLSSID", "")
    if not points or not plssid:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    box = [round(min(xs), 6), round(min(ys), 6), round(max(xs), 6), round(max(ys), 6)]
    return plssid, fields.get("TWNSHPLAB", ""), fields.get("PRINMERCD", ""), box


def _plss_tile(
    client: httpx.Client, params: dict[str, str], budget: _Budget
) -> list[tuple[str, str, str, list[float]]]:
    request = _plss_request(client, ep.WFS, params, budget)
    response = client.send(request, stream=True)
    rows: list[tuple[str, str, str, list[float]]] = []
    members = 0
    try:
        print(f"  {response.status_code} {endpoint_label('GET', str(request.url))}")
        if response.status_code != 200:
            raise PlssBuildError(f"HTTP {response.status_code} on a tile")
        body = _Body(response.iter_bytes(), budget)
        stream = io.BufferedReader(body)
        root_seen = False
        try:
            for event, el in DET.iterparse(stream, events=("start", "end"), forbid_dtd=True):
                if event == "start":
                    if not root_seen:
                        root_seen = True
                        if _local(el.tag) != "FeatureCollection":
                            raise PlssBuildError(f"a tile answered {_local(el.tag)[:40]!r}")
                    continue
                if _local(el.tag) == "featureMember":
                    members += 1
                    row = _plss_member(el)
                    if row is not None:
                        rows.append(row)
                    el.clear()
        except (DET.ParseError, ValueError):  # also DTDs and bad coordinates
            raise PlssBuildError("a tile is not well-formed GML") from None
    finally:
        response.close()
    if members >= int(params["MAXFEATURES"]):
        raise PlssBuildError(f"tile {params['BBOX']} saturated MAXFEATURES; use more tiles")
    if members != len(rows):
        raise PlssBuildError(f"{members - len(rows)} feature(s) without a PLSSID or a box")
    return rows


def plss_tiles(extent: tuple[float, float, float, float], n: int = PLSS_GRID) -> list[str]:
    """``n x n`` BBOX strings covering ``extent``."""
    w, s, e, nn = extent
    dx, dy = (e - w) / n, (nn - s) / n
    return [
        fmt_bbox((w + i * dx, s + j * dy, w + (i + 1) * dx, s + (j + 1) * dy))
        for j in range(n)
        for i in range(n)
    ]


def build_plss(
    client: httpx.Client, *, sleep: Callable[[float], None] = time.sleep
) -> dict[str, Any]:
    """Harvest the township layer into a snapshot document (raises PlssBuildError)."""
    budget = _Budget(sleep)
    try:
        caps = parse_wfs_capabilities(_plss_text(client, ep.WFS, wfs_capabilities_params(), budget))
    except OgcError as exc:
        raise PlssBuildError(f"capabilities unreadable ({exc.code})") from None
    typename = pick_layer([ft.name for ft in caps.feature_types], plss.TOWNSHIP_LAYER)
    layer = next((ft for ft in caps.feature_types if ft.name == typename), None)
    if layer is None or layer.bbox is None:
        raise PlssBuildError("the township layer or its extent is not in GetCapabilities")
    hits_params = {
        "SERVICE": "WFS",
        "VERSION": "1.1.0",
        "REQUEST": "GetFeature",
        "TYPENAME": layer.name,
        "RESULTTYPE": "hits",
    }
    try:
        hits = parse_hits(_plss_text(client, ep.WFS_HITS, hits_params, budget))
    except OgcError as exc:
        raise PlssBuildError(f"the township count failed ({exc.code})") from None
    tiles = plss_tiles(layer.bbox)
    features: set[tuple[str, tuple[float, ...]]] = set()
    merged: dict[str, list[Any]] = {}
    for tile in tiles:
        params = {
            "SERVICE": "WFS",
            "VERSION": "1.0.0",
            "REQUEST": "GetFeature",
            "TYPENAME": layer.name,
            "BBOX": tile,
            "MAXFEATURES": str(PLSS_MAXFEATURES),
            "PROPERTYNAME": ",".join((*PLSS_FIELDS, "msGeometry")),
        }
        for plssid, label, code, box in _plss_tile(client, params, budget):
            features.add((plssid, tuple(box)))
            row = merged.setdefault(plssid, [plssid, label, code, *box])
            w, s, e, n = row[3:7]
            row[3:7] = [min(w, box[0]), min(s, box[1]), max(e, box[2]), max(n, box[3])]
    multipart = len(features) - len(merged)
    if len(features) < hits:
        raise PlssBuildError(f"{len(features)} townships read but the layer reports {hits}")
    rows = sorted(merged.values(), key=lambda r: r[0])
    meridians: dict[str, int] = {}
    for row in rows:
        meridians[row[2]] = meridians.get(row[2], 0) + 1
    print(
        f"  plss: {len(rows)} townships, {len(features)} features (hits {hits}), "
        f"{multipart} multipart, {budget.requests} requests, {budget.bytes} bytes, "
        f"meridians {meridians}"
    )
    return {
        "format": SNAPSHOT_FORMAT,
        "source": endpoint_label("GET", GSTORE_BASE_URL + ep.WFS.path(uuid=plss.TOWNSHIP_UUID)),
        "dataset": {"uuid": plss.TOWNSHIP_UUID, "typename": layer.name},
        "sections": {"uuid": plss.SECTION_UUID, "typename": plss.SECTION_LAYER},
        "query": {
            "VERSION": "1.0.0",
            "PROPERTYNAME": ",".join((*PLSS_FIELDS, "msGeometry")),
            "MAXFEATURES": str(PLSS_MAXFEATURES),
            "tiles": tiles,
        },
        "retrieved": dt.date.today().isoformat(),
        "hits": hits,
        "features": len(features),
        "multipart": multipart,
        "meridians": meridians,
        "fields": [*PLSS_FIELDS, "west", "south", "east", "north"],
        "data": rows,
    }


def refresh_plss(
    client: httpx.Client,
    *,
    sleep: Callable[[float], None] = time.sleep,
    out: Path | None = None,
) -> list[str]:
    """Build and write the PLSS township snapshot; on any problem write nothing."""
    try:
        doc = build_plss(client, sleep=sleep)
    except PlssBuildError as exc:
        return [f"plss: {exc}"]
    text = json.dumps(doc, ensure_ascii=False)
    found = _check_plss(doc["data"]) + [f"plss: upstream leak /{p}/" for p in leaks(text)]
    if found:
        return found
    _write_doc(out or snapshot_path("plss"), doc)
    return []


#: Snapshots built by their own refresh function (not one plain JSON GET).
SPECIAL: dict[str, Callable[[Any], list[str]]] = {
    "tribal": _check_tribal,
    "index": _check_index,
    "plss": _check_plss,
}
#: Snapshots a build may lack: ``check`` validates them only when present.
OPTIONAL = frozenset({"plss"})
#: Snapshots refreshed only when named (a large, owner-approved harvest).
EXPLICIT_ONLY = frozenset({"plss"})


def snapshot_path(name: str) -> Path:
    if name == "index":
        return INDEX_PATH
    if name == "plss":
        return STATIC / PLSS_FILE
    return STATIC / f"{name}.snapshot.json"


def _read_doc(path: Path) -> tuple[str, Any]:
    raw = path.read_bytes()
    text = (gzip.decompress(raw) if path.suffix == ".gz" else raw).decode("utf-8")
    return text, json.loads(text)


def _write_doc(path: Path, doc: dict[str, Any]) -> None:
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n"
    if path.suffix == ".gz":
        path.write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0))
    else:
        path.write_text(text, encoding="utf-8")


def check() -> list[str]:
    problems: list[str] = []
    shapes = {name: spec[3] for name, spec in SNAPSHOTS.items()} | SPECIAL
    for name, shape in shapes.items():
        path = snapshot_path(name)
        if not path.exists():
            if name not in OPTIONAL:
                problems.append(f"{path.name}: missing")
            continue
        text, doc = _read_doc(path)
        problems += [f"{path.name}: upstream leak /{p}/" for p in leaks(text)]
        if doc.get("format") != SNAPSHOT_FORMAT or not doc.get("retrieved"):
            problems.append(f"{path.name}: missing format or retrieved date")
        problems += [f"{path.name}: {p}" for p in shape(doc.get("data"))]
    return problems


_FEATURE = re.compile(rb"<gml:featureMember>(.*?)</gml:featureMember>", re.S)
_COORDS = re.compile(rb"<gml:coordinates[^>]*>([^<]+)</gml:coordinates>")


def _tribal_rows(member: bytes) -> dict[str, Any] | None:
    xs: list[float] = []
    ys: list[float] = []
    for match in _COORDS.finditer(member):
        for pair in match.group(1).split():
            x, y = pair.split(b",")[:2]
            xs.append(float(x))
            ys.append(float(y))
    if not xs:
        return None

    def field(tag: str) -> str:
        found = re.search(rb"<ms:" + tag.encode() + rb">([^<]*)<", member)
        return found.group(1).decode("latin-1").strip() if found else ""

    return {
        "name": field("NAMELSAD20"),
        "short": field("NAME20"),
        "geoid": field("GEOID20"),
        "lsad": field("LSAD20"),
        "gnisId": field("AIANNHNS20").lstrip("0") or None,
        "bbox": [round(min(xs), 5), round(min(ys), 5), round(max(xs), 5), round(max(ys), 5)],
    }


def refresh_tribal(client: httpx.Client) -> list[str]:
    """One streamed GetFeature of the AIANNH layer; keep names, ids and extents only."""
    route = ep.WFS
    query = {
        "SERVICE": "WFS",
        "VERSION": "1.0.0",
        "REQUEST": "GetFeature",
        "TYPENAME": TRIBAL_TYPENAME,
        "PROPERTYNAME": ",".join(("msGeometry", *TRIBAL_FIELDS)),
        "MAXFEATURES": "80",
    }
    request = client.build_request(
        "GET", GSTORE_BASE_URL + route.path(uuid=TRIBAL_UUID), params=query
    )
    ep.check_url("GET", str(request.url))
    rows: list[dict[str, Any]] = []
    buffer = b""
    total = 0
    response = client.send(request, stream=True)
    try:
        print(f"  {response.status_code} {endpoint_label('GET', str(request.url))}")
        if response.status_code != 200:
            return [f"tribal: HTTP {response.status_code}"]
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > TRIBAL_MAX_BYTES:
                return [f"tribal: body larger than {TRIBAL_MAX_BYTES} bytes"]
            buffer += chunk
            while (found := _FEATURE.search(buffer)) is not None:
                buffer = buffer[found.end() :]
                row = _tribal_rows(found.group(1))
                if row is not None:
                    rows.append(row)
    finally:
        response.close()
    time.sleep(1.0)
    rows.sort(key=lambda r: r["name"])
    text = json.dumps(rows, ensure_ascii=False)
    found_problems = _check_tribal(rows) + [f"upstream leak /{p}/" for p in leaks(text)]
    if found_problems:
        return [f"tribal: {p}" for p in found_problems]
    _write_doc(
        snapshot_path("tribal"),
        {
            "format": SNAPSHOT_FORMAT,
            "source": endpoint_label("GET", str(request.url)),
            "dataset": {"uuid": TRIBAL_UUID, "name": TRIBAL_TYPENAME},
            "query": query,
            "retrieved": dt.date.today().isoformat(),
            "data": rows,
        },
    )
    return []


async def _crawl_index() -> DatasetIndex:
    upstream = UpstreamConfig(user_agent_suffix="snapshot-refresh", max_concurrency=1)
    client = GstoreClient(upstream, CacheConfig(enabled=False))
    try:
        return await crawl(client)
    finally:
        await client.aclose()


def refresh_index() -> list[str]:
    """The D13 crawl through the real client (allow-list, pacing, one request in flight)."""
    started = time.monotonic()
    index = asyncio.run(_crawl_index())
    print(f"  index: {len(index)} records {index.totals} in {time.monotonic() - started:.0f} s")
    doc = index.to_document()
    doc["source"] = "GET gstore.unm.edu/apps/rgis/search/datasets.json (taxonomy=vector|file)"
    text = json.dumps(doc, ensure_ascii=False)
    found = _check_index(doc["data"]) + [f"upstream leak /{p}/" for p in leaks(text)]
    if found:
        return [f"index: {p}" for p in found]
    _write_doc(snapshot_path("index"), doc)
    return []


def refresh(names: list[str] | None = None) -> int:
    known = [*SNAPSHOTS, *SPECIAL]
    wanted = names or [n for n in known if n not in EXPLICIT_ONLY]
    unknown = [n for n in wanted if n not in known]
    if unknown:
        print(f"unknown snapshot(s): {unknown}; choose from {known}")
        return 2
    problems: list[str] = []
    with httpx.Client(
        headers={"User-Agent": user_agent("snapshot-refresh")},
        timeout=httpx.Timeout(60.0, connect=15.0),
        follow_redirects=False,
    ) as client:
        for name, (route, parts, query, shape) in SNAPSHOTS.items():
            if name not in wanted:
                continue
            request = client.build_request(
                "GET", GSTORE_BASE_URL + route.path(**parts), params=query or None
            )
            ep.check_url("GET", str(request.url))
            response = client.send(request)
            time.sleep(1.0)
            print(f"  {response.status_code} {endpoint_label('GET', str(request.url))}")
            if response.status_code != 200:
                problems.append(f"{name}: HTTP {response.status_code}")
                continue
            data = response.json()
            found = shape(data) + [f"upstream leak /{p}/" for p in leaks(response.text)]
            if found:
                problems += [f"{name}: {p}" for p in found]
                continue
            doc = {
                "format": SNAPSHOT_FORMAT,
                "source": endpoint_label("GET", str(request.url)),
                "query": query,
                "retrieved": dt.date.today().isoformat(),
                "data": data,
            }
            _write_doc(snapshot_path(name), doc)
        if "tribal" in wanted:
            problems += refresh_tribal(client)
        if "plss" in wanted:
            problems += refresh_plss(client)
    if "index" in wanted:
        problems += refresh_index()
    for problem in problems:
        print("SNAPSHOT:", problem)
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["refresh"]:
        return refresh(argv[1:])
    if argv[:1] == ["check"]:
        problems = check()
        for problem in problems:
            print("SNAPSHOT:", problem)
        print(f"{len(problems)} problem(s)")
        return 1 if problems else 0
    print(__doc__)
    return 0 if argv[:1] in ([], ["-h"], ["--help"]) else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
