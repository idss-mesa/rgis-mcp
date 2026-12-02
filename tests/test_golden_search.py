"""Golden search tests (the M3 exit check).

Each case runs ``rgis_search_datasets`` against the bundled index snapshot with no upstream
request, and compares a stable digest of the answer (strategy, totals, the ranked uuids and
fit scores, the filters reported) with ``tests/golden/<case>.json``.

The goldens are derived from the bundled snapshot, not from upstream responses. After
``snapshot_static.py refresh index`` (or a ranking change), review the diff and regenerate:

    RGIS_UPDATE_GOLDEN=1 uv run pytest tests/test_golden_search.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp.places.resolve import counties
from rgis_mcp.server import RgisServer
from tests.fixture_router import FixtureRouter
from tests.helpers import call_ok

GOLDEN = Path(__file__).resolve().parent / "golden"
UPDATE = os.environ.get("RGIS_UPDATE_GOLDEN") == "1"

CASES: dict[str, dict[str, Any]] = {
    # A county: overlap, not GSToRE's inside-only box (E6); county layers rank first.
    "bernalillo_vector": {"place": "Bernalillo County", "data_type": "vector", "limit": 10},
    # Only what lies inside the county.
    "bernalillo_inside": {
        "place": "Bernalillo County",
        "data_type": "vector",
        "bbox_match": "inside",
        "limit": 10,
    },
    # A tribal area, files, latest version of each series.
    "zuni_files_latest": {
        "place": "tribal:Zuni",
        "data_type": "file",
        "latest_only": True,
        "limit": 10,
    },
    # A dataset-name prefix (E7: GSToRE has no name filter).
    "name_prefix_latest": {"query": "NM911_Address", "latest_only": True},
    # A quarter-quad, newest first.
    "quarter_quad_newest": {
        "place": "35106-A5-NE",
        "data_type": "vector",
        "sort": "newest",
        "limit": 10,
    },
    # A raw bbox around Santa Fe County, added in 2026, titles A-Z.
    "santa_fe_2026_by_title": {
        "bbox": list(counties()["santa fe"][1]),
        "data_type": "vector",
        "added_after": "2026",
        "sort": "title",
        "limit": 10,
    },
}


def _digest(out: dict[str, Any]) -> dict[str, Any]:
    return {
        "strategy": out["strategy"],
        "total": out.get("total"),
        "complete": out["complete"],
        "resolvedPlace": out.get("resolvedPlace"),
        "appliedFilters": out["appliedFilters"],
        "unsupportedFilters": out.get("unsupportedFilters", []),
        "results": [
            {k: r[k] for k in ("uuid", "name", "added", "fit") if k in r} for r in out["results"]
        ],
    }


@pytest.mark.parametrize("case", sorted(CASES))
async def test_golden_search(srv: RgisServer, router: FixtureRouter, case: str) -> None:
    out = await call_ok(srv, "rgis_search_datasets", CASES[case])
    assert router.calls == [], "golden cases must be answered locally"
    assert out["index"]["source"] == "snapshot"
    digest = _digest(out)
    path = GOLDEN / f"search_{case}.json"
    if UPDATE or not path.exists():
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(json.dumps(digest, indent=1, ensure_ascii=False) + "\n", "utf-8")
        if not UPDATE:
            pytest.fail(f"wrote missing golden {path.name}; review it and rerun")
    assert digest == json.loads(path.read_text("utf-8"))


def test_no_stale_goldens() -> None:
    wanted = {f"search_{c}.json" for c in CASES}
    present = {p.name for p in GOLDEN.glob("search_*.json")}
    assert present <= wanted, f"remove stale goldens: {sorted(present - wanted)}"
