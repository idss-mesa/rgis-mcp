"""Unit tests for the pure STAC crosswalk (``rgis_mcp.crosswalk``; DESIGN.md D8, section 6)."""

from __future__ import annotations

import copy
import datetime as dt
import itertools
import json
import random
import re
import time
from collections.abc import Iterator
from typing import Any

import pytest

from rgis_mcp.access.metadata import MetadataSummary
from rgis_mcp.access.services import LoadedRecord, services_of
from rgis_mcp.catalog.records import from_hit
from rgis_mcp.crosswalk import (
    GSTORE_BASE,
    PROJ_EXT,
    SCI_EXT,
    STAC_VERSION,
    WEB_MAP_LINKS_EXT,
    CrosswalkError,
    Enrichment,
    build_citation,
    parse_title_dates,
    profile,
    stac,
    to_item,
)
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize
from rgis_mcp.tools.dataset import _citation
from tests.crosswalk.cases import NM911, services_json

UUID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
OTHER = "ffffffff-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


def _hit(**over: Any) -> dict[str, Any]:
    """A synthetic GSToRE record with the 16 keys (not a recorded response)."""
    base = GSTORE_BASE
    hit: dict[str, Any] = {
        "uuid": UUID,
        "name": "sample_layer_x",
        "description": "Sample Layer",
        "taxonomy": "vector",
        "author": "Sample Agency",
        "lastupdate": "20250102",
        "metadata-modified": {"all": "2025-01-03T04:05:06Z"},
        "dataone_archive": False,
        "spatial": {"epsg": 4326, "bbox": [-107.0, 34.0, -106.0, 35.0]},
        "services": [{"wms": f"{base}datasets/{UUID}/services/ogc/wms?x=1"}],
        "downloads": [
            {
                "zip": f"{base}datasets/{UUID}/sample_layer_x.original.zip",
                "shp": f"{base}datasets/{UUID}/sample_layer_x.derived.shp",
            }
        ],
        "metadata": [{"FGDC-STD-001-1998": {"xml": "ignored", "html": "ignored"}}],
        "categories": [{"theme": "Boundaries", "subtheme": "General", "groupname": "NM"}],
        "type": "dataset",
        "id": 1,
        "preview": f"{base}datasets/{UUID}/mapper",
    }
    hit.update(over)
    return hit


def _item(hit: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    return to_item(_hit() if hit is None else hit, clean=sanitize, **kw)


def _rels(item: dict[str, Any]) -> list[str]:
    return [link["rel"] for link in item["links"]]


# ---------------------------------------------------------------------- title dates


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PRISM Maximum Temperature Normals (Annual/1971-2000)", ("1971-01-01", "2000-12-31")),
        ("PRISM Precipitation Normals 1981-2010", ("1981-01-01", "2010-12-31")),
        ("us_tmax_1971_2000_annual", ("1971-01-01", "2000-12-31")),
        ("Water use 2000 to 2005", ("2000-01-01", "2005-12-31")),
        ("New Mexico Address Points - November 2026", ("2026-11-01", "2026-11-30")),
        ("Fire perimeters February 2024", ("2024-02-01", "2024-02-29")),
        ("Sept. 2019 flood extent", ("2019-09-01", "2019-09-30")),
        ("Burn scars July-December 2023", ("2023-07-01", "2023-12-31")),
        ("Snow cover July 2022 - June 2023", ("2022-07-01", "2023-06-30")),
        ("New Mexico Plan Inventory December 2021 Version", ("2021-12-01", "2021-12-31")),
        (" Catron County, 2024 NAIP NC Ortho Mosaic", ("2024-01-01", "2024-12-31")),
        ("2024 NAIP", ("2024-01-01", "2024-12-31")),
        ("2020 Census New Mexico County Boundaries", ("2020-01-01", "2020-12-31")),
        ("m_3510659_sw_13_1_20140609", ("2014-06-09", "2014-06-09")),
        (
            "Albuquerque West, SW, NM , 2014 NAIP m_3510659_sw_13_1_20140609",
            ("2014-06-09", "2014-06-09"),
        ),
        ("Flight of June 9, 2014", ("2014-06-09", "2014-06-09")),
        ("Flight of 9 June 2014", ("2014-06-09", "2014-06-09")),
        ("Snapshot 2014-06-09", ("2014-06-09", "2014-06-09")),
        ("ortho_1-1_hm_s_nm003_2024_1", ("2024-01-01", "2024-12-31")),
        ("NM Albuquerque West, US Topo 2013", ("2013-01-01", "2013-12-31")),
        ("Historic survey 1850", ("1850-01-01", "1850-12-31")),
        ("Leap day 20240229", ("2024-02-29", "2024-02-29")),
        # Month-year ranges written side by side (real GRT fiscal-year record, #0/#3).
        (
            "New Mexico Gross Receipts Tax July 2025 June 2026",
            ("2025-07-01", "2026-06-30"),
        ),
        (
            "New_Mexico_gross_receipts_tax_July_2025_June_2026",
            ("2025-07-01", "2026-06-30"),
        ),
        ("New Mexico Gross Receipts Tax July 2026-June 2027", ("2026-07-01", "2027-06-30")),
        ("Snow cover July, 2022 June, 2023", ("2022-07-01", "2023-06-30")),
        ("roads_July_2025", ("2025-07-01", "2025-07-31")),
        # Lenient pass: a year or day glued to letters, not digits (real records, #4).
        ("New Mexico Property Tax Districts TY2021", ("2021-01-01", "2021-12-31")),
        ("New_Mexico_property_tax_districts_TY2021", ("2021-01-01", "2021-12-31")),
        ("naip_nm_2016qq", ("2016-01-01", "2016-12-31")),
        ("soils1914", ("1914-01-01", "1914-12-31")),
        ("BLM_Farmington2016", ("2016-01-01", "2016-12-31")),
        ("TADDsigns20150723", ("2015-07-23", "2015-07-23")),
        ("RDSGPS2012v1", ("2012-01-01", "2012-12-31")),
        ("NMDOTmpo2011", ("2011-01-01", "2011-12-31")),
        ("CORS_Installation_Procedures_TrimbleDimensions2005", ("2005-01-01", "2005-12-31")),
        ("FY2019", ("2019-01-01", "2019-12-31")),
        ("abc2014def", ("2014-01-01", "2014-12-31")),
        # The strict pass still wins over a glued year.
        ("Roads 2019 v2020x", ("2019-01-01", "2019-12-31")),
        # "current" without a separator is not an open period.
        ("2020 Current Land Use", ("2020-01-01", "2020-12-31")),
        ("Rio Grande Channel, Northern Mesilla Valley, NM, 1844", ("1844-01-01", "1844-12-31")),
    ],
)
def test_parse_title_dates(text: str, expected: tuple[str, str]) -> None:
    assert parse_title_dates(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "35106-A6",
        "3510659",
        "Albuquerque East 35106-A5",
        "1b60d70e-8a68-4186-92ce-9dbb0308d8f0",
        "Layer 2a4b2014-2015-4b0b-ae70-67fa9d2a4b0b",
        "EPSG:2100",
        "Projected EPSG 2020 grid",
        "NAD 1983 datum",
        "1-1",
        "PWT_446_165_geo",
        "Scale 1:2000",
        "Version 2.2020",
        "Values 2000m and 1799",
        "Year 1799",
        "Year 2101",
        "2005 and 2013 comparisons",
        "Bad day 20140231",
        "Reversed 2010-2000",
        "December-July 2023",
        "Snow July 2023 - June 2022",
        "Grid cell 35100101",
        # Two years with only one month-year: ambiguous (was July 2023).
        "Snow July 2023 June 2022",
        "Roads November 2026 (2020 boundaries)",
        # Lenient pass keeps the exactly-one-year rule and never reads measures.
        "TY2021 and TY2022",
        "Elevation 2000ft",
        "Contour 2000m",
        "nm_naip16qq",
        "abc20140231",
        # Open-ended or qualified years name no definite date (#6).
        "Rio Grande Channel, Northern Mesilla Valley, NM, before 1844",
        "Rio Grande Channel, Southern Mesilla Valley, NM, before 1844",
        "Earthquakes 1900-present",
        "NM Roads (2020 - Present)",
        "since 1990",
        "Wells drilled after 1950",
        "pre-1844 channel",
        "Post 1946 aerials",
        "Road map circa 1931",
        "Survey ca. 1880",
        "Gauges prior to 1900",
        "Leases 2010 to current",
        "Monitoring 2015_ongoing",
        "mesilla_before_1844",
        # Unicode look-alikes are not ASCII digits or month names.
        "Roads \u0662\u0660\u0661\u0664",
        # Decades are not years (M5 fix verification).
        "Land use 1970s",
        "roads_1950s",
        "Historic Land Use 1990's",
    ],
)
def test_parse_title_dates_rejects(text: str) -> None:
    assert parse_title_dates(text) is None


