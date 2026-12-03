"""OGC capability, schema and exception parsing (rgis_mcp.access.ogc)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rgis_mcp.access.ogc import (
    FieldInfo,
    OgcError,
    parse_describe_feature_type,
    parse_exception,
    parse_wfs_capabilities,
    parse_wms_capabilities,
    pick_layer,
)
from rgis_mcp.sanitize import LEAK_MARKERS, sanitize

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NAIP = "ortho_1-1_hm_s_nm003_2024_1"
NM911 = "NM911_Address_202611"


def _fixture(rel: str) -> str:
    return (FIXTURES / rel).read_text(encoding="latin-1")


WMS_130 = """<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms">
  <Service>
    <Name>WMS</Name><Title>t</Title><MaxWidth>2048</MaxWidth><MaxHeight>4096</MaxHeight>
  </Service>
  <Capability>
    <Request>
      <GetMap><Format>image/png</Format><Format>image/jpeg</Format><Format>image/png</Format></GetMap>
      <GetFeatureInfo><Format>text/plain</Format><Format>application/vnd.ogc.gml</Format></GetFeatureInfo>
    </Request>
    <Layer>
      <Title>Root</Title>
      <CRS>epsg:4326 EPSG:3857</CRS>
      <EX_GeographicBoundingBox>
        <westBoundLongitude>-109.05</westBoundLongitude>
        <eastBoundLongitude>-103.0</eastBoundLongitude>
        <southBoundLatitude>31.33</southBoundLatitude>
        <northBoundLatitude>37.0</northBoundLatitude>
      </EX_GeographicBoundingBox>
      <Layer queryable="1">
        <Name>g_2020_roads</Name>
        <Title>Roads 2020</Title>
        <CRS>EPSG:26913</CRS>
      </Layer>
      <Layer>
        <Title>Group</Title>
        <EX_GeographicBoundingBox>
          <westBoundLongitude>-107</westBoundLongitude>
          <eastBoundLongitude>-106</eastBoundLongitude>
          <southBoundLatitude>35</southBoundLatitude>
          <northBoundLatitude>36</northBoundLatitude>
        </EX_GeographicBoundingBox>
        <Layer><Name>rivers</Name><Title></Title></Layer>
        <Layer>
          <Name>bad_box</Name><Title>Bad</Title>
          <BoundingBox CRS="CRS:84" minx="-106.5" miny="35.1" maxx="-106.4" maxy="35.2"/>
        </Layer>
      </Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
