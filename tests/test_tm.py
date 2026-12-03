"""Tests for the pure-Python Transverse Mercator (rgis_mcp.places.tm, DESIGN.md D16)."""

from __future__ import annotations

import math

import pytest

from rgis_mcp.places import tm
from rgis_mcp.places.tm import (
    GEOGRAPHIC,
    SUPPORTED,
    CrsError,
    bbox_to_wgs84,
    describe_supported,
    forward,
    inverse,
    is_nad27,
)

FT = 1200.0 / 3937.0
NM_LONS = [-109.1 + i * (6.1 / 10) for i in range(11)]
NM_LATS = [31.3 + i * (5.8 / 10) for i in range(11)]
SP_METRE = {32112: 2257, 32113: 2258, 32114: 2259}


# ---------------------------------------------------------------- independent references


def _meridian_arc_numeric(a: float, f: float, phi0: float, phi1: float, steps: int = 2000) -> float:
    """Meridian arc from phi0 to phi1 (radians) by Simpson's rule on M(phi)."""
    e2 = f * (2 - f)

    def m(phi: float) -> float:
        return a * (1 - e2) / math.pow(1 - e2 * math.sin(phi) ** 2, 1.5)

    h = (phi1 - phi0) / steps
    total = m(phi0) + m(phi1)
    for i in range(1, steps):
        total += (4 if i % 2 else 2) * m(phi0 + i * h)
    return total * h / 3