def test_parse_title_dates_non_string() -> None:
    assert parse_title_dates(None) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        "Auguſt 2020 roads",  # LONG S folds to 's' under re.I without re.A
        "ſept 2020",
        "Sepſ 2020",
        "Aprİl 2020",
        "K 2020 \u212a",
    ],
)
def test_parse_title_dates_unicode_lookalikes(text: str) -> None:
    """Never raises; a look-alike month name is not a month (only the year is read)."""
    assert parse_title_dates(text) == ("2020-01-01", "2020-12-31")


HOSTILE_TITLES = [
    "July" + " " * 100_000 + "x",
    "July " * 20_000,
    "July," + " " * 50_000 + "x",
    "9" + " " * 50_000 + "July",
    "2000" + " " * 50_000 + "-",
    "EPSG" + " " * 50_000,
    "TY" + "2" * 100_000,
    "before " * 20_000,
    "1999-" * 20_000,
]


def test_parse_title_dates_is_linear_on_hostile_input() -> None:
    """Upstream text is untrusted (D11): parsing a huge title stays fast (#7)."""
    began = time.perf_counter()
    for text in HOSTILE_TITLES:
        parse_title_dates(text)
        _item(_hit(description=text, name=text))
    assert time.perf_counter() - began < 1.0


@pytest.mark.parametrize(
    "pattern",
    [
        stac._MONTH_YEAR_RANGE,
        stac._MONTH_YEAR_PAIR,
        stac._MONTH_RANGE,
        stac._MONTH_DAY_YEAR,
        stac._DAY_MONTH_YEAR,
        stac._MONTH_YEAR,
        stac._YEAR_RANGE,
        stac._OPEN_ENDED,
    ],
)
def test_date_patterns_do_not_backtrack(pattern: re.Pattern[str]) -> None:
    """The patterns themselves are linear, not only protected by the scan cap."""
    began = time.perf_counter()
    for text in ("July" + " " * 20_000 + "x", "9" + " " * 20_000 + "x", "2000" + " " * 20_000):
        pattern.search(text)
    assert time.perf_counter() - began < 0.5


def test_open_ended_title_skips_name_fallback() -> None:
    """'before 1844' names no date, and the name 'mnp1844' is not consulted (#6)."""
    hit = _hit(
        description="Rio Grande Channel, Northern Mesilla Valley, NM, before 1844",
        name="mnp1844",
        lastupdate="20190405",
    )
    props = _item(hit)["properties"]
    assert props["rgis:datetime_source"] == "lastupdate"
    assert props["datetime"] == "2019-04-05T00:00:00Z"
    # A name that is itself open-ended also gives no date.
    props = _item(_hit(description="Channel", name="mesilla_before_1844"))["properties"]
    assert props["rgis:datetime_source"] == "lastupdate"