"""

WMS_111_EXCEPTION = (
    '<ServiceExceptionReport version="1.1.1"><ServiceException code="LayerNotDefined">'
    "msWMSLoadGetMapParams(): WMS server error. Invalid layer(s) given in the LAYERS "
    "parameter.</ServiceException></ServiceExceptionReport>"
)

ENTITY_BOMB = """<?xml version="1.0"?>
<!DOCTYPE lolz [
 <!ENTITY lol "lol">
 <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
 <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
]>
<WMT_MS_Capabilities version="1.1.1"><Service><Title>&lol3;</Title></Service></WMT_MS_Capabilities>
"""

EXTERNAL_ENTITY = """<?xml version="1.0"?>
<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<ExceptionReport><Exception exceptionCode="X"><ExceptionText>&xxe;</ExceptionText></Exception></ExceptionReport>
"""

LEAKY = "Roads /geodata/rgis/roads.shp at 10.1.2.3:9300 SearchPhaseExecutionException releaseDate"


# --------------------------------------------------------------------------- WMS


def test_wms_111_fixture_naip() -> None:
    caps = parse_wms_capabilities(_fixture("wms/wms_GetCapabilities_200_e4b93bc6.xml"))
    assert caps.version == "1.1.1"
    assert [layer.name for layer in caps.layers] == [NAIP]
    layer = caps.layers[0]
    # The nested, more specific entry of the same name wins.
    assert layer.title == "Catron County, 2024 NAIP NC Ortho Mosaic"
    assert layer.bbox == (-109.097, 33.1289, -107.637, 34.6864)
    assert layer.queryable is False
    assert layer.srs[:2] == ("EPSG:26912", "EPSG:4326")
    assert "EPSG:3857" in layer.srs
    assert all(s == s.upper() for s in layer.srs)
    assert len(set(layer.srs)) == len(layer.srs)
    assert caps.max_width is None and caps.max_height is None
    assert caps.map_formats[0] == "image/png"
    assert "image/png; mode=8bit" in caps.map_formats
    assert caps.info_formats == ()
    assert pick_layer([x.name for x in caps.layers], NAIP) == NAIP


def test_wms_130_nested_inheritance() -> None:
    caps = parse_wms_capabilities(WMS_130)
    assert caps.version == "1.3.0"
    assert (caps.max_width, caps.max_height) == (2048, 4096)
    assert caps.map_formats == ("image/png", "image/jpeg")
    assert caps.info_formats == ("text/plain", "application/vnd.ogc.gml")
    by_name = {layer.name: layer for layer in caps.layers}
    assert list(by_name) == ["g_2020_roads", "rivers", "bad_box"]
    roads = by_name["g_2020_roads"]
    assert roads.queryable is True
    assert roads.srs == ("EPSG:4326", "EPSG:3857", "EPSG:26913")
    assert roads.bbox == (-109.05, 31.33, -103.0, 37.0)
    rivers = by_name["rivers"]
    assert rivers.title == "rivers"  # empty title falls back to the name
    assert rivers.bbox == (-107.0, 35.0, -106.0, 36.0)  # nearest parent wins
    assert rivers.srs == ("EPSG:4326", "EPSG:3857")
    assert by_name["bad_box"].bbox == (-106.5, 35.1, -106.4, 35.2)  # CRS:84 BoundingBox


def test_wms_invalid_bbox_is_none() -> None:
    doc = (
        '<WMT_MS_Capabilities version="1.1.1"><Capability><Layer><Name>a</Name>'
        '<LatLonBoundingBox minx="-100" miny="40" maxx="-110" maxy="30"/></Layer>'
        '<Layer><Name>b</Name><LatLonBoundingBox minx="nan" miny="1" maxx="2" maxy="3"/></Layer>'
        '<Layer><Name>c</Name><LatLonBoundingBox minx="677508" miny="1" maxx="808262" maxy="3"/>'
        "</Layer></Capability></WMT_MS_Capabilities>"
    )
    caps = parse_wms_capabilities(doc)
    assert [layer.bbox for layer in caps.layers] == [None, None, None]


def test_wms_exception_report_raises() -> None:
    with pytest.raises(OgcError) as info:
        parse_wms_capabilities(WMS_111_EXCEPTION)
    assert info.value.code == "LayerNotDefined"
    assert "Invalid layer(s)" in info.value.message


@pytest.mark.parametrize(
    "doc",
    [
        "",
        "not xml at all",
        "<html><body>520 Unknown Error</body></html>",
        '<WFS_Capabilities version="1.0.0"/>',
        "<WMT_MS_Capabilities><unclosed></WMT_MS_Capabilities>",
    ],
)
def test_wms_unparseable_or_wrong_root(doc: str) -> None:
    with pytest.raises(OgcError) as info:
        parse_wms_capabilities(doc)
    assert info.value.code == "parse"


def test_entity_bomb_refused() -> None:
    for parse in (parse_wms_capabilities, parse_wfs_capabilities):
        with pytest.raises(OgcError) as info:
            parse(ENTITY_BOMB)
        assert info.value.code == "parse"
    with pytest.raises(OgcError) as info:
        parse_describe_feature_type(ENTITY_BOMB, "x")
    assert info.value.code == "parse"
    assert parse_exception(EXTERNAL_ENTITY) is None


def test_leak_markers_in_titles_are_sanitized() -> None:
    doc = (
        f'<WMT_MS_Capabilities version="1.1.1"><Capability><Layer><Name>roads</Name>'
        f"<Title><![CDATA[<b>{LEAKY}</b>]]></Title></Layer>"
        f"<Layer><Name>/geodata/rgis/x.tif</Name><Title>t</Title></Layer>"
        f"</Capability></WMT_MS_Capabilities>"
    )
    caps = parse_wms_capabilities(doc)
    assert [layer.name for layer in caps.layers] == ["roads"]  # a leaky id is dropped
    title = caps.layers[0].title
    for marker in (*LEAK_MARKERS, "10.1.2.3", "<b>"):
        assert marker not in title, marker
    assert len(title) <= 200

    wfs = (
        '<WFS_Capabilities version="1.0.0"><FeatureTypeList><FeatureType><Name>roads</Name>'
        f"<Title>{LEAKY}</Title></FeatureType></FeatureTypeList></WFS_Capabilities>"
    )
    ft_title = parse_wfs_capabilities(wfs).feature_types[0].title
    for marker in LEAK_MARKERS:
        assert marker not in ft_title, marker

    error = parse_exception(
        f"<ServiceExceptionReport><ServiceException>{LEAKY}</ServiceException>"
        "</ServiceExceptionReport>"
    )
    assert error is not None
    for marker in LEAK_MARKERS:
        assert marker not in error.message, marker
        assert marker not in str(error), marker


def test_titles_are_capped() -> None:
    doc = (
        '<WMT_MS_Capabilities version="1.1.1"><Capability><Layer><Name>a</Name>'
        f"<Title>{'x' * 1000}</Title></Layer></Capability></WMT_MS_Capabilities>"
    )
    assert len(parse_wms_capabilities(doc).layers[0].title) == 200


# --------------------------------------------------------------------------- WFS


def test_wfs_100_fixture_nm911() -> None:
    caps = parse_wfs_capabilities(_fixture("wfs/wfs_GetCapabilities_200_83f81e4f.xml"))
    assert caps.version == "1.0.0"
    assert len(caps.feature_types) == 1
    ft = caps.feature_types[0]
    assert ft.name == NM911
    assert ft.title == "New Mexico Address Points - November 2026"
    assert ft.bbox == (-109.03, 31.3203, -102.916, 37.0455)
    assert ft.srs == "EPSG:4326"
    assert caps.output_formats == ("GML2",)


def test_wfs_110_synthetic() -> None:
    doc = """<?xml version="1.0"?>
