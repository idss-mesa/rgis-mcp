"""Golden STAC Items for the six DESIGN.md section 6 cases (plus NM911 enriched).

Each case maps a recorded GSToRE record (``tests/fixtures``) with ``clean=sanitize`` and
compares the whole Item with ``tests/golden/stac_<case>.json``. After a deliberate change
to the mapping (bump ``PROFILE_VERSION``), review the diff and regenerate:

    RGIS_UPDATE_GOLDEN=1 uv run pytest tests/crosswalk/test_golden_stac.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from rgis_mcp.crosswalk import to_item
from rgis_mcp.sanitize import sanitize
from tests.crosswalk.cases import golden_cases

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
UPDATE = os.environ.get("RGIS_UPDATE_GOLDEN") == "1"
CASES = golden_cases()


def _dump(item: object) -> str:
    return json.dumps(item, indent=1, ensure_ascii=False) + "\n"


@pytest.mark.parametrize("case", sorted(CASES))
def test_golden_stac(case: str) -> None:
    hit, enrichment = CASES[case]
    item = to_item(hit, clean=sanitize, enrichment=enrichment)
    path = GOLDEN / f"stac_{case}.json"
    if UPDATE or not path.exists():
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(_dump(item), "utf-8")
        if not UPDATE:
            pytest.fail(f"wrote missing golden {path.name}; review it and rerun")
    assert _dump(item) == path.read_text("utf-8")


def test_no_stale_goldens() -> None:
    wanted = {f"stac_{c}.json" for c in CASES}
    present = {p.name for p in GOLDEN.glob("stac_*.json")}
    assert present <= wanted, f"remove stale goldens: {sorted(present - wanted)}"


def test_golden_highlights() -> None:
    """The points DESIGN.md section 6 calls out, asserted directly (not only by diff)."""
    items = {c: to_item(h, clean=sanitize, enrichment=e) for c, (h, e) in CASES.items()}
    nm911 = items["nm911_vector"]["properties"]
    assert nm911["rgis:serving_epsg"] == 4326 and "proj:code" not in nm911  # E24
    assert nm911["rgis:datetime_source"] == "title"
    assert (nm911["start_datetime"], nm911["end_datetime"]) == (
        "2026-11-01T00:00:00Z",
        "2026-11-30T23:59:59Z",
    )
    enriched = items["nm911_vector_enriched"]
    # Its FGDC time period is the publication date (<current>), not content time: the
    # title's month wins over the metadata caldate 20261130 (#5).
    assert enriched["properties"]["rgis:datetime_source"] == "title"
    assert (enriched["properties"]["start_datetime"], enriched["properties"]["end_datetime"]) == (
        "2026-11-01T00:00:00Z",
        "2026-11-30T23:59:59Z",
    )
    assert "rgis:temporal_metadata" not in enriched["properties"]
    assert "rgis:temporal_reference" not in enriched["properties"]
    assert [x["rel"] for x in enriched["links"]][:2] == ["wms", "rgis:wfs"]
    assert enriched["links"][0]["wms:layers"] == ["NM911_Address_202611"]
    assert "sci:citation" in enriched["properties"]
    naip = items["naip_2024_county_mosaic"]["properties"]
    assert naip["proj:code"] == "EPSG:26912" and "rgis:serving_epsg" not in naip
    prism = items["prism_normals_conus"]
    assert prism["bbox"][0] < -120  # a CONUS box, outside New Mexico
    assert prism["properties"]["start_datetime"] == "1971-01-01T00:00:00Z"
    assert prism["properties"]["end_datetime"] == "2000-12-31T23:59:59Z"
    quad = items["naip_2014_quarter_quad"]["properties"]
    assert quad["datetime"] == "2014-06-09T00:00:00Z"
    file_item = items["file_plan_inventory"]
    assert file_item["properties"]["start_datetime"] == "2021-12-01T00:00:00Z"
    assert not any(x["rel"].startswith("rgis:w") for x in file_item["links"])
    assert "attributes" not in file_item["assets"]
    county = items["county_services_empty"]
    derived = [x for x in county["links"] if x.get("rgis:derived")]
    assert [x["rel"] for x in derived] == ["rgis:wms", "rgis:wfs"]