def test_glued_name_date_used_as_name_source() -> None:
    props = _item(_hit(description="Historic Soil Survey", name="soils1914"))["properties"]
    assert props["rgis:datetime_source"] == "name"
    assert (props["start_datetime"], props["end_datetime"]) == (
        "1914-01-01T00:00:00Z",
        "1914-12-31T23:59:59Z",
    )


# ---------------------------------------------------------------------- shape


def test_item_shape_and_geometry() -> None:
    item = _item()
    assert list(item) == [
        "type",
        "stac_version",
        "stac_extensions",
        "id",
        "bbox",
        "geometry",
        "properties",
        "links",
        "assets",
    ]
    assert item["type"] == "Feature" and item["stac_version"] == STAC_VERSION == "1.1.0"
    assert item["id"] == UUID
    assert item["bbox"] == [-107.0, 34.0, -106.0, 35.0]
    ring = item["geometry"]["coordinates"][0]
    assert item["geometry"]["type"] == "Polygon"
    assert ring[0] == ring[-1] and len(ring) == 5
    # Shoelace: positive area means counter-clockwise (RFC 7946 exterior ring).
    area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in itertools.pairwise(ring))
    assert area > 0
    props = item["properties"]
    assert props["license"] == "other" and props["rgis:license_status"] == "unverified"
    assert props["rgis:added"] == "2025-01-02"
    assert props["updated"] == "2025-01-03T04:05:06Z"
    assert props["rgis:taxonomy"] == "vector"
    assert props["providers"][0]["roles"] == ["host", "processor"]
    assert props["providers"][0]["url"] == "https://edac.unm.edu"
    assert props["providers"][1] == {"name": "Sample Agency", "roles": ["producer"]}
    assert "self" not in _rels(item)
    assert item["stac_extensions"] == []


def test_title_cut_and_name_fallback() -> None:
    long = "A" * 400
    assert len(_item(_hit(description=long))["properties"]["title"]) == 300
    props = _item(_hit(description="  "))["properties"]
    assert props["title"] == "sample_layer_x"
    props = _item(_hit(description=None, name=None))["properties"]
    assert "title" not in props and "rgis:name" not in props


def test_categories_joined_deduplicated() -> None:
    cats = [
        {"theme": "Climate", "subtheme": "", "groupname": "PRISM"},
        {"theme": "Climate", "subtheme": None, "groupname": "PRISM"},
        {"theme": "", "subtheme": "", "groupname": ""},
        "junk",
        {"theme": "Water", "subtheme": "Wells", "groupname": "NM"},
    ]
    props = _item(_hit(categories=cats))["properties"]
    assert props["rgis:categories"] == ["Climate > PRISM", "Water > Wells > NM"]


# ---------------------------------------------------------------------- bad input


@pytest.mark.parametrize(
    "over",
    [
        {"uuid": None},
        {"uuid": "not-a-uuid"},
        {"uuid": UUID.upper()},
        {"uuid": UUID + " "},
        {"uuid": UUID + "\n"},
        {"uuid": "\n" + UUID},
        {"spatial": {"bbox": [10**400, 34, -106, 35]}},
        {"spatial": {"bbox": [-107, 34, -106, -(10**400)]}},
        {"taxonomy": "raster"},
        {"taxonomy": None},
        {"spatial": None},
        {"spatial": {"epsg": 4326}},
        {"spatial": {"bbox": [1, 2, 3]}},
        {"spatial": {"bbox": "-107,34,-106,35"}},
        {"spatial": {"bbox": [-107, 34, -106, "35"]}},
        {"spatial": {"bbox": [-107, 34, -106, True]}},
        {"spatial": {"bbox": [-107, 34, float("nan"), 35]}},
        {"spatial": {"bbox": [-107, 34, float("inf"), 35]}},
        {"spatial": {"bbox": [-106, 34, -107, 35]}},
        {"spatial": {"bbox": [-107, 35, -106, 34]}},
        {"spatial": {"bbox": [-107, 34, -107, 35]}},
        {"spatial": {"bbox": [-181, 34, -106, 35]}},
        {"spatial": {"bbox": [-107, -91, -106, 35]}},
        {"spatial": {"bbox": [300000, 3700000, 400000, 3800000]}},
    ],
)
def test_bad_records_raise(over: dict[str, Any]) -> None:
    with pytest.raises(CrosswalkError):
        _item(_hit(**over))


def test_no_date_raises_and_bad_base() -> None:
    with pytest.raises(CrosswalkError):
        _item(_hit(description="Layer", name="layer", lastupdate="2025"))
    with pytest.raises(CrosswalkError):
        to_item([], clean=sanitize)  # type: ignore[arg-type]
    for base in ("http://gstore.unm.edu/apps/rgis/", "https://gstore.unm.edu/apps/rgis"):
        with pytest.raises(CrosswalkError):
            _item(base=base)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026-13-01", None),
        ("2026-02-30", None),
        ("yesterday", None),
        ("26-01-01", None),
        ("1700", None),
        ("2026-05-01", "2026-04-30"),
        ("2026", "2025"),
    ],
)
def test_bad_enrichment_dates_raise(start: str, end: str | None) -> None:
    with pytest.raises(CrosswalkError):
        _item(enrichment=Enrichment(start=start, end=end))


def test_crosswalk_error_is_value_error() -> None:
    assert issubclass(CrosswalkError, ValueError)