def _snyder_forward(p: tm.TmParams, lon: float, lat: float) -> tuple[float, float]:
    """Textbook TM series (Snyder 1987, USGS PP 1395, eqs. 3-21, 8-9, 8-10), metres."""
    a, f, k0 = p.a, p.f, p.k0
    e2 = f * (2 - f)
    e4, e6 = e2 * e2, e2 * e2 * e2
    ep2 = e2 / (1 - e2)

    def arc(phi: float) -> float:
        return a * (
            (1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * phi
            - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * math.sin(2 * phi)
            + (15 * e4 / 256 + 45 * e6 / 1024) * math.sin(4 * phi)
            - (35 * e6 / 3072) * math.sin(6 * phi)
        )

    phi = math.radians(lat)
    big_n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    t = math.tan(phi) ** 2
    c = ep2 * math.cos(phi) ** 2
    aa = math.radians(lon - p.lon0_deg) * math.cos(phi)
    x = (
        k0
        * big_n
        * (aa + (1 - t + c) * aa**3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * aa**5 / 120)
    )
    y = k0 * (
        arc(phi)
        - arc(math.radians(p.lat0_deg))
        + big_n
        * math.tan(phi)
        * (
            aa**2 / 2
            + (5 - t + 9 * c + 4 * c * c) * aa**4 / 24
            + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * aa**6 / 720
        )
    )
    return p.false_easting_m + x, p.false_northing_m + y


# --------------------------------------------------------------------------- parameters


def test_supported_codes_exact() -> None:
    assert set(SUPPORTED) == {
        26912, 26913, 26914, 32612, 32613, 32614,
        32112, 32113, 32114, 2257, 2258, 2259,
    }  # fmt: skip
    assert set(GEOGRAPHIC) == {4326, 4269}
    for code in (26912, 26913, 26914, 32612, 32613, 32614):
        p = SUPPORTED[code]
        assert (p.lat0_deg, p.k0, p.false_easting_m, p.false_northing_m, p.unit_m) == (
            0.0, 0.9996, 500000.0, 0.0, 1.0,
        )  # fmt: skip
        assert p.a == 6378137.0
    assert SUPPORTED[26913].lon0_deg == -105.0
    assert SUPPORTED[26912].lon0_deg == -111.0
    assert SUPPORTED[32614].lon0_deg == -99.0
    assert 1 / SUPPORTED[26913].f == pytest.approx(298.257222101, abs=1e-9)
    assert 1 / SUPPORTED[32613].f == pytest.approx(298.257223563, abs=1e-9)
    assert SUPPORTED[32112].lon0_deg == pytest.approx(-104 - 20 / 60)
    assert SUPPORTED[32113].lon0_deg == -106.25
    assert SUPPORTED[32114].lon0_deg == pytest.approx(-107 - 50 / 60)
    assert SUPPORTED[32112].k0 == pytest.approx(1 - 1 / 11000, abs=1e-9)
    assert SUPPORTED[32114].k0 == pytest.approx(1 - 1 / 12000, abs=1e-9)
    for m_code, ft_code in SP_METRE.items():
        pm, pf = SUPPORTED[m_code], SUPPORTED[ft_code]
        assert pf.unit_m == FT
        assert (pm.lat0_deg, pm.lon0_deg, pm.k0) == (pf.lat0_deg, pf.lon0_deg, pf.k0)
        assert pf.false_easting_m == pytest.approx(pm.false_easting_m, abs=1e-3)


# --------------------------------------------------------------------------- round trip


@pytest.mark.parametrize("code", sorted(SUPPORTED))
def test_round_trip_grid_over_new_mexico(code: int) -> None:
    unit = SUPPORTED[code].unit_m
    for lon in NM_LONS:
        for lat in NM_LATS:
            x, y = forward(code, lon, lat)
            lon2, lat2 = inverse(code, x, y)
            assert abs(lon2 - lon) < 1e-9
            assert abs(lat2 - lat) < 1e-9
            x2, y2 = forward(code, lon2, lat2)
            assert abs(x2 - x) * unit < 1e-3
            assert abs(y2 - y) * unit < 1e-3


# ------------------------------------------------------------------------------ origins


@pytest.mark.parametrize("code", [32112, 32113, 32114, 2257, 2258, 2259])
def test_state_plane_origin(code: int) -> None:
    p = SUPPORTED[code]
    x, y = forward(code, p.lon0_deg, 31.0)
    assert abs(x * p.unit_m - p.false_easting_m) < 1e-3
    assert abs(y * p.unit_m) < 1e-3
    expected_fe_ft = {2257: 541337.5, 2258: 1640416.667, 2259: 2723091.667}
    if code in expected_fe_ft:
        assert abs(x - expected_fe_ft[code]) < 1e-3 / FT


@pytest.mark.parametrize("code", [26912, 26913, 26914, 32612, 32613, 32614])
def test_utm_origin(code: int) -> None:
    x, y = forward(code, SUPPORTED[code].lon0_deg, 0.0)
    assert abs(x - 500000.0) < 1e-3
    assert abs(y) < 1e-3


@pytest.mark.parametrize("code", sorted(SUPPORTED))
def test_k0_along_central_meridian(code: int) -> None:
    p = SUPPORTED[code]
    for lat in (p.lat0_deg + 1.0, 35.0, 37.0):
        x, y = forward(code, p.lon0_deg, lat)
        arc = _meridian_arc_numeric(p.a, p.f, math.radians(p.lat0_deg), math.radians(lat))
        assert abs(y * p.unit_m - (p.false_northing_m + p.k0 * arc)) < 1e-4
        assert abs(x * p.unit_m - p.false_easting_m) < 1e-6


# ------------------------------------------------------------------- known/independent


def test_wgs84_utm13_known_value() -> None:
    # lon -106, lat 35 in WGS 84 / UTM 13N: E 408746.7 m, N 3873499.9 m (1 degree west of
    # the central meridian, so E ~ 500000 - 111.3 km * cos 35; N ~ k0 * meridian arc).
    x, y = forward(32613, -106.0, 35.0)
    assert round(x, 1) == 408746.7
    assert round(y, 1) == 3873499.9
    sx, sy = _snyder_forward(SUPPORTED[32613], -106.0, 35.0)
    assert abs(x - sx) < 0.01
    assert abs(y - sy) < 0.01


@pytest.mark.parametrize("code", sorted(SUPPORTED))
def test_matches_textbook_series_near_central_meridian(code: int) -> None:
    p = SUPPORTED[code]
    for dlon in (-1.5, -0.7, 0.0, 0.4, 1.5):
        for lat in (31.5, 33.3, 35.0, 36.9):
            x, y = forward(code, p.lon0_deg + dlon, lat)
            sx, sy = _snyder_forward(p, p.lon0_deg + dlon, lat)
            assert abs(x * p.unit_m - sx) < 0.01
            assert abs(y * p.unit_m - sy) < 0.01


def test_feet_zones_are_metre_zones_scaled() -> None:
    for m_code, ft_code in SP_METRE.items():
        for lon in NM_LONS[::3]:
            for lat in NM_LATS[::3]:
                xm, ym = forward(m_code, lon, lat)
                xf, yf = forward(ft_code, lon, lat)
                assert abs(xf - xm * 3937 / 1200) * FT < 1e-3
                assert abs(yf - ym * 3937 / 1200) * FT < 1e-3


def test_nad83_and_wgs84_utm_differ_only_by_ellipsoid() -> None:
    x1, y1 = forward(26913, -106.0, 35.0)
    x2, y2 = forward(32613, -106.0, 35.0)
    assert abs(x1 - x2) < 1e-3
    assert abs(y1 - y2) < 1e-3


# ------------------------------------------------------------------------ bbox_to_wgs84


def test_bbox_central_zone_around_albuquerque() -> None:
    pts = [(-106.75, 34.95), (-106.5, 35.2), (-106.62, 35.08), (-106.75, 35.2), (-106.5, 34.95)]
    proj = [forward(32113, lon, lat) for lon, lat in pts]
    xs = [p[0] for p in proj]
    ys = [p[1] for p in proj]
    box = (min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10)
    w, s, e, n = bbox_to_wgs84(32113, box)
    for lon, lat in pts:
        assert w <= lon <= e
        assert s <= lat <= n
    assert -106.8 < w < -106.75 and -106.5 < e < -106.45
    assert 34.9 < s < 34.95 and 35.2 < n < 35.25
    for v in (w, s, e, n):
        assert round(v, 7) == v
    # The same box in feet gives the same answer.
    box_ft = tuple(v * 3937 / 1200 for v in box)
    w2, s2, e2, n2 = bbox_to_wgs84(2258, (box_ft[0], box_ft[1], box_ft[2], box_ft[3]))
    assert max(abs(w - w2), abs(s - s2), abs(e - e2), abs(n - n2)) < 2e-7


def test_bbox_encloses_curved_edges() -> None:
    # A wide UTM box: the north edge bows, so densified sampling must reach past corners.
    box = (300000.0, 3500000.0, 700000.0, 4000000.0)
    w, s, e, n = bbox_to_wgs84(26913, box, densify=16)
    for i in range(33):
        x = 300000.0 + 400000.0 * i / 32
        for y in (3500000.0, 4000000.0):
            lon, lat = inverse(26913, x, y)
            assert w <= lon <= e and s - 1e-6 <= lat <= n + 1e-6
    assert bbox_to_wgs84(26913, box, densify=1)[3] <= n


def test_geographic_pass_through() -> None:
    box = (-106.8, 34.9, -106.4, 35.3)
    assert bbox_to_wgs84(4326, box) == box
    assert bbox_to_wgs84(4269, box) == box
    with pytest.raises(CrsError):
        bbox_to_wgs84(4326, (-106.4, 34.9, -106.8, 35.3))
    with pytest.raises(CrsError):
        bbox_to_wgs84(4326, (-190.0, 34.9, -106.8, 35.3))
    with pytest.raises(CrsError):
        bbox_to_wgs84(4326, (-106.8, 34.9, -106.4, 95.0))


def test_nad27_refused_with_explanation() -> None:
    for code in (4267, 26713, 26701, 26722, 32012, 32013, 32014):
        assert is_nad27(code)
        with pytest.raises(CrsError) as err:
            bbox_to_wgs84(code, (400000.0, 3800000.0, 410000.0, 3810000.0))
        msg = str(err.value)
        assert "NAD27" in msg and "NADCON" in msg and "NAD83" in msg
        with pytest.raises(CrsError, match="NAD27"):
            forward(code, -106.0, 35.0)
    for code in (4326, 4269, 26913, 32113, 2258, 26723, 26700):
        assert not is_nad27(code)


def test_unknown_code_lists_supported() -> None:
    with pytest.raises(CrsError) as err:
        bbox_to_wgs84(3857, (0.0, 0.0, 1000.0, 1000.0))
    msg = str(err.value)
    assert "3857" in msg and "EPSG:32113" in msg and "EPSG:4326" in msg
    with pytest.raises(CrsError, match="not supported"):
        inverse(2903, 500000.0, 400000.0)


def test_invalid_rectangles() -> None:
    for box in (
        (410000.0, 3800000.0, 400000.0, 3810000.0),
        (400000.0, 3810000.0, 410000.0, 3800000.0),
        (400000.0, 3800000.0, 400000.0, 3810000.0),
        (400000.0, math.nan, 410000.0, 3810000.0),
        (400000.0, 3800000.0, math.inf, 3810000.0),
    ):
        with pytest.raises(CrsError):
            bbox_to_wgs84(26913, box)
    with pytest.raises(CrsError, match="degrees"):
        bbox_to_wgs84(26913, (-106.8, 34.9, -106.4, 35.3))
    with pytest.raises(CrsError):
        bbox_to_wgs84(26913, (400000.0, 3800000.0, 410000.0, 3810000.0), densify=0)


def test_out_of_domain_coordinates() -> None:
    with pytest.raises(CrsError):
        bbox_to_wgs84(26913, (5e8, 3800000.0, 6e8, 3810000.0))
    with pytest.raises(CrsError):
        inverse(26913, 500000.0, 1e9)
    with pytest.raises(CrsError):
        forward(26913, -106.0, 90.0)
    with pytest.raises(CrsError):
        forward(26913, 0.0, 35.0)
    with pytest.raises(CrsError):
        forward(26913, math.nan, 35.0)
    with pytest.raises(CrsError):
        inverse(26913, math.inf, 0.0)


def test_describe_supported_one_line() -> None:
    text = describe_supported()
    assert "\n" not in text
    for code in (*SUPPORTED, *GEOGRAPHIC):
        assert f"EPSG:{code}" in text
    assert issubclass(CrsError, ValueError)


def test_bbox_wrong_shape() -> None:
    with pytest.raises(CrsError, match="four numbers"):
        bbox_to_wgs84(26913, (1.0, 2.0, 3.0))  # type: ignore[arg-type]


# ------------------------------------------------------------------ review: adversarial


@pytest.mark.parametrize(
    ("code", "box"),
    [
        # The central meridian (x = FE) falls between samples: densify 8 over 250 km
        # samples x = 400000, 431250, ..., 493750, 525000, never 500000.
        (32113, (400000.0, 3800000.0, 650000.0, 4000000.0)),
        (26913, (400000.0, 3800000.0, 650000.0, 4100000.0)),
        (2258, (1312336.0, 12467192.0, 2132546.0, 13123360.0)),
        # Northern-zone box reaching south of the equator: the south edge bows too.
        (26913, (300000.0, -500000.0, 650000.0, 100000.0)),
    ],
)
def test_bbox_encloses_central_meridian_extremum(
    code: int, box: tuple[float, float, float, float]
) -> None:
    # In TM the latitude along a line of constant northing peaks on the central meridian
    # (in the north; troughs in the south), so the box must reach that point even when
    # no regular sample lands on it.
    w, s, e, n = bbox_to_wgs84(code, box)
    cm_x = SUPPORTED[code].false_easting_m / SUPPORTED[code].unit_m
    for y in (box[1], box[3]):
        lon, lat = inverse(code, cm_x, y)
        assert w <= lon <= e
        assert s <= lat <= n
    # Dense brute-force check along all four edges.
    xmin, ymin, xmax, ymax = box
    for i in range(401):
        t = i / 400
        for px, py in (
            (xmin + (xmax - xmin) * t, ymin),
            (xmin + (xmax - xmin) * t, ymax),
            (xmin, ymin + (ymax - ymin) * t),
            (xmax, ymin + (ymax - ymin) * t),
        ):
            lon, lat = inverse(code, px, py)
            assert w <= lon <= e and s <= lat <= n


def test_bbox_refuses_antimeridian_wrap() -> None:
    # UTM 12N (lon0 -111) with an easting ~11,900 km west of the central meridian: the
    # unwrapped longitude goes below -180. Wrapping it gives a nonsense box spanning
    # almost every longitude; the spec says to raise instead.
    with pytest.raises(CrsError, match=r"\[-180, 180\]"):
        bbox_to_wgs84(26912, (-1.15e7, 3500000.0, 400000.0, 3600000.0))


@pytest.mark.parametrize("bad", [None, 5, "abcd", (1.0, 2.0, 3.0, 4.0, 5.0), (True, 1, 2, 3)])
def test_bbox_hostile_shapes_raise_crs_error(bad: object) -> None:
    with pytest.raises(CrsError):
        bbox_to_wgs84(26913, bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("densify", [2.5, "3", True, -1, 1001, None])
def test_bbox_hostile_densify_raises_crs_error(densify: object) -> None:
    with pytest.raises(CrsError, match="densify"):
        bbox_to_wgs84(
            26913,
            (400000.0, 3800000.0, 410000.0, 3810000.0),
            densify=densify,  # type: ignore[arg-type]
        )


def test_bbox_accepts_list_and_int_values() -> None:
    a = bbox_to_wgs84(26913, (400000, 3800000, 410000, 3810000))
    b = bbox_to_wgs84(26913, [400000.0, 3800000.0, 410000.0, 3810000.0])  # type: ignore[arg-type]
    assert a == b
    assert all(isinstance(v, float) for v in a)
    assert bbox_to_wgs84(4326, (-107, 34, -106, 35)) == (-107.0, 34.0, -106.0, 35.0)


def test_bbox_result_is_well_ordered_and_rounded_outward() -> None:
    for code in sorted(SUPPORTED):
        p = SUPPORTED[code]
        cx = p.false_easting_m / p.unit_m
        cy = forward(code, p.lon0_deg, 34.0)[1]
        half = 20000.0 / p.unit_m
        box = (cx - half * 1.3, cy - half, cx + half * 0.7, cy + half)
        w, s, e, n = bbox_to_wgs84(code, box, densify=3)
        assert w < e and s < n
        for v in (w, s, e, n):
            assert round(v, 7) == v
        for px in (box[0], box[2]):
            for py in (box[1], box[3]):
                lon, lat = inverse(code, px, py)
                assert w <= lon <= e and s <= lat <= n


def test_forward_inverse_far_from_central_meridian_do_not_crash() -> None:
    # Near the 90-degree limit the series is meaningless but must not raise anything
    # other than CrsError (and must not overflow).
    for dlon in (89.0, 89.999999, -89.999999):
        x, y = forward(26913, -105.0 + dlon, 0.0)
        assert math.isfinite(x) and math.isfinite(y)
    for args in ((26913, -105.0 + 90.0, 0.0), (26913, -105.0, -90.0), (26913, -105.0, 1e300)):
        with pytest.raises(CrsError):
            forward(*args)
    for x, y in ((1e308, 1e308), (-1e308, 0.0), (500000.0, -1e308), (2.4e7, 0.0)):
        with pytest.raises(CrsError):
            inverse(26913, x, y)


def test_known_utm_values_wgs84_vs_nad83_and_feet() -> None:
    # The Albuquerque area in NM Central (m) and (ftUS) agree to the survey-foot factor,
    # and the ftUS origin is exactly the EPSG literal false easting.
    xm, ym = forward(32113, -106.25, 35.0)
    xf, yf = forward(2258, -106.25, 35.0)
    assert abs(xm - 500000.0) < 1e-6
    assert abs(xf - 1640416.667) < 1e-6
    assert abs(yf * FT - ym) < 1e-6


def test_bbox_huge_int_and_one_shot_iterable() -> None:
    # A Python int too large for a float must not leak OverflowError.
    with pytest.raises(CrsError):
        bbox_to_wgs84(26913, (10**400, 3800000, 410000, 3810000))
    # A one-shot iterable is read once, not twice.
    gen = iter([400000.0, 3800000.0, 410000.0, 3810000.0])
    assert bbox_to_wgs84(26913, gen) == bbox_to_wgs84(  # type: ignore[arg-type]
        26913, (400000.0, 3800000.0, 410000.0, 3810000.0)
    )
