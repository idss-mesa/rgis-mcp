"""GML 2 (and GML 3 best effort) WFS GetFeature parsing into GeoJSON features."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rgis_mcp.access.gml import GmlError, GmlResult, parse_feature_collection
from rgis_mcp.sanitize import LEAK_MARKERS

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wfs"
ADDRESS_POINTS = FIXTURES / "wfs_GetFeature_200_1beb9df0.xml"
EXCEPTION_REPORT = FIXTURES / "wfs_GetFeature_200_f3b7dec4.xml"

NS = (
    'xmlns:wfs="http://www.opengis.net/wfs" xmlns:gml="http://www.opengis.net/gml" '
    'xmlns:ms="http://mapserver.gis.umn.edu/mapserver"'
)


def collection(*features: str, bounded: str = "", members: bool = False) -> str:
    """A WFS FeatureCollection holding ``features`` (one featureMember each by default)."""
    if members:
        body = "<gml:featureMembers>" + "".join(features) + "</gml:featureMembers>"
    else:
        body = "".join(f"<gml:featureMember>{f}</gml:featureMember>" for f in features)
    return f"<wfs:FeatureCollection {NS}>{bounded}{body}</wfs:FeatureCollection>"


def feature(geometry: str = "", props: str = "<ms:NAME>x</ms:NAME>", fid: str = "") -> str:
    attr = f' fid="{fid}"' if fid else ""
    geom = f"<ms:msGeometry>{geometry}</ms:msGeometry>" if geometry else ""
    return f"<ms:layer{attr}>{geom}{props}</ms:layer>"


def geometry_of(gml: str, **kwargs: Any) -> Any:
    result = parse_feature_collection(collection(feature(gml)), **kwargs)
    assert result.warnings == []
    return result.features[0]["geometry"]


def coords(text: str, **attrs: str) -> str:
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f"<gml:coordinates{extra}>{text}</gml:coordinates>"


SQUARE = "0,0 10,0 10,10 0,10 0,0"
HOLE = "2,2 2,4 4,4 4,2 2,2"


def gml2_polygon(outer: str = SQUARE, *holes: str) -> str:
    inner = "".join(
        f"<gml:innerBoundaryIs><gml:LinearRing>{coords(h)}</gml:LinearRing></gml:innerBoundaryIs>"
        for h in holes
    )
    return (
        "<gml:Polygon><gml:outerBoundaryIs><gml:LinearRing>"
        f"{coords(outer)}</gml:LinearRing></gml:outerBoundaryIs>{inner}</gml:Polygon>"
    )


SQUARE_RING = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]]
HOLE_RING = [[2.0, 2.0], [2.0, 4.0], [4.0, 4.0], [4.0, 2.0], [2.0, 2.0]]


# ------------------------------------------------------------------ recorded fixtures


def test_recorded_address_points() -> None:
    text = ADDRESS_POINTS.read_text(encoding="iso-8859-1")
    result = parse_feature_collection(text)
    assert isinstance(result, GmlResult)
    assert result.feature_count == 2
    assert len(result.features) == 2
    assert result.warnings == []
    assert result.geometries_omitted == 0
    assert result.bbox == (-106.67623, 35.095554, -106.660776, 35.115366)
    first, second = result.features
    assert first["type"] == "Feature"
    assert first["id"] is None  # MapServer: "FeatureId item 'FID' not found" (comment ignored)
    assert first["geometry"] == {"type": "Point", "coordinates": [-106.67623, 35.095554]}
    assert second["geometry"] == {"type": "Point", "coordinates": [-106.660776, 35.115366]}
    props = first["properties"]
    assert props["ADD_NUMBER"] == "2403"
    assert props["STR_NAME_1"] == "CENTRAL AVE NW"
    assert props["COMNAME"] == "ALBUQUERQUE"
    assert props["ZIPCODE"] == "87104"
    assert props["ADD_SUFFIX"] is None  # empty element
    assert props["EXCEPTION"] == "N"  # a field named EXCEPTION is not an OGC exception
    assert "msGeometry" not in props and "boundedBy" not in props
    assert second["properties"]["STR_NAME"] == "PHOENIX"
    assert second["properties"]["ZIPCODE"] == "87107"
    assert "bbox" not in first


def test_recorded_exception_report_raises() -> None:
    text = EXCEPTION_REPORT.read_text(encoding="iso-8859-1")
    with pytest.raises(GmlError) as info:
        parse_feature_collection(text)
    msg = str(info.value)
    assert msg.startswith("OGC exception: ")
    assert "InvalidParameterValue" in msg
    assert "VERSION 2.0.0" in msg
    assert len(msg) <= len("OGC exception: ") + 300


def test_service_exception_report_wfs_1_0() -> None:
    body = (
        '<?xml version="1.0" encoding="ISO-8859-1"?>'
        '<ServiceExceptionReport version="1.2.0" xmlns="http://www.opengis.net/ogc">'
        '<ServiceException code="InvalidParameterValue">msWFSGetFeature(): bad '
        "/geodata/secret/x.shp at 10.0.0.1:9300 &lt;b&gt;html&lt;/b&gt;"
        + "y" * 600
        + "</ServiceException></ServiceExceptionReport>"
    )
    with pytest.raises(GmlError) as info:
        parse_feature_collection(body)
    msg = str(info.value)
    assert msg.startswith("OGC exception: InvalidParameterValue:")
    assert "<b>" not in msg
    for marker in LEAK_MARKERS:
        assert marker not in msg
    assert "10.0.0.1" not in msg
    assert len(msg) <= len("OGC exception: ") + 300


# ----------------------------------------------------------------- document level


def test_iso_8859_1_declaration_on_decoded_str_keeps_non_ascii() -> None:
    body = "<?xml version='1.0' encoding=\"ISO-8859-1\" ?>" + collection(
        feature("", "<ms:COUNTY>Doña Ana</ms:COUNTY>")
    )
    result = parse_feature_collection(body)
    assert result.features[0]["properties"]["COUNTY"] == "Doña Ana"


def test_bom_and_leading_whitespace_tolerated() -> None:
    result = parse_feature_collection("﻿\n  " + collection(feature()))
    assert result.feature_count == 1


def test_empty_collection() -> None:
    body = (
        f"<wfs:FeatureCollection {NS}><gml:boundedBy><gml:null>missing</gml:null>"
        "</gml:boundedBy></wfs:FeatureCollection>"
    )
    result = parse_feature_collection(body)
    assert result.features == []
    assert result.feature_count == 0
    assert result.bbox is None
    assert result.warnings == []


def test_gml_root_feature_collection_and_gml3_envelope_bbox() -> None:
    body = (
        '<gml:FeatureCollection xmlns:gml="http://www.opengis.net/gml">'
        "<gml:boundedBy><gml:Envelope><gml:lowerCorner>-107 33</gml:lowerCorner>"
        "<gml:upperCorner>-105 36</gml:upperCorner></gml:Envelope></gml:boundedBy>"
        '<gml:featureMember><f gml:id="f.1"><n>1</n></f></gml:featureMember>'
        "</gml:FeatureCollection>"
    )
    result = parse_feature_collection(body)
    assert result.bbox == (-107.0, 33.0, -105.0, 36.0)
    assert result.features[0]["id"] == "f.1"
    assert result.features[0]["geometry"] is None


def test_malformed_collection_bbox_is_none() -> None:
    bounded = "<gml:boundedBy><gml:Box>" + coords("a,b c,d") + "</gml:Box></gml:boundedBy>"
    result = parse_feature_collection(collection(feature(), bounded=bounded))
    assert result.bbox is None


@pytest.mark.parametrize(
    "body",
    ["", "   ", "not xml at all", "<html><body>520 Unknown Error</body></html>", "<a><b></a>"],
)
def test_not_a_feature_collection(body: str) -> None:
    with pytest.raises(GmlError) as info:
        parse_feature_collection(body)
    assert "520" not in str(info.value)
    assert "<" not in str(info.value).replace("'", "")


def test_billion_laughs_refused() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
        '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        '<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">]>'
        "<lolz>&lol3;</lolz>"
    )
    with pytest.raises(GmlError, match="DTD or entity"):
        parse_feature_collection(bomb)


def test_external_entity_refused() -> None:
    xxe = (
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        f"<wfs:FeatureCollection {NS}><gml:featureMember><ms:l><ms:a>&x;</ms:a></ms:l>"
        "</gml:featureMember></wfs:FeatureCollection>"
    )
    with pytest.raises(GmlError):
        parse_feature_collection(xxe)


def test_plain_doctype_refused() -> None:
    body = "<!DOCTYPE wfs:FeatureCollection>" + collection(feature())
    with pytest.raises(GmlError, match="DTD"):
        parse_feature_collection(body)


# ----------------------------------------------------------------- features, props


def test_feature_members_plural_and_max_features() -> None:
    feats = [
        feature(f"<gml:Point>{coords(f'{i},{i}')}</gml:Point>", fid=f"l.{i}") for i in range(5)
    ]
    result = parse_feature_collection(collection(*feats, members=True), max_features=3)
    assert result.feature_count == 5
    assert [f["id"] for f in result.features] == ["l.0", "l.1", "l.2"]
    assert result.features[2]["geometry"]["coordinates"] == [2.0, 2.0]


def test_max_features_zero_still_counts() -> None:
    result = parse_feature_collection(collection(feature(), feature()), max_features=0)
    assert result.features == []
    assert result.feature_count == 2


def test_comments_ignored() -> None:
    body = collection(feature("", "<!-- WARNING: x --><ms:A>1</ms:A><!-- y -->"))
    assert parse_feature_collection(body).features[0]["properties"] == {"A": "1"}


def test_property_values_sanitized_and_capped() -> None:
    props = (
        "<ms:HTML>&lt;script&gt;alert(1)&lt;/script&gt;&lt;b&gt;bold&lt;/b&gt;</ms:HTML>"
        "<ms:LEAK>see /geodata/rgis/secret.shp on 10.1.2.3:9300 SearchPhaseExecutionException</ms:LEAK>"
        f"<ms:LONG>{'a' * 50}</ms:LONG>"
        "<ms:BLANK>   </ms:BLANK>"
        "<ms:EMPTY/>"
        "<ms:SPACED>  padded  </ms:SPACED>"
    )
    result = parse_feature_collection(collection(feature("", props)), max_value_chars=20)
    p = result.features[0]["properties"]
    assert "<" not in p["HTML"] and "bold" in p["HTML"]
    for marker in LEAK_MARKERS:
        assert marker not in p["LEAK"]
    assert "10.1.2.3" not in p["LEAK"]
    assert p["LONG"] == "a" * 19 + "…"
    assert p["BLANK"] is None
    assert p["EMPTY"] is None
    assert p["SPACED"] == "padded"
    assert result.warnings == [
        "2 property value(s) were truncated to 20 characters."
    ]  # LONG and LEAK


def test_duplicate_property_keeps_first_and_fid_sanitized() -> None:
    body = collection(feature("", "<ms:A>1</ms:A><ms:A>2</ms:A>", fid="x.10.0.0.1"))
    f = parse_feature_collection(body).features[0]
    assert f["properties"] == {"A": "1"}
    assert "10.0.0.1" not in f["id"]


def test_include_geometry_false() -> None:
    body = collection(feature(f"<gml:Point>{coords('bad')}</gml:Point>"))
    result = parse_feature_collection(body, include_geometry=False)
    f = result.features[0]
    assert f["geometry"] is None
    assert "bbox" not in f
    assert f["properties"] == {"NAME": "x"}  # geometry property still excluded
    assert result.warnings == []


def test_geometry_property_found_by_content_not_name() -> None:
    gml = f"<ms:the_geom><gml:Point>{coords('1,2')}</gml:Point></ms:the_geom>"
    body = collection(f"<ms:layer><ms:A>a</ms:A>{gml}</ms:layer>")
    f = parse_feature_collection(body).features[0]
    assert f["geometry"] == {"type": "Point", "coordinates": [1.0, 2.0]}
    assert f["properties"] == {"A": "a"}


# ------------------------------------------------------------------- geometry types


def test_point_and_precision_and_z_dropped() -> None:
    gml = f"<gml:Point>{coords('-106.123456789,35.987654321,1500')}</gml:Point>"
    assert geometry_of(gml) == {"type": "Point", "coordinates": [-106.123457, 35.987654]}
    assert geometry_of(gml, coord_precision=2)["coordinates"] == [-106.12, 35.99]


def test_linestring() -> None:
    gml = f"<gml:LineString>{coords('0,0 1,1 2,0')}</gml:LineString>"
    assert geometry_of(gml) == {
        "type": "LineString",
        "coordinates": [[0.0, 0.0], [1.0, 1.0], [2.0, 0.0]],
    }


def test_linear_ring_as_linestring() -> None:
    gml = f"<gml:LinearRing>{coords('0,0 1,0 1,1')}</gml:LinearRing>"
    assert geometry_of(gml) == {
        "type": "LineString",
        "coordinates": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
    }


def test_polygon_with_holes() -> None:
    geom = geometry_of(gml2_polygon(SQUARE, HOLE, "6,6 6,8 8,8 8,6 6,6"))
    assert geom["type"] == "Polygon"
    assert geom["coordinates"][0] == SQUARE_RING
    assert geom["coordinates"][1] == HOLE_RING
    assert len(geom["coordinates"]) == 3


def test_unclosed_ring_is_closed() -> None:
    geom = geometry_of(gml2_polygon("0,0 10,0 10,10 0,10"))
    assert geom["coordinates"][0] == SQUARE_RING


def test_box_becomes_polygon() -> None:
    gml = f"<gml:Box>{coords('10,10 0,0')}</gml:Box>"
    assert geometry_of(gml) == {"type": "Polygon", "coordinates": [SQUARE_RING]}


def test_multipoint_point_member_and_point_members() -> None:
    gml = (
        "<gml:MultiPoint>"
        f"<gml:pointMember><gml:Point>{coords('1,1')}</gml:Point></gml:pointMember>"
        f"<gml:pointMembers><gml:Point>{coords('2,2')}</gml:Point>"
        f"<gml:Point>{coords('3,3')}</gml:Point></gml:pointMembers>"
        "</gml:MultiPoint>"
    )
    assert geometry_of(gml) == {
        "type": "MultiPoint",
        "coordinates": [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0]],
    }


def test_multilinestring() -> None:
    gml = (
        "<gml:MultiLineString>"
        f"<gml:lineStringMember><gml:LineString>{coords('0,0 1,1')}</gml:LineString>"
        "</gml:lineStringMember>"
        f"<gml:lineStringMember><gml:LineString>{coords('2,2 3,3')}</gml:LineString>"
        "</gml:lineStringMember></gml:MultiLineString>"
    )
    assert geometry_of(gml) == {
        "type": "MultiLineString",
        "coordinates": [[[0.0, 0.0], [1.0, 1.0]], [[2.0, 2.0], [3.0, 3.0]]],
    }


def test_multipolygon() -> None:
    gml = (
        "<gml:MultiPolygon>"
        f"<gml:polygonMember>{gml2_polygon(SQUARE, HOLE)}</gml:polygonMember>"
        f"<gml:polygonMember>{gml2_polygon('20,20 30,20 30,30 20,20')}</gml:polygonMember>"
        "</gml:MultiPolygon>"
    )
    geom = geometry_of(gml)
    assert geom["type"] == "MultiPolygon"
    assert geom["coordinates"][0] == [SQUARE_RING, HOLE_RING]
    assert geom["coordinates"][1][0][0] == [20.0, 20.0]


def test_multigeometry_to_geometry_collection() -> None:
    gml = (
        "<gml:MultiGeometry>"
        f"<gml:geometryMember><gml:Point>{coords('1,2')}</gml:Point></gml:geometryMember>"
        f"<gml:geometryMember><gml:LineString>{coords('0,0 1,1')}</gml:LineString>"
        "</gml:geometryMember></gml:MultiGeometry>"
    )
    assert geometry_of(gml) == {
        "type": "GeometryCollection",
        "geometries": [
            {"type": "Point", "coordinates": [1.0, 2.0]},
            {"type": "LineString", "coordinates": [[0.0, 0.0], [1.0, 1.0]]},
        ],
    }


def test_mixed_multipoint_falls_back_to_collection() -> None:
    gml = (
        "<gml:MultiPoint>"
        f"<gml:pointMember><gml:Point>{coords('1,1')}</gml:Point></gml:pointMember>"
        f"<gml:pointMember><gml:LineString>{coords('0,0 1,1')}</gml:LineString>"
        "</gml:pointMember></gml:MultiPoint>"
    )
    assert geometry_of(gml)["type"] == "GeometryCollection"


# --------------------------------------------------------------------- GML 3 forms


def test_gml3_pos_and_poslist_polygon_exterior_interior() -> None:
    gml = (
        "<gml:Polygon><gml:exterior><gml:LinearRing>"
        "<gml:posList>0 0 10 0 10 10 0 10 0 0</gml:posList></gml:LinearRing></gml:exterior>"
        "<gml:interior><gml:LinearRing>"
        "<gml:pos>2 2</gml:pos><gml:pos>2 4</gml:pos><gml:pos>4 4</gml:pos><gml:pos>4 2</gml:pos>"
        "</gml:LinearRing></gml:interior></gml:Polygon>"
    )
    assert geometry_of(gml) == {"type": "Polygon", "coordinates": [SQUARE_RING, HOLE_RING]}


def test_poslist_srs_dimension_three() -> None:
    gml = '<gml:LineString><gml:posList srsDimension="3">0 0 5 1 1 6</gml:posList></gml:LineString>'
    assert geometry_of(gml)["coordinates"] == [[0.0, 0.0], [1.0, 1.0]]
    on_geometry = (
        '<gml:LineString srsDimension="3"><gml:posList>0 0 5 1 1 6</gml:posList></gml:LineString>'
    )
    assert geometry_of(on_geometry)["coordinates"] == [[0.0, 0.0], [1.0, 1.0]]


def test_gml3_point_pos() -> None:
    assert geometry_of("<gml:Point><gml:pos>-106.5 35.1</gml:pos></gml:Point>") == {
        "type": "Point",
        "coordinates": [-106.5, 35.1],
    }


def test_gml3_multicurve_and_curve_segments() -> None:
    gml = (
        "<gml:MultiCurve>"
        "<gml:curveMember><gml:LineString><gml:posList>0 0 1 1</gml:posList></gml:LineString>"
        "</gml:curveMember>"
        "<gml:curveMember><gml:Curve><gml:segments>"
        "<gml:LineStringSegment><gml:posList>2 2 3 3</gml:posList></gml:LineStringSegment>"
        "<gml:LineStringSegment><gml:posList>3 3 4 4</gml:posList></gml:LineStringSegment>"
        "</gml:segments></gml:Curve></gml:curveMember></gml:MultiCurve>"
    )
    assert geometry_of(gml) == {
        "type": "MultiLineString",
        "coordinates": [[[0.0, 0.0], [1.0, 1.0]], [[2.0, 2.0], [3.0, 3.0], [4.0, 4.0]]],
    }


def test_gml3_multisurface_with_surface_patches() -> None:
    patch = (
        "<gml:PolygonPatch><gml:exterior><gml:LinearRing>"
        "<gml:posList>{}</gml:posList></gml:LinearRing></gml:exterior></gml:PolygonPatch>"
    )
    sq = "0 0 10 0 10 10 0 10 0 0"
    gml = (
        "<gml:MultiSurface>"
        f"<gml:surfaceMember><gml:Polygon><gml:exterior><gml:LinearRing><gml:posList>{sq}"
        "</gml:posList></gml:LinearRing></gml:exterior></gml:Polygon></gml:surfaceMember>"
        "<gml:surfaceMember><gml:Surface><gml:patches>"
        + patch.format(sq)
        + patch.format(sq)
        + "</gml:patches></gml:Surface></gml:surfaceMember></gml:MultiSurface>"
    )
    geom = geometry_of(gml)
    assert geom["type"] == "MultiPolygon"
    assert geom["coordinates"] == [[SQUARE_RING]] * 3


def test_gml3_single_patch_surface_and_ring_curve_members() -> None:
    gml = (
        "<gml:Surface><gml:patches><gml:PolygonPatch><gml:exterior><gml:Ring>"
        "<gml:curveMember><gml:LineString><gml:posList>0 0 10 0 10 10</gml:posList>"
        "</gml:LineString></gml:curveMember>"
        "<gml:curveMember><gml:LineString><gml:posList>10 10 0 10 0 0</gml:posList>"
        "</gml:LineString></gml:curveMember>"
        "</gml:Ring></gml:exterior></gml:PolygonPatch></gml:patches></gml:Surface>"
    )
    assert geometry_of(gml) == {"type": "Polygon", "coordinates": [SQUARE_RING]}


def test_gml3_envelope_geometry() -> None:
    gml = (
        "<gml:Envelope><gml:lowerCorner>0 0</gml:lowerCorner>"
        "<gml:upperCorner>10 10</gml:upperCorner></gml:Envelope>"
    )
    assert geometry_of(gml) == {"type": "Polygon", "coordinates": [SQUARE_RING]}


def test_unsupported_geometry_warns_once() -> None:
    solid = "<gml:Solid><gml:exterior/></gml:Solid>"
    arc = (
        "<gml:Curve><gml:segments><gml:Arc><gml:posList>0 0 1 1 2 0</gml:posList></gml:Arc>"
        "</gml:segments></gml:Curve>"
    )
    result = parse_feature_collection(collection(feature(solid), feature(solid), feature(arc)))
    assert all(f["geometry"] is None for f in result.features)
    assert result.features[0]["properties"] == {"NAME": "x"}
    assert result.warnings == [
        "3 feature(s) had unsupported GML geometry (Arc, Solid); their geometry is null."
    ]


# --------------------------------------------------------------- coordinate variants


def test_coordinates_cs_ts_decimal_variants() -> None:
    gml = f"<gml:LineString>{coords('1,5;2 2,5;3', cs=';', ts=' ', decimal=',')}</gml:LineString>"
    assert geometry_of(gml)["coordinates"] == [[1.5, 2.0], [2.5, 3.0]]
    gml = f"<gml:LineString>{coords('1 2;3 4', cs=' ', ts=';')}</gml:LineString>"
    assert geometry_of(gml)["coordinates"] == [[1.0, 2.0], [3.0, 4.0]]
    gml = f"<gml:LineString>{coords('1:2|3:4|', cs=':', ts='|')}</gml:LineString>"
    assert geometry_of(gml)["coordinates"] == [[1.0, 2.0], [3.0, 4.0]]


def test_coordinates_whitespace_tolerance() -> None:
    messy = "\n  1, 2\n\t3 ,4  "
    gml = f"<gml:LineString>{coords(messy)}</gml:LineString>"
    assert geometry_of(gml)["coordinates"] == [[1.0, 2.0], [3.0, 4.0]]


def test_gml2_coord_elements() -> None:
    gml = (
        "<gml:LineString><gml:coord><gml:X>1</gml:X><gml:Y>2</gml:Y></gml:coord>"
        "<gml:coord><gml:X>3</gml:X><gml:Y>4</gml:Y><gml:Z>9</gml:Z></gml:coord></gml:LineString>"
    )
    assert geometry_of(gml)["coordinates"] == [[1.0, 2.0], [3.0, 4.0]]


@pytest.mark.parametrize(
    "gml",
    [
        f"<gml:Point>{coords('abc,def')}</gml:Point>",
        f"<gml:Point>{coords('1')}</gml:Point>",
        f"<gml:Point>{coords('1,2,3,4')}</gml:Point>",
        f"<gml:Point>{coords('nan,1')}</gml:Point>",
        f"<gml:Point>{coords('1,2 3,4')}</gml:Point>",
        "<gml:Point></gml:Point>",
        f"<gml:LineString>{coords('1,2')}</gml:LineString>",
        gml2_polygon("0,0 1,1"),
        "<gml:Polygon><gml:innerBoundaryIs/></gml:Polygon>",
        f"<gml:Point>{coords('1,2', cs=',', decimal=',')}</gml:Point>",
        f"<gml:Point>{coords('1 2', cs=' ', ts=' ')}</gml:Point>",
        "<gml:LineString><gml:posList>0 0 1</gml:posList></gml:LineString>",
        '<gml:LineString><gml:posList srsDimension="7">0 0</gml:posList></gml:LineString>',
        '<gml:LineString srsDimension="x"><gml:posList>0 0 1 1</gml:posList></gml:LineString>',
        "<gml:Point><gml:pos>1</gml:pos></gml:Point>",
        "<gml:LineString><gml:coord><gml:X>1</gml:X></gml:coord></gml:LineString>",
        "<gml:Box>" + coords("1,1") + "</gml:Box>",
        "<gml:Curve/>",
        "<gml:Surface/>",
        "<gml:Surface><gml:patches/></gml:Surface>",
    ],
)
def test_malformed_geometry_nulls_one_feature(gml: str) -> None:
    good = feature(f"<gml:Point>{coords('1,2')}</gml:Point>")
    result = parse_feature_collection(collection(feature(gml), good, feature(gml)))
    assert result.features[0]["geometry"] is None
    assert result.features[2]["geometry"] is None
    assert result.features[0]["properties"] == {"NAME": "x"}
    assert result.features[1]["geometry"] == {"type": "Point", "coordinates": [1.0, 2.0]}
    assert result.warnings == ["2 feature(s) had malformed coordinates; their geometry is null."]


def test_deeply_nested_multigeometry_is_malformed_not_crash() -> None:
    inner = f"<gml:Point>{coords('1,2')}</gml:Point>"
    for _ in range(30):
        inner = f"<gml:MultiGeometry><gml:geometryMember>{inner}</gml:geometryMember></gml:MultiGeometry>"
    result = parse_feature_collection(collection(feature(inner)))
    assert result.features[0]["geometry"] is None
    assert len(result.warnings) == 1


# ------------------------------------------------------------------- max_vertices


def test_max_vertices_replaces_geometry_with_bbox() -> None:
    line = " ".join(f"{i}.1234567,{i * 2}" for i in range(20))
    big = feature(f"<gml:LineString>{coords(line)}</gml:LineString>", fid="big")
    small = feature(f"<gml:LineString>{coords('0,0 1,1')}</gml:LineString>", fid="small")
    big2 = feature(gml2_polygon(SQUARE, HOLE), fid="big2")  # 10 vertices
    result = parse_feature_collection(collection(big, small, big2), max_vertices=5)
    first, second, third = result.features
    assert first["geometry"] is None
    assert first["bbox"] == [0.123457, 0.0, 19.123457, 38.0]
    assert second["geometry"]["type"] == "LineString"
    assert "bbox" not in second
    assert third["geometry"] is None
    assert third["bbox"] == [0.0, 0.0, 10.0, 10.0]
    assert result.geometries_omitted == 2
    assert len(result.warnings) == 1
    assert "2 feature geometries exceeded 5 vertices" in result.warnings[0]


def test_max_vertices_counts_across_collection_members() -> None:
    gml = (
        "<gml:MultiGeometry>"
        f"<gml:geometryMember><gml:Point>{coords('1,2')}</gml:Point></gml:geometryMember>"
        f"<gml:geometryMember><gml:LineString>{coords('0,0 5,5')}</gml:LineString>"
        "</gml:geometryMember></gml:MultiGeometry>"
    )
    result = parse_feature_collection(collection(feature(gml)), max_vertices=2)
    f = result.features[0]
    assert f["geometry"] is None
    assert f["bbox"] == [0.0, 0.0, 5.0, 5.0]
    assert result.warnings[0].startswith("1 feature geometry exceeded 2 vertices")
    ok = parse_feature_collection(collection(feature(gml)), max_vertices=3)
    assert ok.features[0]["geometry"]["type"] == "GeometryCollection"


# ------------------------------------------------------------- review: adversarial


def test_lone_surrogate_in_decoded_str_is_gml_error_not_crash() -> None:
    # A body decoded with errors="surrogateescape" can hold lone surrogates.
    with pytest.raises(GmlError):
        parse_feature_collection(collection(feature("", "<ms:A>\udcff</ms:A>")))


def test_property_names_colliding_after_sanitize_keep_both_values() -> None:
    props = "<ms:StdError>1.5</ms:StdError><ms:RmsError>2.5</ms:RmsError><ms:A>a</ms:A>"
    p = parse_feature_collection(collection(feature("", props))).features[0]["properties"]
    assert len(p) == 3
    assert sorted(v for v in p.values() if v is not None) == ["1.5", "2.5", "a"]
    for key in p:
        assert "Error" not in key or key.startswith("<")


def test_huge_property_value_is_bounded_in_time_and_capped() -> None:
    import time

    hostile = '{"query" ' * 120_000  # ~1 MB; sanitize's DSL pattern is quadratic on this
    body = collection(feature("", f"<ms:BIG>{hostile}</ms:BIG><ms:A>a</ms:A>"))
    start = time.perf_counter()
    result = parse_feature_collection(body)
    assert time.perf_counter() - start < 2.0
    p = result.features[0]["properties"]
    assert len(p["BIG"]) <= 500
    assert p["BIG"].endswith("…")
    assert p["A"] == "a"
    assert result.warnings == ["1 property value(s) were truncated to 500 characters."]


def test_huge_value_cut_never_leaves_partial_leak() -> None:
    # Whitespace collapse shrinks the text, so the raw cut point could reach the output;
    # a cut inside an internal address must not leave a fragment of it.
    # max_value_chars=600 cuts the raw text at 4800 characters: inside "10.120.33.44".
    tags = "&lt;br&gt;" * 1199  # 4796 characters once unescaped, all removed by sanitize
    raw = "x" + tags + "10.120.33.44 /geodata/rgis/a.shp " * 2000
    body = collection(feature("", f"<ms:V>{raw}</ms:V>"))
    value = parse_feature_collection(body, max_value_chars=600).features[0]["properties"]["V"]
    assert value == "x…"
    assert "10." not in value and "/geodata/" not in value


def test_huge_exception_text_is_bounded_in_time() -> None:
    import time

    body = (
        "<ServiceExceptionReport><ServiceException>"
        + '{"query" ' * 120_000
        + "</ServiceException></ServiceExceptionReport>"
    )
    start = time.perf_counter()
    with pytest.raises(GmlError) as info:
        parse_feature_collection(body)
    assert time.perf_counter() - start < 2.0
    assert len(str(info.value)) <= len("OGC exception: ") + 300


def test_exception_code_attribute_is_sanitized() -> None:
    body = (
        '<ServiceExceptionReport><ServiceException code="/geodata/a/b.map 10.0.0.9:9300">'
        "x</ServiceException></ServiceExceptionReport>"
    )
    with pytest.raises(GmlError) as info:
        parse_feature_collection(body)
    msg = str(info.value)
    for marker in LEAK_MARKERS:
        assert marker not in msg
    assert "10.0.0.9" not in msg


def test_single_geometry_omitted_warning_is_singular() -> None:
    line = coords("0,0 1,1 2,2")
    result = parse_feature_collection(
        collection(feature(f"<gml:LineString>{line}</gml:LineString>")), max_vertices=2
    )
    assert result.warnings == [
        "1 feature geometry exceeded 2 vertices and was replaced by a bbox; "
        "narrow the area or use a WMS map."
    ]


def test_collection_box_with_one_corner_is_not_a_bbox() -> None:
    bounded = "<gml:boundedBy><gml:Box>" + coords("1,2") + "</gml:Box></gml:boundedBy>"
    assert parse_feature_collection(collection(bounded=bounded)).bbox is None


def test_omitted_geometry_bbox_and_outputs_are_plain_json() -> None:
    import json

    gml = gml2_polygon(SQUARE, HOLE)
    result = parse_feature_collection(collection(feature(gml), feature(gml)), max_vertices=3)
    text = json.dumps([f for f in result.features], allow_nan=False)
    assert '"bbox": [0.0, 0.0, 10.0, 10.0]' in text
    assert all(f["geometry"] is None for f in result.features)


def test_geometry_children_are_not_aliased_between_features() -> None:
    gml = f"<gml:Polygon><gml:outerBoundaryIs><gml:LinearRing>{coords('0,0 1,0 1,1')}"
    gml += "</gml:LinearRing></gml:outerBoundaryIs></gml:Polygon>"
    geom = geometry_of(gml)
    ring = geom["coordinates"][0]
    assert ring[0] == ring[-1] and ring[0] is not ring[-1]