<wfs:WFS_Capabilities version="1.1.0" xmlns:wfs="http://www.opengis.net/wfs"
    xmlns:ows="http://www.opengis.net/ows">
  <ows:OperationsMetadata>
    <ows:Operation name="DescribeFeatureType">
      <ows:Parameter name="outputFormat"><ows:Value>XMLSCHEMA</ows:Value></ows:Parameter>
    </ows:Operation>
    <ows:Operation name="GetFeature">
      <ows:Parameter name="resultType"><ows:Value>results</ows:Value></ows:Parameter>
      <ows:Parameter name="outputFormat">
        <ows:Value>text/xml; subtype=gml/3.1.1</ows:Value>
      </ows:Parameter>
    </ows:Operation>
  </ows:OperationsMetadata>
  <wfs:FeatureTypeList>
    <wfs:FeatureType>
      <wfs:Name>g_1990_wells</wfs:Name>
      <wfs:Title>Wells</wfs:Title>
      <wfs:DefaultSRS>urn:ogc:def:crs:EPSG::4326</wfs:DefaultSRS>
      <ows:WGS84BoundingBox>
        <ows:LowerCorner>-109.0 31.3</ows:LowerCorner>
        <ows:UpperCorner>-103.0 37.0</ows:UpperCorner>
      </ows:WGS84BoundingBox>
    </wfs:FeatureType>
    <wfs:FeatureType>
      <wfs:Name>noBox</wfs:Name><wfs:Title>x</wfs:Title>
      <ows:WGS84BoundingBox><ows:LowerCorner>1</ows:LowerCorner></ows:WGS84BoundingBox>
    </wfs:FeatureType>
  </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>