def test_hostile_values_never_escape_as_other_errors() -> None:
    """Bad values are dropped or raise CrosswalkError; never KeyError/ValueError/... (#8)."""
    props = _item(_hit(description="Auguſt 2020 roads"))["properties"]
    assert props["rgis:datetime_source"] == "title"
    assert props["start_datetime"] == "2020-01-01T00:00:00Z"
    for epsg in ("²", "٤٣٢٦", "9" * 5000, " 26913\n2"):
        image = _item(
            _hit(taxonomy="geoimage", spatial={"epsg": epsg, "bbox": [-107, 34, -106, 35]})
        )
        assert "proj:code" not in image["properties"]
    for stamp in ("0001-01-01T00:00:00+01:00", "9999-12-31T23:00:00-05:00"):
        hit = _hit(**{"metadata-modified": {"all": stamp}})
        assert "updated" not in _item(hit)["properties"]
        enriched = _item(
            _hit(**{"metadata-modified": None}), enrichment=Enrichment(metadata_modified=stamp)
        )
        assert "updated" not in enriched["properties"]
    assert (
        "rgis:added"
        not in _item(_hit(lastupdate="20250102\n", description="Roads 2019"))["properties"]
    )


def test_unexpected_helper_errors_become_crosswalk_errors() -> None:
    """Defence in depth: whatever a helper raises for bad input surfaces as CrosswalkError."""

    def boom(text: str) -> str:
        raise TypeError("bad text")

    with pytest.raises(CrosswalkError) as info:
        to_item(_hit(), clean=boom)
    assert isinstance(info.value.__cause__, TypeError)
    with pytest.raises(CrosswalkError):
        _item(enrichment=Enrichment(wms_layers=5))  # type: ignore[arg-type]


# ---------------------------------------------------------------------- datetime rules


def test_datetime_from_metadata() -> None:
    one = _item(enrichment=Enrichment(start="2026-11-30", end="2026-11-30"))["properties"]
    assert one["datetime"] == "2026-11-30T00:00:00Z"
    assert "start_datetime" not in one and one["rgis:datetime_source"] == "metadata"
    assert "rgis:temporal_metadata" not in one

    span = _item(enrichment=Enrichment(start="2001-03-04", end="2002-05-06", temporal_source="iso"))
    props = span["properties"]
    assert props["datetime"] is None
    assert props["start_datetime"] == "2001-03-04T00:00:00Z"
    assert props["end_datetime"] == "2002-05-06T23:59:59Z"
    assert props["rgis:temporal_metadata"] == "iso"

    year = _item(enrichment=Enrichment(start="2020"))["properties"]
    assert (year["start_datetime"], year["end_datetime"]) == (
        "2020-01-01T00:00:00Z",
        "2020-12-31T23:59:59Z",
    )
    month = _item(enrichment=Enrichment(start="2019-02", end="2019-02"))["properties"]
    assert month["end_datetime"] == "2019-02-28T23:59:59Z"
    lone_end = _item(enrichment=Enrichment(end="2018-07-01"))["properties"]
    assert lone_end["datetime"] == "2018-07-01T00:00:00Z"


@pytest.mark.parametrize(
    "reference",
    ["publication date", "Publication Date", "  publication   date ", "PUBLICATIONDATE"],
)
def test_publication_date_period_is_not_content_time(reference: str) -> None:
    """FGDC current = publication date: title, name, then that period, then lastupdate (#5)."""
    pub = Enrichment(
        start="2026-11-30", end="2026-11-30", temporal_source="fgdc", temporal_reference=reference
    )
    titled = _item(_hit(description="Address Points - November 2026"), enrichment=pub)
    props = titled["properties"]
    assert props["rgis:datetime_source"] == "title"
    assert (props["start_datetime"], props["end_datetime"]) == (
        "2026-11-01T00:00:00Z",
        "2026-11-30T23:59:59Z",
    )
    assert "rgis:temporal_metadata" not in props and "rgis:temporal_reference" not in props
    named = _item(_hit(description="Roads", name="roads_20180305"), enrichment=pub)["properties"]
    assert named["rgis:datetime_source"] == "name"
    undated = _item(_hit(description="Roads", name="roads"), enrichment=pub)["properties"]
    assert undated["datetime"] == "2026-11-30T00:00:00Z"
    assert undated["rgis:datetime_source"] == "metadata"
    assert undated["rgis:temporal_metadata"] == "fgdc"
    assert undated["rgis:temporal_reference"] == "publication date"


def test_other_temporal_references_keep_metadata_first() -> None:
    for reference in (None, "ground condition", "publication date of source", ""):
        enrichment = Enrichment(start="2001", temporal_source="iso", temporal_reference=reference)
        props = _item(_hit(description="Roads 2019"), enrichment=enrichment)["properties"]
        assert props["rgis:datetime_source"] == "metadata"
        assert props["start_datetime"] == "2001-01-01T00:00:00Z"
        assert "rgis:temporal_reference" not in props


def test_publication_date_period_still_validated() -> None:
    bad = Enrichment(start="2026-13-01", temporal_reference="publication date")
    with pytest.raises(CrosswalkError):
        _item(_hit(description="Roads 2019"), enrichment=bad)


def test_datetime_title_name_lastupdate_order() -> None:
    props = _item(_hit(description="Roads 2019", name="roads_2018"))["properties"]
    assert props["rgis:datetime_source"] == "title"
    assert props["start_datetime"] == "2019-01-01T00:00:00Z"
    props = _item(_hit(description="Roads", name="roads_20180305"))["properties"]
    assert props["rgis:datetime_source"] == "name"
    assert props["datetime"] == "2018-03-05T00:00:00Z"
    props = _item(_hit(description="Roads", name="roads"))["properties"]
    assert props["rgis:datetime_source"] == "lastupdate"
    assert props["datetime"] == "2025-01-02T00:00:00Z"
    # Enrichment without dates does not count as metadata dates.
    props = _item(_hit(description="Roads"), enrichment=Enrichment(abstract="x"))["properties"]
    assert props["rgis:datetime_source"] == "lastupdate"


