"""Validate crosswalk Items against the vendored STAC 1.1.0 and extension JSON Schemas.

The schemas live in ``tests/schemas`` (``index.json`` maps each schema URL to its file;
``scripts/vendor_stac_schemas.py check`` confirms every ``$ref`` is vendored). The
registry below never touches the network: an unknown ``$ref`` fails the test.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import pytest
from jsonschema import FormatChecker
from jsonschema.validators import validator_for
from referencing import Registry, Resource
from referencing.exceptions import NoSuchResource

from rgis_mcp.crosswalk import (
    PROJ_EXT,
    SCI_EXT,
    STAC_VERSION,
    WEB_MAP_LINKS_EXT,
    Enrichment,
    to_item,
)
from rgis_mcp.sanitize import sanitize
from tests.crosswalk.cases import golden_cases

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
GOLDEN = Path(__file__).resolve().parents[1] / "golden"
ITEM_SCHEMA = f"https://schemas.stacspec.org/v{STAC_VERSION}/item-spec/json-schema/item.json"
INDEX: dict[str, str] = json.loads((SCHEMAS / "index.json").read_text("utf-8"))
RETRIEVED: list[str] = []


def _no_network(uri: str) -> Resource[Any]:
    RETRIEVED.append(uri)
    raise NoSuchResource(ref=uri)


def _registry() -> Registry[Any]:
    resources = [
        (url, Resource.from_contents(json.loads((SCHEMAS / name).read_text("utf-8"))))
        for url, name in INDEX.items()
    ]
    return Registry(retrieve=_no_network).with_resources(resources)


REGISTRY = _registry()

# jsonschema only checks date-time and iri formats when optional packages are installed
# (rfc3339-validator, rfc3987); they are not, so the checks below are implemented here and
# an import-time assertion makes sure every format the vendored schemas declare is checked.
_RFC3339 = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:[Zz]|[+-](\d{2}):(\d{2}))",
    re.A,
)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")
_IRI_FORBIDDEN = re.compile(r"[\x00-\x20\x7f<>\"{}|\\^`]|%(?![0-9A-Fa-f]{2})")


def _is_date_time(value: object) -> bool:
    """RFC 3339 section 5.6 ``date-time``, with real calendar and clock ranges."""
    if not isinstance(value, str):
        return True
    m = _RFC3339.fullmatch(value)
    if m is None:
        return False
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    try:
        dt.date(year, month, day)
    except ValueError:
        return False
    if hour > 23 or minute > 59 or second > 60:  # 60: a leap second
        return False
    return not (m.group(7) and (int(m.group(7)) > 23 or int(m.group(8)) > 59))


def _is_iri_reference(value: object) -> bool:
    """RFC 3987 ``IRI-reference``: no spaces, controls or characters IRIs exclude."""
    return not isinstance(value, str) or _IRI_FORBIDDEN.search(value) is None


def _is_iri(value: object) -> bool:
    """RFC 3987 ``IRI``: an IRI reference that is absolute (has a scheme)."""
    if not isinstance(value, str):
        return True
    return _is_iri_reference(value) and _SCHEME.match(value) is not None


def _format_checker(base: FormatChecker) -> FormatChecker:
    checker = FormatChecker(formats=())
    checker.checkers.update(base.checkers)
    checker.checks("date-time")(_is_date_time)
    checker.checks("iri")(_is_iri)
    checker.checks("iri-reference")(_is_iri_reference)
    checker.checks("uri")(_is_iri)
    checker.checks("uri-reference")(_is_iri_reference)
    return checker


def _declared_formats() -> set[str]:
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("format"), str):
                found.add(node["format"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for name in INDEX.values():
        walk(json.loads((SCHEMAS / name).read_text("utf-8")))
    return found


DECLARED_FORMATS = _declared_formats()
assert {"date-time", "iri", "iri-reference"} <= DECLARED_FORMATS


def _errors(item: dict[str, Any], url: str) -> list[str]:
    assert url in INDEX, f"schema {url} is not vendored"
    schema = REGISTRY[url].contents
    cls = validator_for(schema)
    checker = _format_checker(cls.FORMAT_CHECKER)
    missing = DECLARED_FORMATS - set(checker.checkers)
    assert not missing, f"formats declared but not checked: {sorted(missing)}"
    validator = cls(schema, registry=REGISTRY, format_checker=checker)
    return [
        f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator.iter_errors(item)
    ]


def _validate(item: dict[str, Any]) -> None:
    for url in (ITEM_SCHEMA, *item["stac_extensions"]):
        errors = _errors(item, url)
        assert not errors, (url, errors[:5])
    assert RETRIEVED == [], f"unvendored $ref: {RETRIEVED}"


def _goldens() -> list[Path]:
    return sorted(GOLDEN.glob("stac_*.json"))


def test_every_case_has_a_golden() -> None:
    assert {p.stem for p in _goldens()} == {f"stac_{c}" for c in golden_cases()}


@pytest.mark.parametrize("path", _goldens(), ids=lambda p: p.stem)
def test_golden_items_validate(path: Path) -> None:
    _validate(json.loads(path.read_text("utf-8")))


def _unit_hit(taxonomy: str, services: list[dict[str, str]]) -> dict[str, Any]:
    uuid = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    return {
        "uuid": uuid,
        "name": "unit_layer",
        "description": "Unit Layer July-December 2023",
        "taxonomy": taxonomy,
        "author": "Unit Agency",
        "lastupdate": "20240101",
        "metadata-modified": {"all": "2024-01-02T03:04:05Z"},
        "spatial": {"epsg": 26913, "bbox": [-107.5, 34.25, -106.75, 35.0]},
        "services": services,
        "downloads": [
            {
                "tif": f"https://gstore.unm.edu/apps/rgis/datasets/{uuid}/unit_layer.original.tif",
                "zip": f"https://gstore.unm.edu/apps/rgis/datasets/{uuid}/unit_layer.original.zip",
            }
        ],
        "metadata": [{"ISO-19115:2003": {}}, {"GSTORE": {}}],
        "categories": [{"theme": "Unit", "subtheme": "", "groupname": "Tests"}],
    }


UNIT_ITEMS: dict[str, tuple[dict[str, Any], Enrichment | None]] = {
    "geoimage_all_extensions": (
        _unit_hit("geoimage", []),
        Enrichment(
            abstract="Abstract.",
            start="2023-07",
            end="2023-12",
            temporal_source="iso",
            originators=("Org A", "Org B"),
            citation="Org A, Org B (2023). Unit Layer.",
            wms_layers=("g_unit_layer",),
            metadata_modified="2024-02-03T04:05:06+00:00",
        ),
    ),
    "vector_listed_services": (_unit_hit("vector", [{"wms": "x"}, {"wfs": "y"}]), None),
    "file_single_date": (_unit_hit("file", []), Enrichment(start="2023-08-09")),
}


@pytest.mark.parametrize("case", sorted(UNIT_ITEMS))
def test_unit_items_validate(case: str) -> None:
    hit, enrichment = UNIT_ITEMS[case]
    _validate(to_item(hit, clean=sanitize, enrichment=enrichment))


def test_all_extensions_exercised() -> None:
    hit, enrichment = UNIT_ITEMS["geoimage_all_extensions"]
    item = to_item(hit, clean=sanitize, enrichment=enrichment)
    assert item["stac_extensions"] == sorted([PROJ_EXT, SCI_EXT, WEB_MAP_LINKS_EXT])


def test_validator_is_not_vacuous() -> None:
    """Broken items fail, so a pass above means something."""
    good = json.loads((GOLDEN / "stac_naip_2024_county_mosaic.json").read_text("utf-8"))
    assert not _errors(good, ITEM_SCHEMA)

    no_datetime = copy.deepcopy(good)
    del no_datetime["properties"]["datetime"]
    no_datetime["properties"].pop("start_datetime", None)
    assert _errors(no_datetime, ITEM_SCHEMA)

    bad_time = copy.deepcopy(good)
    bad_time["properties"]["updated"] = "2025-03-31T21:32:02-07:00"
    assert _errors(bad_time, ITEM_SCHEMA)

    bad_provider = copy.deepcopy(good)
    bad_provider["properties"]["providers"][0]["roles"] = ["owner"]
    assert _errors(bad_provider, ITEM_SCHEMA)

    undeclared = copy.deepcopy(good)
    undeclared["stac_extensions"] = []
    assert _errors(undeclared, PROJ_EXT)

    # Formats are checked too, not only the STAC "Z" suffix pattern.
    for key, value in (
        ("start_datetime", "2024-13-45T99:99:99Z"),
        ("start_datetime", "2024-02-30T00:00:00Z"),
        ("end_datetime", "2024-12-31T24:00:00Z"),
        ("datetime", "2024-01-01 00:00:00Z"),
        ("updated", "not a date Z"),
    ):
        bad_format = copy.deepcopy(good)
        bad_format["properties"][key] = value
        assert _errors(bad_format, ITEM_SCHEMA), (key, value)

    bad_href = copy.deepcopy(good)
    bad_href["links"][0]["href"] = "not a url with spaces"
    assert _errors(bad_href, ITEM_SCHEMA)

    bad_asset_href = copy.deepcopy(good)
    next(iter(bad_asset_href["assets"].values()))["href"] = "https://x/a b.zip"
    assert _errors(bad_asset_href, ITEM_SCHEMA)

    relative_provider = copy.deepcopy(good)
    relative_provider["properties"]["providers"][0]["url"] = "edac.unm.edu"
    assert _errors(relative_provider, ITEM_SCHEMA)

    enriched = json.loads((GOLDEN / "stac_nm911_vector_enriched.json").read_text("utf-8"))
    no_layers = copy.deepcopy(enriched)
    del no_layers["links"][0]["wms:layers"]
    assert _errors(no_layers, WEB_MAP_LINKS_EXT)
    assert RETRIEVED == []


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("2024-01-02T03:04:05Z", True),
        ("2024-01-02T03:04:05.123+07:00", True),
        ("2016-12-31T23:59:60Z", True),
        ("2024-01-02T03:04:05", False),
        ("2024-1-02T03:04:05Z", False),
        ("2024-01-02T03:04:05+24:00", False),
        ("2024-01-02T03:04:05Z\n", False),
        (None, True),
    ],
)
def test_date_time_format_checker(value: Any, ok: bool) -> None:
    assert _is_date_time(value) is ok
