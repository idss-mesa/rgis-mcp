"""Tests for rgis_mcp.access.metadata (FGDC and ISO 19139 summaries; pure, offline)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rgis_mcp.access.metadata import (
    MetadataError,
    MetadataSummary,
    TimePeriod,
    normalize_date,
    summarize,
    summarize_fgdc,
    summarize_iso,
)
from rgis_mcp.sanitize import LEAK_MARKERS

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "metadata"
    / "FGDC_STD_001_1998_xml_200_e7bb52a4.xml"
)


@pytest.fixture(scope="module")
def nm911() -> MetadataSummary:
    return summarize("FGDC-STD-001-1998", FIXTURE.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- recorded FGDC


def test_fgdc_fixture_citation(nm911: MetadataSummary) -> None:
    assert nm911.standard == "FGDC-STD-001-1998"
    assert nm911.title == "New Mexico Address Points - November 2026"
    assert nm911.originators == ["New Mexico 911 (NM911) Program"]
    assert nm911.publication_date == "2026-12-01"
    assert nm911.abstract is not None and nm911.abstract.startswith("New Mexico Address Point")
    assert nm911.purpose is not None and "E-911 telecommunicators" in nm911.purpose
    assert nm911.progress == "In work"
    assert nm911.update_frequency == "Monthly"
    assert nm911.contact_organization == "New Mexico Department of Finance and Administration"


def test_fgdc_fixture_licence_block(nm911: MetadataSummary) -> None:
    assert nm911.use_constraints == "None"
    assert nm911.access_constraints == "None"
    assert nm911.credit is None
    assert nm911.disclaimer is not None
    assert "reference purposes only" in nm911.disclaimer
    assert len(nm911.disclaimer) <= 800


def test_fgdc_fixture_extent_time_keywords(nm911: MetadataSummary) -> None:
    assert nm911.bbox == (-109.030163, 31.320259, -102.916262, 37.04553)
    west, south, east, north = nm911.bbox
    assert -110 < west < east < -102 and 31 < south < north < 38
    assert nm911.time_period == TimePeriod(
        start="2026-11-30", end="2026-11-30", ongoing=False, reference="publication date"
    )
    assert nm911.theme_keywords == [
        "structure",
        "E911",
        "structures",
        "buildings",
        "Address Points",
    ]
    # EPSG codes listed as place keywords are dropped.
    assert nm911.place_keywords == ["New Mexico", "United States"]


def test_fgdc_fixture_links_and_privacy(nm911: MetadataSummary) -> None:
    assert len(nm911.online_links) == 5
    assert all(link.startswith("https://gstore.unm.edu/apps/rgis/") for link in nm911.online_links)
    flat = repr(nm911.to_dict())
    assert "@" not in flat  # no contact emails
    assert "505-" not in flat  # no phone numbers
    assert "Galisteo" not in flat  # no addresses
    assert nm911.warnings == []


def test_fgdc_fixture_to_dict(nm911: MetadataSummary) -> None:
    out = nm911.to_dict()
    assert out["publicationDate"] == "2026-12-01"
    assert out["useConstraints"] == "None"
    assert out["timePeriod"] == {
        "start": "2026-11-30",
        "end": "2026-11-30",
        "reference": "publication date",
    }
    assert out["bbox"] == [-109.030163, 31.320259, -102.916262, 37.04553]
    assert "credit" not in out and "publisher" not in out and "warnings" not in out
    assert all("_" not in key for key in out)


# --------------------------------------------------------------------------- synthetic ISO

ISO_DOC = """<?xml version="1.0" encoding="UTF-8"?>
<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"
    xmlns:gco="http://www.isotc211.org/2005/gco"
    xmlns:gml="http://www.opengis.net/gml">
  <gmd:contact><gmd:CI_ResponsibleParty>
    <gmd:organisationName><gco:CharacterString>Earth Data Analysis Center</gco:CharacterString></gmd:organisationName>
    <gmd:contactInfo><gmd:CI_Contact><gmd:address><gmd:CI_Address>
      <gmd:electronicMailAddress>
        <gco:CharacterString>someone@example.org</gco:CharacterString>
      </gmd:electronicMailAddress>
    </gmd:CI_Address></gmd:address></gmd:CI_Contact></gmd:contactInfo>
  </gmd:CI_ResponsibleParty></gmd:contact>
  <gmd:identificationInfo><gmd:MD_DataIdentification>
    <gmd:citation><gmd:CI_Citation>
      <gmd:title><gco:CharacterString>Tribal Lands 2026</gco:CharacterString></gmd:title>
      <gmd:date><gmd:CI_Date>
        <gmd:date><gco:Date>2026-03-15</gco:Date></gmd:date>
        <gmd:dateType>
          <gmd:CI_DateTypeCode codeList="x" codeListValue="creation">creation</gmd:CI_DateTypeCode>
        </gmd:dateType>
      </gmd:CI_Date></gmd:date>
      <gmd:date><gmd:CI_Date>
        <gmd:date><gco:DateTime>2026-04-01T12:30:00</gco:DateTime></gmd:date>
        <gmd:dateType>
          <gmd:CI_DateTypeCode codeList="x" codeListValue="publication">publication</gmd:CI_DateTypeCode>
        </gmd:dateType>
      </gmd:CI_Date></gmd:date>
      <gmd:edition><gco:CharacterString>2026</gco:CharacterString></gmd:edition>
      <gmd:citedResponsibleParty><gmd:CI_ResponsibleParty>
        <gmd:organisationName><gco:CharacterString>U.S. Census Bureau</gco:CharacterString></gmd:organisationName>
        <gmd:role><gmd:CI_RoleCode codeList="x" codeListValue="originator">originator</gmd:CI_RoleCode></gmd:role>
      </gmd:CI_ResponsibleParty></gmd:citedResponsibleParty>
      <gmd:citedResponsibleParty><gmd:CI_ResponsibleParty>
        <gmd:individualName><gco:CharacterString>Jane Analyst</gco:CharacterString></gmd:individualName>
        <gmd:role><gmd:CI_RoleCode codeList="x" codeListValue="author">author</gmd:CI_RoleCode></gmd:role>
      </gmd:CI_ResponsibleParty></gmd:citedResponsibleParty>
      <gmd:citedResponsibleParty><gmd:CI_ResponsibleParty>
        <gmd:organisationName><gco:CharacterString>u.s. census bureau</gco:CharacterString></gmd:organisationName>
        <gmd:role><gmd:CI_RoleCode codeList="x" codeListValue="originator">originator</gmd:CI_RoleCode></gmd:role>
      </gmd:CI_ResponsibleParty></gmd:citedResponsibleParty>
      <gmd:citedResponsibleParty><gmd:CI_ResponsibleParty>
        <gmd:organisationName>
          <gco:CharacterString>Earth Data Analysis Center</gco:CharacterString>
        </gmd:organisationName>
        <gmd:role><gmd:CI_RoleCode codeList="x" codeListValue="publisher">publisher</gmd:CI_RoleCode></gmd:role>
      </gmd:CI_ResponsibleParty></gmd:citedResponsibleParty>
    </gmd:CI_Citation></gmd:citation>
    <gmd:abstract><gco:CharacterString>Boundaries of   tribal
      lands in New Mexico.</gco:CharacterString></gmd:abstract>
    <gmd:purpose><gco:CharacterString>Reference mapping.</gco:CharacterString></gmd:purpose>
    <gmd:credit><gco:CharacterString>Please acknowledge the 19 Pueblos District.</gco:CharacterString></gmd:credit>
    <gmd:status><gmd:MD_ProgressCode codeList="x" codeListValue="completed">completed</gmd:MD_ProgressCode></gmd:status>
    <gmd:pointOfContact><gmd:CI_ResponsibleParty>
      <gmd:organisationName>
        <gco:CharacterString>NM Indian Affairs Department</gco:CharacterString>
      </gmd:organisationName>
    </gmd:CI_ResponsibleParty></gmd:pointOfContact>
    <gmd:resourceMaintenance><gmd:MD_MaintenanceInformation>
      <gmd:maintenanceAndUpdateFrequency>
        <gmd:MD_MaintenanceFrequencyCode codeList="x" codeListValue="annually"/>
      </gmd:maintenanceAndUpdateFrequency>
    </gmd:MD_MaintenanceInformation></gmd:resourceMaintenance>
    <gmd:descriptiveKeywords><gmd:MD_Keywords>
      <gmd:keyword><gco:CharacterString>Boundaries</gco:CharacterString></gmd:keyword>
      <gmd:keyword><gco:CharacterString>Tribal</gco:CharacterString></gmd:keyword>
      <gmd:type><gmd:MD_KeywordTypeCode codeList="x" codeListValue="theme">theme</gmd:MD_KeywordTypeCode></gmd:type>
    </gmd:MD_Keywords></gmd:descriptiveKeywords>
    <gmd:descriptiveKeywords><gmd:MD_Keywords>
      <gmd:keyword><gco:CharacterString>New Mexico</gco:CharacterString></gmd:keyword>
      <gmd:keyword><gco:CharacterString>EPSG:4269</gco:CharacterString></gmd:keyword>
      <gmd:type><gmd:MD_KeywordTypeCode codeList="x" codeListValue="place">place</gmd:MD_KeywordTypeCode></gmd:type>
    </gmd:MD_Keywords></gmd:descriptiveKeywords>
    <gmd:descriptiveKeywords><gmd:MD_Keywords>
      <gmd:keyword><gco:CharacterString>boundaries</gco:CharacterString></gmd:keyword>
      <gmd:keyword><gco:CharacterString>Reservations</gco:CharacterString></gmd:keyword>
    </gmd:MD_Keywords></gmd:descriptiveKeywords>
    <gmd:resourceConstraints><gmd:MD_Constraints>
      <gmd:useLimitation><gco:CharacterString>Reference use only.</gco:CharacterString></gmd:useLimitation>
    </gmd:MD_Constraints></gmd:resourceConstraints>
    <gmd:resourceConstraints><gmd:MD_LegalConstraints>
      <gmd:accessConstraints>
        <gmd:MD_RestrictionCode codeList="x" codeListValue="otherRestrictions"/>
      </gmd:accessConstraints>
      <gmd:otherConstraints><gco:CharacterString>No access restrictions.</gco:CharacterString></gmd:otherConstraints>
    </gmd:MD_LegalConstraints></gmd:resourceConstraints>
    <gmd:topicCategory><gmd:MD_TopicCategoryCode>boundaries</gmd:MD_TopicCategoryCode></gmd:topicCategory>
    <gmd:extent><gmd:EX_Extent>
      <gmd:geographicElement><gmd:EX_GeographicBoundingBox>
        <gmd:westBoundLongitude><gco:Decimal>-109.05</gco:Decimal></gmd:westBoundLongitude>
        <gmd:eastBoundLongitude><gco:Decimal>-103.0</gco:Decimal></gmd:eastBoundLongitude>
        <gmd:southBoundLatitude><gco:Decimal>31.33</gco:Decimal></gmd:southBoundLatitude>
        <gmd:northBoundLatitude><gco:Decimal>37.0</gco:Decimal></gmd:northBoundLatitude>
      </gmd:EX_GeographicBoundingBox></gmd:geographicElement>
      <gmd:temporalElement><gmd:EX_TemporalExtent><gmd:extent>
        <gml:TimePeriod gml:id="t1">
          <gml:beginPosition>2020-01-01</gml:beginPosition>
          <gml:endPosition indeterminatePosition="now"/>
        </gml:TimePeriod>
      </gmd:extent></gmd:EX_TemporalExtent></gmd:temporalElement>
    </gmd:EX_Extent></gmd:extent>
  </gmd:MD_DataIdentification></gmd:identificationInfo>
  <gmd:distributionInfo><gmd:MD_Distribution><gmd:transferOptions><gmd:MD_DigitalTransferOptions>
    <gmd:onLine>
      <gmd:CI_OnlineResource><gmd:linkage><gmd:URL>https://gstore.unm.edu/apps/rgis/datasets/x/services/ogc/wms</gmd:URL>
    </gmd:linkage></gmd:CI_OnlineResource></gmd:onLine>
    <gmd:onLine>
      <gmd:CI_OnlineResource><gmd:linkage><gmd:URL>ftp://example.org/file.zip</gmd:URL>
    </gmd:linkage></gmd:CI_OnlineResource></gmd:onLine>
  </gmd:MD_DigitalTransferOptions></gmd:transferOptions></gmd:MD_Distribution></gmd:distributionInfo>