def test_invalid_lastupdate_with_title_date() -> None:
    props = _item(_hit(description="Roads 2019", lastupdate="2019-01-01"))["properties"]
    assert props["rgis:datetime_source"] == "title" and "rgis:added" not in props
    with pytest.raises(CrosswalkError):
        _item(_hit(lastupdate="20190231"))  # no title or name date either


def test_updated_rules() -> None:
    props = _item(enrichment=Enrichment(metadata_modified="2026-01-02T03:04:05+02:00"))
    assert props["properties"]["updated"] == "2026-01-02T01:04:05Z"
    props = _item(enrichment=Enrichment(metadata_modified="garbage"))
    assert props["properties"]["updated"] == "2025-01-03T04:05:06Z"
    assert _item(_hit(**{"metadata-modified": {"all": "2024-05-06"}}))["properties"]["updated"] == (
        "2024-05-06T00:00:00Z"
    )
    assert "updated" not in _item(_hit(**{"metadata-modified": None}))["properties"]
    ancient = _item(_hit(**{"metadata-modified": {"all": "1700-01-01T00:00:00Z"}}))
    assert "updated" not in ancient["properties"]
    naive = _item(_hit(**{"metadata-modified": {"all": "2024-05-06T07:08:09"}}))
    assert naive["properties"]["updated"] == "2024-05-06T07:08:09Z"


# ---------------------------------------------------------------------- CRS (E24)


def test_proj_code_only_for_geoimage() -> None:
    vector = _item()["properties"]
    assert "proj:code" not in vector and vector["rgis:serving_epsg"] == 4326
    image = _item(
        _hit(taxonomy="geoimage", spatial={"epsg": "26913", "bbox": [-107, 34, -106, 35]})
    )
    assert image["properties"]["proj:code"] == "EPSG:26913"
    assert "rgis:serving_epsg" not in image["properties"]
    assert image["stac_extensions"] == [PROJ_EXT]
    file_item = _item(_hit(taxonomy="file"))["properties"]
    assert "proj:code" not in file_item and "rgis:serving_epsg" not in file_item
    for epsg in (0, -1, True, 99999999, "EPSG:4326", 4.5, None):
        odd = _item(_hit(taxonomy="geoimage", spatial={"epsg": epsg, "bbox": [-107, 34, -106, 35]}))
        assert "proj:code" not in odd["properties"] and odd["stac_extensions"] == []


# ---------------------------------------------------------------------- providers


def test_providers() -> None:
    assert len(_item(_hit(author="Unknown"))["properties"]["providers"]) == 1
    assert len(_item(_hit(author=""))["properties"]["providers"]) == 1
    assert len(_item(_hit(author=None))["properties"]["providers"]) == 1
    enriched = _item(enrichment=Enrichment(originators=("A", "B", "A", " ")))
    names = [p["name"] for p in enriched["properties"]["providers"][1:]]
    assert names == ["A", "B"]
    # The EDAC provider dict is copied, not shared between items.
    first = _item()
    first["properties"]["providers"][0]["roles"].append("licensor")
    assert _item()["properties"]["providers"][0]["roles"] == ["host", "processor"]


# ---------------------------------------------------------------------- assets


def test_download_assets_rebuilt() -> None:
    item = _item()
    original = item["assets"]["original"]
    assert original == {
        "href": f"{GSTORE_BASE}datasets/{UUID}/sample_layer_x.original.zip",
        "type": "application/zip",
        "title": "Original data (zip archive)",
        "roles": ["data"],
        "rgis:inner_format": "zip",
    }
    shp = item["assets"]["derived-shp"]
    assert shp["type"] == "application/zip" and shp["rgis:inner_format"] == "shp"
    assert list(item["assets"]) == ["original", "derived-shp", "metadata-fgdc", "attributes"]


