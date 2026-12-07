"""Recorded GSToRE records (and enrichments) for the crosswalk goldens (DESIGN.md section 6).

Every record comes from a recorded, scrubbed fixture under ``tests/fixtures`` (found
through the manifest); nothing here calls the server or the network. The NM911
enrichment is built from the recorded FGDC metadata and WMS GetCapabilities documents
with the server's own parsers, as ``rgis_get_dataset(as_stac=true)`` will.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Any

from rgis_mcp.access.metadata import summarize_fgdc
from rgis_mcp.access.ogc import parse_wms_capabilities
from rgis_mcp.crosswalk import Enrichment, build_citation
from tests.fixture_router import BASE, FIXTURES, load_manifest

NM911 = "500d30ed-17c4-4350-aedb-0228f48a9f0d"
NAIP_2024 = "1019ba94-2978-4978-b584-668cde3f5f0d"
PRISM_PREFIX = "1b60d70e"
QUARTER_QUAD = "f96b7553-5217-4454-ae70-67fa9d2a4b0b"
FILE_RECORD = "29ab1953-4d19-4885-8db6-e99b90c56eda"
COUNTY_NO_SERVICES = "1aa6acca-8b20-43cc-9463-1098d0b1e7f8"
QUARTER_QUAD_BOX = "box=-106.76%2C34.99%2C-106.615%2C35.135"
#: Access date used in the golden citation (fixed so the golden is stable).
ACCESSED = dt.date(2026, 12, 3)


def _entry(predicate: Callable[[str], bool]) -> dict[str, Any]:
    matches = [e for k, e in sorted(load_manifest().items()) if predicate(k)]
    assert matches, "no recorded fixture matches"
    return matches[0]


def _body(entry: dict[str, Any]) -> str:
    raw = (FIXTURES / entry["file"]).read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def services_json(uuid: str) -> dict[str, Any]:
    """The recorded ``datasets/<uuid>/services.json`` body."""
    entry = _entry(lambda k: k == f"GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json")
    assert entry["status"] == 200
    body: dict[str, Any] = json.loads(_body(entry))
    return body


def search_hit(uuid_prefix: str, key_fragment: str = "search/datasets.json") -> dict[str, Any]:
    """The first recorded search hit whose uuid starts with ``uuid_prefix``."""
    for key, entry in sorted(load_manifest().items()):
        if key_fragment not in key or "search/datasets.json" not in key:
            continue
        if entry["status"] != 200:
            continue
        for hit in json.loads(_body(entry)).get("results", []):
            if str(hit.get("uuid", "")).startswith(uuid_prefix):
                return dict(hit)
    raise AssertionError(f"no recorded search hit for {uuid_prefix}")


def nm911_enrichment() -> Enrichment:
    """NM911 enrichment from the recorded FGDC metadata and WMS capabilities."""
    fgdc = _entry(lambda k: f"datasets/{NM911}/metadata/FGDC-STD-001-1998.xml" in k)
    meta = summarize_fgdc(_body(fgdc))
    caps = _entry(lambda k: f"datasets/{NM911}/services/ogc/wms" in k and "GetCapabilities" in k)
    layers = tuple(layer.name for layer in parse_wms_capabilities(_body(caps)).layers)
    assert layers == ("NM911_Address_202611",)
    tp = meta.time_period
    assert tp is not None and meta.title and meta.publication_date
    citation = build_citation(
        originators=meta.originators,
        year=meta.publication_date[:4],
        title=meta.title,
        url=f"{BASE}datasets/{NM911}/metadata/FGDC-STD-001-1998.html",
        accessed=ACCESSED,
    )
    return Enrichment(
        abstract=meta.abstract,
        start=tp.start,
        end=tp.end,
        temporal_source="fgdc",
        # FGDC <current>: "publication date" here, so the title's date wins (#5).
        temporal_reference=tp.reference,
        originators=tuple(meta.originators),
        citation=citation,
        wms_layers=layers,
    )


def golden_cases() -> dict[str, tuple[dict[str, Any], Enrichment | None]]:
    """case name -> (raw record, enrichment)."""
    return {
        "nm911_vector": (services_json(NM911), None),
        "nm911_vector_enriched": (services_json(NM911), nm911_enrichment()),
        "naip_2024_county_mosaic": (services_json(NAIP_2024), None),
        "prism_normals_conus": (search_hit(PRISM_PREFIX), None),
        "naip_2014_quarter_quad": (search_hit(QUARTER_QUAD, QUARTER_QUAD_BOX), None),
        "file_plan_inventory": (services_json(FILE_RECORD), None),
        "county_services_empty": (services_json(COUNTY_NO_SERVICES), None),
    }