</gmd:MD_Metadata>
"""


def test_iso_summary() -> None:
    out = summarize("ISO-19115:2003", ISO_DOC)
    assert out.standard == "ISO-19115:2003"
    assert out.title == "Tribal Lands 2026"
    assert out.publication_date == "2026-04-01"
    assert out.edition == "2026"
    assert out.originators == ["U.S. Census Bureau", "Jane Analyst"]
    assert out.publisher == "Earth Data Analysis Center"
    assert out.abstract == "Boundaries of tribal lands in New Mexico."
    assert out.purpose == "Reference mapping."
    assert out.credit == "Please acknowledge the 19 Pueblos District."
    assert out.progress == "completed"
    assert out.update_frequency == "annually"
    assert out.contact_organization == "NM Indian Affairs Department"
    assert out.theme_keywords == ["Boundaries", "Tribal", "Reservations"]
    assert out.place_keywords == ["New Mexico"]
    assert out.use_constraints == "Reference use only."
    assert out.access_constraints == "No access restrictions."
    assert out.bbox == (-109.05, 31.33, -103.0, 37.0)
    assert out.time_period == TimePeriod(start="2020-01-01", end=None, ongoing=True)
    assert out.online_links == ["https://gstore.unm.edu/apps/rgis/datasets/x/services/ogc/wms"]
    assert out.warnings == []
    assert "example.org" not in repr(out.to_dict())


def test_iso_time_instant_and_contact_fallback() -> None:
    doc = """<MD_Metadata xmlns="http://www.isotc211.org/2005/gmd"
        xmlns:gco="http://www.isotc211.org/2005/gco" xmlns:gml="http://www.opengis.net/gml/3.2">
      <contact><CI_ResponsibleParty><organisationName><gco:CharacterString>EDAC</gco:CharacterString>
      </organisationName></CI_ResponsibleParty></contact>
      <identificationInfo><MD_DataIdentification>
        <citation><CI_Citation><title><gco:CharacterString>T</gco:CharacterString></title></CI_Citation></citation>
        <extent><EX_Extent><temporalElement><EX_TemporalExtent><extent>
          <gml:TimeInstant gml:id="i"><gml:timePosition>2019-06</gml:timePosition></gml:TimeInstant>
        </extent></EX_TemporalExtent></temporalElement>
        <geographicElement><EX_GeographicBoundingBox>
          <westBoundLongitude><gco:Decimal>500</gco:Decimal></westBoundLongitude>
          <eastBoundLongitude><gco:Decimal>-103</gco:Decimal></eastBoundLongitude>
          <southBoundLatitude><gco:Decimal>31</gco:Decimal></southBoundLatitude>
          <northBoundLatitude><gco:Decimal>37</gco:Decimal></northBoundLatitude>
        </EX_GeographicBoundingBox></geographicElement></EX_Extent></extent>
      </MD_DataIdentification></identificationInfo>
    </MD_Metadata>"""
    out = summarize_iso(doc)
    assert out.time_period == TimePeriod(start="2019-06", end="2019-06")
    assert out.contact_organization == "EDAC"
    assert out.bbox is None
    assert any("bbox" in w for w in out.warnings)
    assert any("constraints" in w for w in out.warnings)


def test_iso_wrong_root_rejected() -> None:
    with pytest.raises(MetadataError):
        summarize_iso("<metadata><idinfo/></metadata>")
    with pytest.raises(MetadataError):
        summarize_fgdc(ISO_DOC)


# --------------------------------------------------------------------------- FGDC edge cases


def _fgdc(idinfo: str, extra: str = "") -> str:
    return f"<metadata><idinfo>{idinfo}</idinfo>{extra}</metadata>"


def test_fgdc_missing_sections() -> None:
    out = summarize_fgdc("<metadata/>")
    assert out.title is None
    assert out.originators == [] and out.bbox is None and out.time_period is None
    assert out.disclaimer is None
    assert out.to_dict() == {
        "standard": "FGDC-STD-001-1998",
        "warnings": [
            "no title found in the metadata",
            "no access or use constraints stated in the metadata",
        ],
    }


def test_fgdc_originators_deduped_and_capped() -> None:
    origins = "".join(f"<origin>Agency {i % 12}</origin>" for i in range(30))
    origins = "<origin>NM  Agency</origin><origin>nm agency</origin>" + origins
    out = summarize_fgdc(
        _fgdc(f"<citation><citeinfo>{origins}<title>T</title></citeinfo></citation>")
    )
    assert out.originators[0] == "NM Agency"
    assert len(out.originators) == 10
    assert len({o.casefold() for o in out.originators}) == 10


def test_fgdc_range_dates_present_and_multiple_distinfo() -> None:
    doc = _fgdc(
        "<timeperd><timeinfo><rngdates><begdate>199701</begdate><enddate>Present</enddate>"
        "</rngdates></timeinfo><current>ground condition</current></timeperd>"
        "<datacred>Census Bureau and NMIAD</datacred>"
        "<ptcontac><cntinfo><cntperp><cntper>Someone</cntper><cntorg>Person Org</cntorg>"
        "</cntperp><cntemail>x@example.org</cntemail></cntinfo></ptcontac>",
        "<distinfo><resdesc>a</resdesc></distinfo>"
        "<distinfo><distliab>  Second disclaimer.  </distliab></distinfo>"
        "<distinfo><distliab>Third.</distliab></distinfo>",
    )
    out = summarize_fgdc(doc)
    assert out.time_period == TimePeriod(
        start="1997-01", end=None, ongoing=True, reference="ground condition"
    )
    assert out.disclaimer == "Second disclaimer."
    assert out.credit == "Census Bureau and NMIAD"
    assert out.contact_organization == "Person Org"
    assert out.to_dict()["timePeriod"] == {
        "start": "1997-01",
        "ongoing": True,
        "reference": "ground condition",
    }


def test_fgdc_multiple_dates_and_unknown() -> None:
    doc = _fgdc(
        "<timeperd><timeinfo><mdattim>"
        "<sngdate><caldate>20050610</caldate></sngdate>"
        "<sngdate><caldate>Unknown</caldate></sngdate>"
        "<sngdate><caldate>2001</caldate></sngdate>"
        "</mdattim></timeinfo></timeperd>"
    )
    assert summarize_fgdc(doc).time_period == TimePeriod(start="2001", end="2005-06-10")
    unknown = _fgdc(
        "<timeperd><timeinfo><sngdate><caldate>Unknown</caldate></sngdate></timeinfo></timeperd>"
    )
    assert summarize_fgdc(unknown).time_period is None


def test_fgdc_invalid_bbox_warns() -> None:
    doc = _fgdc(
        "<spdom><bounding><westbc>-100</westbc><eastbc>-110</eastbc>"
        "<northbc>37</northbc><southbc>abc</southbc></bounding></spdom>"
    )
    out = summarize_fgdc(doc)
    assert out.bbox is None
    assert any("bbox" in w for w in out.warnings)


# --------------------------------------------------------------------------- dates


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026", "2026"),
        ("202611", "2026-11"),
        ("20261130", "2026-11-30"),
        ("2026-11-30", "2026-11-30"),
        ("2026-11", "2026-11"),
        ("2026-11-30T12:34:56", "2026-11-30"),
        ("2026-11-30T12:34:56Z", "2026-11-30"),
        ("2026-11-30T12:34:56.123-07:00", "2026-11-30"),
        ("  19970101 ", "1997-01-01"),
        ("Unknown", None),
        ("Present", None),
        ("unpublished material", None),
        ("99999999", None),
        ("9999", None),
        ("20261301", None),
        ("20260230", None),
        ("2026-13", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_date(raw: str | None, expected: str | None) -> None:
    assert normalize_date(raw) == expected


# --------------------------------------------------------------------------- hostile input


@pytest.mark.parametrize(
    "body",
    [
        "<!DOCTYPE html><html><head><title>520</title></head><body>error</body></html>",
        "<html><body><metadata/></body></html>",
        "  <HTML>\n<BODY>Server Error</BODY></HTML>",
    ],
)
def test_html_body_raises(body: str) -> None:
    with pytest.raises(MetadataError, match="HTML"):
        summarize_fgdc(body)


def test_entity_bomb_raises() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE metadata ['
        '<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
        "]><metadata><idinfo><descript><abstract>&c;</abstract></descript></idinfo></metadata>"
    )
    with pytest.raises(MetadataError, match="entities"):
        summarize_fgdc(bomb)


def test_external_entity_raises() -> None:
    xxe = (
        '<?xml version="1.0"?><!DOCTYPE metadata [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        "<metadata><idinfo><descript><abstract>&x;</abstract></descript></idinfo></metadata>"
    )
    with pytest.raises(MetadataError):
        summarize_fgdc(xxe)


@pytest.mark.parametrize("body", ["", "   ", "not xml at all", "<metadata><idinfo>", "{}"])
def test_unparseable_raises(body: str) -> None:
    with pytest.raises(MetadataError):
        summarize_fgdc(body)


def test_unsupported_standard_raises() -> None:
    with pytest.raises(MetadataError):
        summarize("ISO-19110", "<x/>")


def test_dispatch_aliases() -> None:
    assert summarize("FGDC_STD_001_1998", "<metadata/>").standard == "FGDC-STD-001-1998"
    assert summarize("iso-19115:2003", ISO_DOC).standard == "ISO-19115:2003"


def test_leak_markers_removed_from_abstract() -> None:
    leaks = " ".join(LEAK_MARKERS)
    abstract = (
        f"Roads data. {leaks} stored at /geodata/roads/roads.shp on 10.0.0.12:9300 "
        "&lt;b&gt;bold&lt;/b&gt; end."
    )
    doc = _fgdc(
        f"<citation><citeinfo><title>Roads /geodata/x/y.tif</title></citeinfo></citation>"
        f"<descript><abstract>{abstract}</abstract><purpose>{leaks}</purpose></descript>"
        f"<useconst>{leaks}</useconst>"
    )
    out = summarize_fgdc(doc)
    flat = repr(out.to_dict())
    for marker in LEAK_MARKERS:
        assert marker not in flat
    assert "10.0.0.12" not in flat
    assert "<b>" not in flat
    assert out.abstract is not None and out.abstract.startswith("Roads data.")


def test_caps_applied() -> None:
    long = "word " * 2000
    keys = "".join(f"<themekey>kw{i}</themekey>" for i in range(60))
    places = "".join(f"<placekey>place{i}</placekey>" for i in range(60))
    links = "".join(f"<onlink>https://gstore.unm.edu/a/{i}</onlink>" for i in range(9))
    doc = _fgdc(
        f"<citation><citeinfo><title>{long}</title><origin>{long}</origin>{links}"
        "<onlink>javascript:alert(1)</onlink></citeinfo></citation>"
        f"<descript><abstract>{long}</abstract><purpose>{long}</purpose></descript>"
        f"<keywords><theme>{keys}</theme><place>{places}</place></keywords>"
        f"<accconst>{long}</accconst><useconst>{long}</useconst><datacred>{long}</datacred>",
        f"<distinfo><distliab>{long}</distliab></distinfo>",
    )
    out = summarize_fgdc(doc)
    assert out.abstract is not None and len(out.abstract) == 1500
    assert out.abstract.endswith("…") and "  " not in out.abstract
    assert out.purpose is not None and len(out.purpose) <= 800 and out.purpose.endswith("…")
    assert out.title is not None and len(out.title) <= 300
    assert len(out.originators[0]) <= 200
    assert out.use_constraints is not None and len(out.use_constraints) <= 600
    assert out.access_constraints is not None and len(out.access_constraints) <= 600
    assert out.credit is not None and len(out.credit) <= 600
    assert out.disclaimer is not None and len(out.disclaimer) <= 800
    assert len(out.theme_keywords) == 25 and len(out.place_keywords) == 25
    assert out.online_links == [f"https://gstore.unm.edu/a/{i}" for i in range(5)]


def test_to_dict_camel_case_and_omits_empty() -> None:
    summary = MetadataSummary(
        standard="ISO-19115:2003",
        title="T",
        publication_date="2020",
        update_frequency="",
        theme_keywords=[],
        place_keywords=["New Mexico"],
        time_period=TimePeriod(start=None, end=None),
        bbox=(-109.0, 31.0, -103.0, 37.0),
        online_links=["https://example.org"],
    )
    assert summary.to_dict() == {
        "standard": "ISO-19115:2003",
        "title": "T",
        "publicationDate": "2020",
        "placeKeywords": ["New Mexico"],
        "bbox": [-109.0, 31.0, -103.0, 37.0],
        "onlineLinks": ["https://example.org"],
    }


# --------------------------------------------------------------------------- review: adversarial


@pytest.mark.parametrize("marker", LEAK_MARKERS)
def test_each_leak_marker_removed_on_its_own(marker: str) -> None:
    # Markers one at a time: the combined test above passes only because one ES marker
    # truncates the rest. sanitize() alone leaves ":9300", "No mapping found" and
    # "releaseDate" in place, so the summary must still drop them.
    doc = _fgdc(
        f"<citation><citeinfo><title>Roads {marker} x</title><origin>Org {marker}</origin>"
        f"<onlink>https://gstore.unm.edu/{marker}x</onlink></citeinfo></citation>"
        f"<descript><abstract>Roads data {marker}0 and more.</abstract>"
        f"<purpose>a{marker}b</purpose></descript>"
        f"<keywords><theme><themekey>k {marker}</themekey></theme></keywords>"
        f"<useconst>Use {marker} freely.</useconst>",
        f"<distinfo><distliab>Liability {marker}</distliab></distinfo>",
    )
    flat = repr(summarize_fgdc(doc).to_dict())
    assert marker not in flat


def test_leak_marker_split_by_newlines_removed() -> None:
    doc = _fgdc("<descript><abstract>Roads. No\n  mapping\tfound for [x] end</abstract></descript>")
    out = summarize_fgdc(doc)
    assert "No mapping found" not in repr(out.to_dict())


def test_leak_marker_in_iso_link_and_constraints_removed() -> None:
    doc = ISO_DOC.replace("Reference use only.", "Reference releaseDate use only.").replace(
        "services/ogc/wms", "releaseDate/wms"
    )
    out = summarize_iso(doc)
    flat = repr(out.to_dict())
    assert "releaseDate" not in flat
    assert out.online_links == []


def test_pathological_text_is_fast_and_capped() -> None:
    import time

    hostile = '{"query"' * 80_000 + " " + "source [{" * 40_000
    doc = _fgdc(
        f"<citation><citeinfo><title>{hostile}</title></citeinfo></citation>"
        f"<descript><abstract>{hostile}</abstract></descript>"
    )
    start = time.perf_counter()
    out = summarize_fgdc(doc)
    assert time.perf_counter() - start < 3.0
    assert out.abstract is None or len(out.abstract) <= 1500
    assert out.title is None or len(out.title) <= 300


def test_long_text_that_shrinks_when_sanitized_still_marked_truncated() -> None:
    # Pre-clipping before sanitize() must not silently drop the tail without an ellipsis.
    tagged = "&lt;a href='xxxxxxxxxxxx'&gt;&lt;/a&gt;w " * 3000 + "TAIL"
    doc = _fgdc(f"<descript><abstract>{tagged}</abstract></descript>")
    out = summarize_fgdc(doc)
    assert out.abstract is not None
    assert "TAIL" not in out.abstract and "<" not in out.abstract
    assert out.abstract.endswith("…")


def test_leading_whitespace_and_doctype_system_accepted() -> None:
    body = "\n  <?xml version='1.0' encoding='UTF-8'?>\n<metadata><idinfo><citation><citeinfo>"
    body += "<title>T</title></citeinfo></citation></idinfo></metadata>"
    assert summarize_fgdc(body).title == "T"
    dtd = (
        '<?xml version="1.0"?><!DOCTYPE metadata SYSTEM '
        '"http://www.fgdc.gov/metadata/fgdc-std-001-1998.dtd">'
        "<metadata><idinfo><citation><citeinfo><title>T</title></citeinfo></citation>"
        "</idinfo></metadata>"
    )
    assert summarize_fgdc(dtd).title == "T"
    assert summarize_fgdc("﻿<metadata/>").standard == "FGDC-STD-001-1998"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-04-01Z", "2026-04-01"),
        ("2026-04-01+07:00", "2026-04-01"),
        ("2026-04-01-06:00", "2026-04-01"),
        ("2026-04-01T00:00:00-06:00", "2026-04-01"),
        ("2026-04-01junk", None),
        ("20261", None),
        ("0999", None),
        ("2026-00", None),
        ("2026-02-29", None),
        ("2024-02-29", "2024-02-29"),
    ],
)
def test_normalize_date_timezones_and_invalid(raw: str, expected: str | None) -> None:
    assert normalize_date(raw) == expected


@pytest.mark.parametrize(
    "link",
    [
        "https://user:secret@gstore.unm.edu/apps/rgis/",
        "https://someone@gstore.unm.edu/",
        "https://gstore.unm.edu/a\x7fb",
        "https://gstore.unm.edu/a\x85b",
        "https://10.0.0.12/x",
        "https://gstore.unm.edu/geodata/x",
        "http:/gstore.unm.edu/x",
        "https://",
    ],
)
def test_suspicious_links_dropped(link: str) -> None:
    doc = _fgdc(f"<citation><citeinfo><onlink>{link}</onlink></citeinfo></citation>")
    assert summarize_fgdc(doc).online_links == []


def test_iso_gml32_period_multiple_boxes_and_19115_2_root() -> None:
    doc = """<gmi:MI_Metadata xmlns:gmi="http://www.isotc211.org/2005/gmi"
        xmlns:gmd="http://www.isotc211.org/2005/gmd" xmlns:gco="http://www.isotc211.org/2005/gco"
        xmlns:gml="http://www.opengis.net/gml/3.2">
      <gmd:identificationInfo><gmd:MD_DataIdentification>
        <gmd:citation><gmd:CI_Citation><gmd:title><gco:CharacterString>T</gco:CharacterString>
        </gmd:title></gmd:CI_Citation></gmd:citation>
        <gmd:resourceConstraints><gmd:MD_LegalConstraints>
          <gmd:accessConstraints><gmd:MD_RestrictionCode codeListValue="restricted"/>
          </gmd:accessConstraints>
          <gmd:useConstraints><gmd:MD_RestrictionCode codeListValue="otherRestrictions"/>
          </gmd:useConstraints>
          <gmd:otherConstraints><gco:CharacterString>Cite EDAC.</gco:CharacterString>
          </gmd:otherConstraints>
        </gmd:MD_LegalConstraints></gmd:resourceConstraints>
        <gmd:extent><gmd:EX_Extent>
          <gmd:geographicElement><gmd:EX_GeographicBoundingBox>
            <gmd:westBoundLongitude><gco:Decimal>-109</gco:Decimal></gmd:westBoundLongitude>
            <gmd:eastBoundLongitude><gco:Decimal>-106</gco:Decimal></gmd:eastBoundLongitude>
            <gmd:southBoundLatitude><gco:Decimal>34</gco:Decimal></gmd:southBoundLatitude>
            <gmd:northBoundLatitude><gco:Decimal>37</gco:Decimal></gmd:northBoundLatitude>
          </gmd:EX_GeographicBoundingBox></gmd:geographicElement>
          <gmd:geographicElement><gmd:EX_GeographicBoundingBox>
            <gmd:westBoundLongitude><gco:Decimal>-105</gco:Decimal></gmd:westBoundLongitude>
            <gmd:eastBoundLongitude><gco:Decimal>-103</gco:Decimal></gmd:eastBoundLongitude>
            <gmd:southBoundLatitude><gco:Decimal>31.3</gco:Decimal></gmd:southBoundLatitude>
            <gmd:northBoundLatitude><gco:Decimal>NaN</gco:Decimal></gmd:northBoundLatitude>
          </gmd:EX_GeographicBoundingBox></gmd:geographicElement>
          <gmd:geographicElement><gmd:EX_GeographicBoundingBox>
            <gmd:westBoundLongitude><gco:Decimal>-104</gco:Decimal></gmd:westBoundLongitude>
            <gmd:eastBoundLongitude><gco:Decimal>-103</gco:Decimal></gmd:eastBoundLongitude>
            <gmd:southBoundLatitude><gco:Decimal>31.3</gco:Decimal></gmd:southBoundLatitude>
            <gmd:northBoundLatitude><gco:Decimal>33</gco:Decimal></gmd:northBoundLatitude>
          </gmd:EX_GeographicBoundingBox></gmd:geographicElement>
          <gmd:temporalElement><gmd:EX_TemporalExtent><gmd:extent>
            <gml:TimePeriod gml:id="p">
              <gml:begin><gml:TimeInstant gml:id="b"><gml:timePosition>19970101</gml:timePosition>
              </gml:TimeInstant></gml:begin>
              <gml:end><gml:TimeInstant gml:id="e"><gml:timePosition>2001-12-31T00:00:00Z
              </gml:timePosition></gml:TimeInstant></gml:end>
            </gml:TimePeriod>
          </gmd:extent></gmd:EX_TemporalExtent></gmd:temporalElement>
        </gmd:EX_Extent></gmd:extent>
      </gmd:MD_DataIdentification></gmd:identificationInfo>
    </gmi:MI_Metadata>"""
    out = summarize("ISO", doc)
    assert out.title == "T"
    assert out.bbox == (-109.0, 31.3, -103.0, 37.0)
    assert out.time_period == TimePeriod(start="1997-01-01", end="2001-12-31")
    assert out.access_constraints == "restricted"
    assert out.use_constraints == "Cite EDAC."
    assert out.warnings == []


def test_wrong_roots_and_non_metadata_xml_rejected() -> None:
    for body in ("<rss/>", "<MD_Metadata/>", "<gmd:x xmlns:gmd='urn:x'/>"):
        with pytest.raises(MetadataError):
            summarize_fgdc(body)
    with pytest.raises(MetadataError):
        summarize_iso("<rss/>")
    with pytest.raises(MetadataError):
        summarize("", "<metadata/>")


def test_errors_never_echo_upstream_text() -> None:
    secret = "/geodata/secret/thing.shp"
    for body in (f"<metadata>{secret}", f"<html><body>{secret}</body></html>", f"<{secret}/>"):
        with pytest.raises(MetadataError) as info:
            summarize_fgdc(body)
        assert "geodata" not in str(info.value)