def test_hostile_download_urls_dropped() -> None:
    good = f"{GSTORE_BASE}datasets/{UUID}/layer.original.zip"
    hostile = [
        {"zip": f"https://evil.example/apps/rgis/datasets/{UUID}/layer.original.zip"},
        {"zip": f"http://gstore.unm.edu/apps/rgis/datasets/{UUID}/layer.original.zip"},
        {"zip": f"https://gstore.unm.edu.evil.example/apps/rgis/datasets/{UUID}/a.original.zip"},
        {"tif": f"{GSTORE_BASE}datasets/{OTHER}/layer.original.tif"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/layer.original.zip?redirect=https://evil"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/../{OTHER}/layer.original.zip"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/sub/layer.original.zip"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/layer.original.zip#frag"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/layer.copy.zip"},
        {"kml": f"{GSTORE_BASE}datasets/{UUID}/layer.derived.shp"},
        {"ZIP": f"{GSTORE_BASE}datasets/{UUID}/layer.original.ZIP"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/.original.zip"},
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/la yer.original.zip"},
        {"zip": None},
        {"zip": ["list"]},
        "not-a-dict",
        {"pdf": "javascript:alert(1)"},
    ]
    item = _item(_hit(downloads=[*hostile, {"tif": good.replace(".zip", ".tif")}]))
    data = {k: v for k, v in item["assets"].items() if "data" in v["roles"]}
    assert list(data) == ["original"]
    assert data["original"]["href"] == f"{GSTORE_BASE}datasets/{UUID}/layer.original.tif"
    text = json.dumps(item)
    assert "evil" not in text and OTHER not in text and "http://" not in text


def test_proxy_host_and_custom_base() -> None:
    proxied = f"https://rgis.unm.edu/gstore/datasets/{UUID}/layer.original.zip"
    item = _item(_hit(downloads=[{"zip": proxied}]))
    assert item["assets"]["original"]["href"] == f"{GSTORE_BASE}datasets/{UUID}/layer.original.zip"
    other_base = "https://rgis.unm.edu/gstore/"
    item = _item(_hit(), base=other_base)
    hrefs = [a["href"] for a in item["assets"].values()] + [x["href"] for x in item["links"]]
    assert all(h.startswith(other_base) for h in hrefs)


@pytest.mark.parametrize("found_on", stac.KNOWN_BASES)
@pytest.mark.parametrize("base", stac.KNOWN_BASES)
def test_a_download_on_any_known_base_is_rebuilt_from_base(found_on: str, base: str) -> None:
    """Records name the host they were served from (old or new); hrefs follow ``base``."""
    item = _item(
        _hit(downloads=[{"zip": f"{found_on}datasets/{UUID}/layer.original.zip"}]), base=base
    )
    assert item["assets"]["original"]["href"] == f"{base}datasets/{UUID}/layer.original.zip"
    hrefs = [a["href"] for a in item["assets"].values()] + [x["href"] for x in item["links"]]
    assert all(h.startswith(base) for h in hrefs)


def test_default_base_is_the_new_host() -> None:
    assert GSTORE_BASE == "https://gstore.edacnm.org/apps/rgis/" == stac.KNOWN_BASES[0]
    old = f"https://gstore.unm.edu/apps/rgis/datasets/{UUID}/layer.original.zip"
    item = _item(_hit(downloads=[{"zip": old}]))
    assert item["assets"]["original"]["href"] == f"{GSTORE_BASE}datasets/{UUID}/layer.original.zip"
    assert "gstore.unm.edu" not in json.dumps(item)


def test_several_originals_get_format_keys() -> None:
    downloads = [
        {
            "tif": f"{GSTORE_BASE}datasets/{UUID}/a.original.tif",
            "zip": f"{GSTORE_BASE}datasets/{UUID}/a.original.zip",
        },
        {"zip": f"{GSTORE_BASE}datasets/{UUID}/b.original.zip"},  # duplicate kind+ext
    ]
    item = _item(_hit(taxonomy="file", downloads=downloads, metadata=[]))
    assert list(item["assets"]) == ["original-tif", "original-zip"]
    assert item["assets"]["original-zip"]["href"].endswith("/a.original.zip")


def test_metadata_assets_and_describedby() -> None:
    meta = [{"GSTORE": {}}, {"ISO-19115:2003": {}}, {"FGDC-STD-001-1998": {}}, {"FGDC-012": {}}]
    item = _item(_hit(metadata=meta))
    keys = [k for k in item["assets"] if k.startswith("metadata-")]
    assert keys == ["metadata-fgdc", "metadata-iso", "metadata-gstore"]
    assert item["assets"]["metadata-iso"]["href"] == (
        f"{GSTORE_BASE}datasets/{UUID}/metadata/ISO-19115:2003.xml"
    )
    assert all(item["assets"][k]["type"] == "application/xml" for k in keys)
    described = [x for x in item["links"] if x["rel"] == "describedby"]
    assert described[0]["href"].endswith("/metadata/FGDC-STD-001-1998.html")
    iso_only = _item(_hit(metadata=[{"ISO-19115:2003": {}}]))
    described = [x for x in iso_only["links"] if x["rel"] == "describedby"]
    assert described[0]["href"].endswith("/metadata/ISO-19115:2003.html")
    assert described[0]["type"] == "text/html"
    gstore_only = _item(_hit(metadata=[{"GSTORE": {}}]))
    assert "describedby" not in _rels(gstore_only)
    assert "metadata-gstore" in gstore_only["assets"]
    none = _item(_hit(metadata=None))
    assert not any(k.startswith("metadata-") for k in none["assets"])


def test_attributes_vector_only() -> None:
    assert _item()["assets"]["attributes"]["href"] == (
        f"{GSTORE_BASE}datasets/{UUID}/attributes.json"
    )
    for taxonomy in ("geoimage", "file"):
        assert "attributes" not in _item(_hit(taxonomy=taxonomy))["assets"]


# ---------------------------------------------------------------------- links


def test_services_listed_vs_derived() -> None:
    listed = _item(_hit(services=[{"wfs": "x"}, {"WMS": "y"}, {"kml": "z"}]))
    assert _rels(listed) == ["rgis:wms", "rgis:wfs", "describedby", "via"]
    assert not any("rgis:derived" in x for x in listed["links"])
    wfs = listed["links"][1]
    assert wfs["href"] == (
        f"{GSTORE_BASE}datasets/{UUID}/services/ogc/wfs"
        "?SERVICE=WFS&REQUEST=GetCapabilities&VERSION=1.0.0"
    )
    expected = {
        "vector": ["rgis:wms", "rgis:wfs"],
        "geoimage": ["rgis:wms", "rgis:wcs"],
        "file": [],
    }
    for taxonomy, rels in expected.items():
        for services in ([], None, "junk"):
            item = _item(_hit(taxonomy=taxonomy, services=services))
            ogc = [x for x in item["links"] if x["rel"].startswith("rgis:")]
            assert [x["rel"] for x in ogc] == rels
            assert all(x["rgis:derived"] is True for x in ogc)
    wcs = _item(_hit(taxonomy="geoimage", services=[]))["links"][1]
    assert wcs["href"].endswith(
        "/services/ogc/wcs?SERVICE=WCS&REQUEST=GetCapabilities&VERSION=1.0.0"
    )
    wms = _item(_hit(services=[]))["links"][0]
    assert wms["href"].endswith("?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.1.1")
    via = _item()["links"][-1]
    assert via == {
        "rel": "via",
        "href": f"{GSTORE_BASE}datasets/{UUID}/services.json",
        "type": "application/json",
        "title": "GSToRE record",
    }


@pytest.mark.parametrize("taxonomy", ["vector", "geoimage", "file"])
@pytest.mark.parametrize(
    "services",
    [
        [],
        None,
        "junk",
        {"wms": "x"},
        [{}],
        [{"kml": "x"}],
        [{"esri": "x"}, {"kml": "y"}],
        ["wms"],
        [{"WMS": "x"}],
        [{"wfs": "x"}, {"kml": "y"}],
        [{"wcs": "x"}, {"wms": "y"}],
    ],
)
def test_services_agree_with_get_dataset(taxonomy: str, services: Any) -> None:
    """The Item's OGC links are exactly rgis_get_dataset's services (#1/#10, DESIGN 6)."""
    hit = _hit(taxonomy=taxonomy, services=services)
    want, derived = services_of(hit, taxonomy)
    item = _item(hit, enrichment=Enrichment(wms_layers=("layer",)))
    ogc = [x for x in item["links"] if x["rel"] in ("wms", "rgis:wms", "rgis:wfs", "rgis:wcs")]
    assert sorted(x["rel"].removeprefix("rgis:") for x in ogc) == sorted(want)
    assert all(x.get("rgis:derived", False) is derived for x in ogc)
    # WMS layers fetched for a derived WMS are used, not thrown away.
    assert ("wms" in _rels(item)) == ("wms" in want)


def test_non_ogc_services_are_derived() -> None:
    item = _item(_hit(services=[{"kml": f"{GSTORE_BASE}x"}]))
    assert _rels(item) == ["rgis:wms", "rgis:wfs", "describedby", "via"]
    assert all(x["rgis:derived"] is True for x in item["links"][:2])


def test_service_urls_never_copied() -> None:
    hit = _hit(services=[{"wms": "https://evil.example/wms"}, {"wfs": "javascript:x"}])
    text = json.dumps(_item(hit))
    assert "evil" not in text and "javascript" not in text


def test_wms_layers_vs_none() -> None:
    plain = _item()
    assert plain["links"][0]["rel"] == "rgis:wms"
    assert WEB_MAP_LINKS_EXT not in plain["stac_extensions"]

    layered = _item(enrichment=Enrichment(wms_layers=("layer_a", "layer_a", "g_2003x")))
    link = layered["links"][0]
    assert link == {
        "rel": "wms",
        "href": f"{GSTORE_BASE}datasets/{UUID}/services/ogc/wms",
        "type": "image/png",
        "title": "WMS 1.1.1 (EPSG:4326)",
        "wms:layers": ["layer_a", "g_2003x"],
    }
    assert layered["stac_extensions"] == [WEB_MAP_LINKS_EXT]

    derived = _item(_hit(services=[]), enrichment=Enrichment(wms_layers=("x",)))
    assert derived["links"][0]["rel"] == "wms" and derived["links"][0]["rgis:derived"] is True

    no_wms = _item(_hit(taxonomy="file", services=[]), enrichment=Enrichment(wms_layers=("x",)))
    assert "wms" not in _rels(no_wms) and no_wms["stac_extensions"] == []
    empty = _item(enrichment=Enrichment(wms_layers=("", "  ")))
    assert empty["links"][0]["rel"] == "rgis:wms"


def test_citation_declares_sci() -> None:
    item = _item(enrichment=Enrichment(citation="Someone (2020). Data."))
    assert item["properties"]["sci:citation"] == "Someone (2020). Data."
    assert item["stac_extensions"] == [SCI_EXT]
    assert "sci:citation" not in _item(enrichment=Enrichment(citation=" "))["properties"]


def test_extensions_sorted_and_unique() -> None:
    item = _item(
        _hit(taxonomy="geoimage", services=[]),
        enrichment=Enrichment(citation="c", wms_layers=("l",)),
    )
    assert item["stac_extensions"] == sorted([PROJ_EXT, SCI_EXT, WEB_MAP_LINKS_EXT])


# ---------------------------------------------------------------------- clean() (D11)


def _strings(node: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, str):
        yield key, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, k)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v, key)


