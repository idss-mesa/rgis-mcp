#!/usr/bin/env python3
"""Refresh the bundled GSToRE snapshots in ``src/rgis_mcp/resources_static/``.

    uv run python scripts/snapshot_static.py check     # offline: the snapshots are well formed
    uv run python scripts/snapshot_static.py refresh   # LIVE: 3 GET requests to GSToRE

The snapshots are the offline fallbacks of DESIGN.md section 5: the theme folder tree
(``folders.json``), the top level of the legacy category tree
(``search/categories.json``) and the 33 county extents (``search/nm_counties.json``).
They are flagged stale by the tools that serve them. The tribal-area snapshot needs WFS
geometry and arrives with the place resolver (M3).

``refresh`` sends three GETs, each checked against the allow-list and paced at one
request per second (DESIGN.md D9). A snapshot is written only when its shape checks
pass and it carries no upstream leak.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from rgis_mcp.config import GSTORE_BASE_URL  # noqa: E402
from rgis_mcp.gstore import endpoints as ep  # noqa: E402
from rgis_mcp.gstore.client import endpoint_label, user_agent  # noqa: E402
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


#: name -> (route, route parts, query, shape check)
SNAPSHOTS: dict[
    str, tuple[ep.Route, dict[str, str], dict[str, str], Callable[[Any], list[str]]]
] = {
    "folders": (ep.FOLDERS, {}, {}, _check_folders),
    "categories": (ep.CATEGORIES, {}, {}, _check_categories),
    "counties": (ep.GAZETTEER, {"name": "nm_counties"}, {"limit": "40"}, _check_counties),
}


def snapshot_path(name: str) -> Path:
    return STATIC / f"{name}.snapshot.json"


def check() -> list[str]:
    problems: list[str] = []
    for name, (_route, _parts, _query, shape) in SNAPSHOTS.items():
        path = snapshot_path(name)
        if not path.exists():
            problems.append(f"{path.name}: missing")
            continue
        text = path.read_text(encoding="utf-8")
        problems += [f"{path.name}: upstream leak /{p}/" for p in leaks(text)]
        doc = json.loads(text)
        if doc.get("format") != SNAPSHOT_FORMAT or not doc.get("retrieved"):
            problems.append(f"{path.name}: missing format or retrieved date")
        problems += [f"{path.name}: {p}" for p in shape(doc.get("data"))]
    return problems


def refresh() -> int:
    problems: list[str] = []
    with httpx.Client(
        headers={"User-Agent": user_agent("snapshot-refresh")},
        timeout=httpx.Timeout(60.0, connect=15.0),
        follow_redirects=False,
    ) as client:
        for name, (route, parts, query, shape) in SNAPSHOTS.items():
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
            snapshot_path(name).write_text(
                json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8"
            )
    for problem in problems:
        print("SNAPSHOT:", problem)
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["refresh"]:
        return refresh()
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
