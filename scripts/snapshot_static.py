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

They are flagged stale by the tools that serve them. Every GET is checked against the
allow-list and paced at one request per second or slower (DESIGN.md D9). A snapshot is
written only when its shape checks pass and it carries no upstream leak.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from rgis_mcp.catalog.index import SNAPSHOT_PATH as INDEX_PATH  # noqa: E402
from rgis_mcp.catalog.index import DatasetIndex, crawl  # noqa: E402
from rgis_mcp.config import GSTORE_BASE_URL, CacheConfig, UpstreamConfig  # noqa: E402
from rgis_mcp.gstore import endpoints as ep  # noqa: E402
from rgis_mcp.gstore.client import GstoreClient, endpoint_label, user_agent  # noqa: E402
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


#: Snapshots built by their own refresh function (not one plain JSON GET).
SPECIAL: dict[str, Callable[[Any], list[str]]] = {"tribal": _check_tribal, "index": _check_index}


def snapshot_path(name: str) -> Path:
    return INDEX_PATH if name == "index" else STATIC / f"{name}.snapshot.json"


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
    wanted = names or known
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