def test_clean_applied_to_every_copied_string() -> None:
    calls: list[str] = []

    def mark(text: str) -> str:
        calls.append(text)
        return f"«{text}»"

    hit = _hit(
        description="Roads of Somewhere",
        name="roads_layer",
        author="County Roads Dept",
        categories=[{"theme": "Transportation", "subtheme": "Roads", "groupname": "Local"}],
    )
    enrichment = Enrichment(
        abstract="An abstract text",
        originators=("Originator One",),
        citation="Citation text",
        wms_layers=("roads_wms_layer",),
    )
    item = to_item(hit, clean=mark, enrichment=enrichment)
    raw = [
        "Roads of Somewhere",
        "roads_layer",
        "Transportation",
        "Roads",
        "Local",
        "An abstract text",
        "Originator One",
        "Citation text",
        "roads_wms_layer",
    ]
    assert set(raw) <= set(calls)
    props = item["properties"]
    assert props["title"] == "«Roads of Somewhere»"
    assert props["rgis:name"] == "«roads_layer»"
    assert props["description"] == "«An abstract text»"
    assert props["sci:citation"] == "«Citation text»"
    assert props["rgis:categories"] == ["«Transportation» > «Roads» > «Local»"]
    assert props["providers"][1]["name"] == "«Originator One»"
    assert item["links"][0]["wms:layers"] == ["«roads_wms_layer»"]
    # No raw upstream text appears unmarked anywhere outside URLs this module builds.
    for key, text in _strings(item):
        if key == "href":
            continue
        for value in raw:
            if value in text:
                assert f"«{value}" in text or text.startswith("«"), (key, text)
    # Author is cleaned too when it is the producer.
    no_orig = to_item(hit, clean=mark)
    assert no_orig["properties"]["providers"][1]["name"] == "«County Roads Dept»"