"""
    caps = parse_wfs_capabilities(doc)
    assert caps.version == "1.1.0"
    assert caps.output_formats == ("text/xml; subtype=gml/3.1.1",)
    wells, no_box = caps.feature_types
    assert wells.name == "g_1990_wells"
    assert wells.bbox == (-109.0, 31.3, -103.0, 37.0)
    assert wells.srs == "urn:ogc:def:crs:EPSG::4326"
    assert no_box.bbox is None and no_box.srs is None
    assert pick_layer([t.name for t in caps.feature_types], "1990_wells") == "g_1990_wells"


def test_wfs_wrong_root_and_exception() -> None:
    with pytest.raises(OgcError) as info:
        parse_wfs_capabilities("<WMT_MS_Capabilities/>")
    assert info.value.code == "parse"
    with pytest.raises(OgcError) as info:
        parse_wfs_capabilities(_fixture("wfs/wfs_GetFeature_200_f3b7dec4.xml"))
    assert info.value.code == "InvalidParameterValue"


# --------------------------------------------------------------------------- DescribeFeatureType


def test_describe_feature_type_fixture_nm911() -> None:
    text = _fixture("wfs/wfs_DescribeFeatureType_200_814a35e7.xml")
    schema = parse_describe_feature_type(text, NM911)
    assert schema.typename == NM911
    assert schema.geometry_field == "msGeometry"
    assert schema.geometry_type == "Geometry"
    names = [f.name for f in schema.fields]
    assert names[:3] == ["STRUCT_ID", "ADD_NUMBER", "ADD_SUFFIX"]
    assert names[-1] == "EXCEPTION"
    assert len(names) == 18
    assert "msGeometry" not in names
    assert all(f.type == "string" for f in schema.fields)
    # A prefixed typename resolves the same way.
    assert parse_describe_feature_type(text, f"ms:{NM911}") == schema
    # The only complexType is used even when the typename does not match.
    assert parse_describe_feature_type(text, "other").fields == schema.fields


def test_describe_feature_type_multiple_types() -> None:
    doc = """<?xml version="1.0"?>
<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:gml="http://www.opengis.net/gml"
    xmlns:ms="http://mapserver.gis.umn.edu/mapserver">
  <xsd:element name="wells" type="ms:wellsType"/>
  <xsd:element name="roads" type="ms:roadsType"/>
  <xsd:complexType name="wellsType"><xsd:complexContent><xsd:extension base="gml:AbstractFeatureType">
    <xsd:sequence>
      <xsd:element name="depth" type="xsd:double"/>
      <xsd:element name="geom" type="gml:PointPropertyType"/>
      <xsd:element name="count" type="integer"/>
      <xsd:element name="kind"><xsd:simpleType><xsd:restriction base="xsd:string"/></xsd:simpleType></xsd:element>
      <xsd:element name="other_geom" type="gml:MultiPolygonPropertyType"/>
    </xsd:sequence>
  </xsd:extension></xsd:complexContent></xsd:complexType>
  <xsd:complexType name="roadsType"><xsd:sequence>
    <xsd:element name="the_geom" type="gml:MultiLineStringPropertyType"/>
  </xsd:sequence></xsd:complexType>