def test_sanitize_strips_leaks() -> None:
    leak = (
        "Layer at /geodata/secret/dir/file.tif from 10.1.2.3:9300 "
        "SearchPhaseExecutionException shardFailures"
    )
    hit = _hit(description=leak, author=leak, categories=[{"theme": leak}])
    item = to_item(hit, clean=sanitize, enrichment=Enrichment(abstract=leak, citation=leak))
    text = json.dumps(item)
    for marker in LEAK_MARKERS:
        assert marker not in text
    assert "10.1.2.3" not in text


# ---------------------------------------------------------------------- determinism


def test_deterministic_and_json_serialisable() -> None:
    hit = services_json(NM911)
    first = to_item(hit, clean=sanitize)
    text = json.dumps(first, allow_nan=False)
    shuffled = copy.deepcopy(hit)
    entries = list(shuffled["downloads"][0].items())
    random.Random(7).shuffle(entries)
    shuffled["downloads"] = [dict(entries[:3]), dict(entries[3:])]
    shuffled["services"] = list(reversed(shuffled["services"]))
    shuffled["metadata"] = list(reversed(shuffled["metadata"]))
    shuffled = dict(reversed(list(shuffled.items())))
    second = to_item(shuffled, clean=sanitize)
    assert json.dumps(second, allow_nan=False) == text
    assert to_item(hit, clean=sanitize) == first
    # The input is not mutated.
    assert hit == services_json(NM911)


def test_output_not_aliased_to_input() -> None:
    hit = _hit()
    item = to_item(hit, clean=sanitize)
    item["bbox"][0] = 0.0
    assert hit["spatial"]["bbox"][0] == -107.0


# ---------------------------------------------------------------------- profile


def test_profile() -> None:
    prof = profile()
    json.dumps(prof, allow_nan=False)
    assert prof["stacVersion"] == STAC_VERSION
    assert {e["url"] for k, e in prof["extensions"].items() if isinstance(e, dict)} == {
        PROJ_EXT,
        WEB_MAP_LINKS_EXT,
        SCI_EXT,
    }
    props = prof["properties"]
    item_props = set(
        _item(_hit(taxonomy="vector"), enrichment=Enrichment(citation="c"))["properties"]
    )
    pub = Enrichment(start="2020", temporal_source="fgdc", temporal_reference="publication date")
    item_props |= set(_item(_hit(description="Roads", name="roads"), enrichment=pub)["properties"])
    assert "rgis:temporal_reference" in item_props
    assert item_props <= set(props) | {"start_datetime", "end_datetime"}
    assert {"original", "derived-<ext>", "attributes", "metadata-fgdc"} <= set(prof["assets"])
    assert {"wms", "rgis:wms", "rgis:wfs", "rgis:wcs", "describedby", "via"} <= set(prof["links"])
    assert profile() == prof
    assert prof["base"] == GSTORE_BASE and prof["acceptedBases"] == list(stac.KNOWN_BASES)
    assert profile(base="https://gstore.unm.edu/apps/rgis/")["base"] == (
        "https://gstore.unm.edu/apps/rgis/"
    )


# ---------------------------------------------------------------------- citation


def test_build_citation_variants() -> None:
    day = dt.date(2026, 12, 3)
    tail = (
        "Distributed by the New Mexico Resource Geographic Information System (RGIS), "
        "Earth Data Analysis Center, University of New Mexico. https://x (accessed 2026-12-03)."
    )
    assert build_citation(
        originators=["A"], year="2020", title="T", url="https://x", accessed=day
    ) == (f"A (2020). T. {tail}")
    four = build_citation(
        originators=["A", "B", "C", "D"], year=None, title="T", url="https://x", accessed=day
    )
    assert four == f"A, B, C, et al. T. {tail}"
    assert "et al.." not in four
    four_dated = build_citation(
        originators=["A", "B", "C", "D"], year="2001", title="T", url="https://x", accessed=day
    )
    assert four_dated == f"A, B, C, et al. (2001). T. {tail}"
    assert build_citation(
        originators=["Agency Inc."], year=None, title="T", url="https://x", accessed=day
    ) == (f"Agency Inc. T. {tail}")
    assert build_citation(
        originators=[], year="1999", title="T", url="https://x", accessed=day
    ) == (f"(1999). T. {tail}")
    assert build_citation(originators=(), year=None, title="T", url="https://x", accessed=day) == (
        f"T. {tail}"
    )


@pytest.mark.parametrize(
    ("originators", "pub_date"),
    [([], None), (["One"], "2021-05-06"), (["A", "B", "C"], None), (["A", "B", "C", "D"], "2001")],
)
def test_build_citation_matches_get_dataset(originators: list[str], pub_date: str | None) -> None:
    """Same text as ``tools/dataset._citation`` today (it moves here in M5)."""
    hit = services_json(NM911)
    record = from_hit(hit)
    assert record is not None
    loaded = LoadedRecord(hit=hit, record=record, origin="services")
    day = dt.date(2026, 12, 3)
    url = f"{GSTORE_BASE}datasets/{NM911}/metadata/FGDC-STD-001-1998.html"
    for meta in (
        None,
        MetadataSummary(
            standard="FGDC-STD-001-1998",
            title="Meta Title" if pub_date else None,
            originators=list(originators),
            publication_date=pub_date,
        ),
    ):
        expected = _citation(loaded, meta, url, day)
        who = list(meta.originators) if meta and meta.originators else [record.author or ""]
        year = (
            meta.publication_date[:4]
            if meta and meta.publication_date
            else (record.added[:4] if record.added else None)
        )
        title = (meta.title if meta and meta.title else None) or record.title or record.name
        assert build_citation(originators=who, year=year, title=title, url=url, accessed=day) == (
            expected
        )