</xsd:schema>
"""
    wells = parse_describe_feature_type(doc, "ms:wells")
    assert wells.typename == "wells"
    assert wells.geometry_field == "geom"
    assert wells.geometry_type == "Point"
    assert wells.fields == (
        FieldInfo("depth", "double"),
        FieldInfo("count", "integer"),
        FieldInfo("kind", "string"),
    )
    roads = parse_describe_feature_type(doc, "ROADS")
    assert (roads.geometry_field, roads.geometry_type, roads.fields) == (
        "the_geom",
        "MultiLineString",
        (),
    )
    with pytest.raises(OgcError) as info:
        parse_describe_feature_type(doc, "missing")
    assert info.value.code == "parse"


def test_describe_feature_type_errors() -> None:
    with pytest.raises(OgcError) as info:
        parse_describe_feature_type("<WFS_Capabilities/>", "x")
    assert info.value.code == "parse"
    with pytest.raises(OgcError) as info:
        parse_describe_feature_type(WMS_111_EXCEPTION, "x")
    assert info.value.code == "LayerNotDefined"


# --------------------------------------------------------------------------- exceptions


def test_parse_exception_ows_fixture_http_200() -> None:
    error = parse_exception(_fixture("wfs/wfs_GetFeature_200_f3b7dec4.xml"))
    assert isinstance(error, OgcError)
    assert error.code == "InvalidParameterValue"
    assert error.message == (
        "msWFSDispatch(): WFS server error. WFS Server does not support VERSION 2.0.0."
    )


def test_parse_exception_wms_111() -> None:
    error = parse_exception(WMS_111_EXCEPTION)
    assert error is not None
    assert error.code == "LayerNotDefined"
    assert error.message.startswith("msWMSLoadGetMapParams(): WMS server error.")
    assert "LayerNotDefined" in str(error)
    assert isinstance(error, ValueError)


def test_parse_exception_namespaced_130_and_multiple() -> None:
    doc = (
        '<ServiceExceptionReport xmlns="http://www.opengis.net/ogc" version="1.3.0">'
        "<ServiceException>first</ServiceException>"
        '<ServiceException code="InvalidCRS">second</ServiceException>'
        "</ServiceExceptionReport>"
    )
    error = parse_exception(doc)
    assert error is not None
    assert error.code == "InvalidCRS"
    assert error.message == "first; second"


def test_parse_exception_message_capped_and_defaulted() -> None:
    long_doc = (
        f'<ServiceExceptionReport><ServiceException code="bad code!">{"y" * 2000}'
        "</ServiceException></ServiceExceptionReport>"
    )
    error = parse_exception(long_doc)
    assert error is not None
    assert error.code is None  # an implausible code is dropped
    assert len(error.message) <= 300
    empty = parse_exception(
        "<ows:ExceptionReport xmlns:ows='x'><ows:Exception/></ows:ExceptionReport>"
    )
    assert empty is not None and empty.message


@pytest.mark.parametrize(
    "garbage",
    [
        "",
        "Exception",
        "<<<Exception>>>",
        "\x00\x01Exception\xff",
        "<html><body>ServiceException 520</body></html>",
        "<ServiceException",
        '{"Exception": 1}',
    ],
)
def test_parse_exception_garbage_returns_none(garbage: str) -> None:
    assert parse_exception(garbage) is None


def test_parse_exception_non_exception_documents() -> None:
    # Capabilities and schemas are not exceptions (even with a field named EXCEPTION).
    assert parse_exception(_fixture("wms/wms_GetCapabilities_200_e4b93bc6.xml")) is None
    assert parse_exception(_fixture("wfs/wfs_DescribeFeatureType_200_814a35e7.xml")) is None
    assert parse_exception("<Exceptional/>") is None


def test_parse_exception_cheap_without_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    # No "Exception" in the head: not parsed at all (a parse would find the report).
    import rgis_mcp.access.ogc as ogc

    calls: list[int] = []
    real = ogc._parse

    def spy(text: str) -> object:
        calls.append(len(text))
        return real(text)

    monkeypatch.setattr(ogc, "_parse", spy)
    late = "<!--" + " " * 5000 + "-->" + WMS_111_EXCEPTION
    assert parse_exception(late) is None
    assert parse_exception("<WMT_MS_Capabilities/>") is None
    assert calls == []
    assert parse_exception(WMS_111_EXCEPTION) is not None
    assert calls == [len(WMS_111_EXCEPTION)]


# --------------------------------------------------------------------------- pick_layer


@pytest.mark.parametrize(
    ("names", "dataset", "expected"),
    [
        (["roads", "rivers"], "roads", "roads"),
        (["g_2020_roads", "rivers"], "2020_roads", "g_2020_roads"),
        (["2020_roads", "g_2020_roads"], "2020_roads", "2020_roads"),
        (["Roads", "rivers"], "roads", "Roads"),
        (["G_2020_Roads", "rivers"], "2020_roads", "G_2020_Roads"),
        (["only_one"], "something_else", "only_one"),
        (["only_one", "only_one"], None, "only_one"),
        (["a", "b"], "c", None),
        (["a", "b"], None, None),
        ([], "a", None),
    ],
)
def test_pick_layer(names: list[str], dataset: str | None, expected: str | None) -> None:
    assert pick_layer(names, dataset) == expected


def test_ogc_error_attributes() -> None:
    error = OgcError("parse")
    assert error.code == "parse"
    assert error.message
    assert OgcError(None, "boom").message == "boom"
    assert str(OgcError(None, "boom")) == "boom"


# --------------------------------------------------------------------------- review: adversarial


def _wms(inner: str, root: str = "WMT_MS_Capabilities") -> str:
    return f'<{root} version="1.1.1">{inner}</{root}>'


@pytest.mark.parametrize("value", ["²", "²³", "9" * 5000, "-5", " 12 x"])
def test_wms_max_size_hostile_values_are_none(value: str) -> None:
    # "²".isdigit() is True but int("²") raises; 5000 digits exceed int's str limit.
    doc = _wms(f"<Service><MaxWidth>{value}</MaxWidth><MaxHeight>{value}</MaxHeight></Service>")
    caps = parse_wms_capabilities(doc)
    assert (caps.max_width, caps.max_height) == (None, None)


def test_wms_deeply_nested_layers_do_not_crash() -> None:
    depth = 5000
    doc = _wms(
        "<Capability><Layer><Name>top</Name><SRS>EPSG:4326</SRS>"
        + "<Layer>" * depth
        + "<Name>deep</Name>"
        + "</Layer>" * depth
        + "</Layer></Capability>"
    )
    caps = parse_wms_capabilities(doc)  # no RecursionError
    assert caps.layers[0].name == "top"


@pytest.mark.parametrize(
    "raw",
    [
        "/geo:9300data/rgis/x.tif",
        "No :9300mapping found",
        "release:9300Date",
        "Search:9300PhaseExecutionException",
        "shard:9300Failures",
        "No mapping :9300 found",
    ],
)
def test_leak_markers_are_not_reassembled_by_removal(raw: str) -> None:
    caps = parse_wms_capabilities(
        _wms(f"<Capability><Layer><Name>a</Name><Title>{raw}</Title></Layer></Capability>")
    )
    error = parse_exception(
        f"<ServiceExceptionReport><ServiceException>{raw}</ServiceException>"
        "</ServiceExceptionReport>"
    )
    assert error is not None
    for text in (caps.layers[0].title, error.message, str(error)):
        for marker in LEAK_MARKERS:
            assert marker not in text, (marker, text)


def test_overlong_srs_is_dropped_not_truncated() -> None:
    long_srs = "EPSG:" + "1" * 200
    caps = parse_wms_capabilities(
        _wms(
            f"<Capability><Layer><Name>a</Name><SRS>{long_srs} EPSG:4326</SRS></Layer></Capability>"
        )
    )
    assert caps.layers[0].srs == ("EPSG:4326",)
    wfs = (
        '<WFS_Capabilities version="1.0.0"><FeatureTypeList><FeatureType><Name>a</Name>'
        f"<SRS>{long_srs}</SRS></FeatureType></FeatureTypeList></WFS_Capabilities>"
    )
    assert parse_wfs_capabilities(wfs).feature_types[0].srs is None


def test_pick_layer_case_insensitive_prefers_raw_name_over_prefixed() -> None:
    # Same precedence as the exact pass: the dataset name, then "g_" + name.
    assert pick_layer(["G_2020_roads", "2020_ROADS"], "2020_roads") == "2020_ROADS"
    assert pick_layer(["G_2020_ROADS", "other"], "2020_roads") == "G_2020_ROADS"


def test_sanitize_input_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    # sanitize() has super-linear patterns; a huge upstream title must not reach it whole.
    import rgis_mcp.access.ogc as ogc

    seen: list[int] = []
    real = sanitize

    def spy(text: str | None) -> str:
        seen.append(len(text or ""))
        return real(text)

    monkeypatch.setattr(ogc, "sanitize", spy)
    title = '{"query" ' * 200_000
    caps = parse_wms_capabilities(
        _wms(f"<Capability><Layer><Name>a</Name><Title>{title}</Title></Layer></Capability>")
    )
    assert len(caps.layers[0].title) <= 200
    assert seen and max(seen) <= 20_000


def test_parse_exception_mapserver_111_with_doctype_and_latin1() -> None:
    doc = (
        '<?xml version=\'1.0\' encoding="ISO-8859-1" standalone="no" ?>\n'
        '<!DOCTYPE ServiceExceptionReport SYSTEM "http://schemas.opengis.net/wms/1.1.1/'
        'exception_1_1_1.dtd">\n<ServiceExceptionReport version="1.1.1">\n'
        '<ServiceException code="InvalidSRS">\nmsWMSLoadGetMapParams(): Peñasco SRS\n'
        "</ServiceException>\n</ServiceExceptionReport>"
    )
    error = parse_exception(doc)
    assert error is not None
    assert error.code == "InvalidSRS"
    assert error.message == "msWMSLoadGetMapParams(): Peñasco SRS"


@pytest.mark.parametrize("garbage", ["<ServiceExceptionReport>\ud800", "\ud800Exception"])
def test_unencodable_text_is_handled(garbage: str) -> None:
    assert parse_exception(garbage) is None
    with pytest.raises(OgcError) as info:
        parse_wms_capabilities(garbage)
    assert info.value.code == "parse"
