"""Pure-Python Transverse Mercator for the New Mexico projected CRSs (DESIGN.md D16).

Agents may give a box in UTM (NAD83 or WGS 84, zones 12N-14N) or in NAD83 New Mexico
State Plane (metres or US survey feet). :func:`bbox_to_wgs84` turns it into the WGS84
lon/lat box that GSToRE search ``box`` takes (only 4326 is ever sent upstream, D16).

The projection is the Krüger series to sixth order in the third flattening ``n``
(C. F. F. Karney, "Transverse Mercator with an accuracy of a few nanometers",
J. Geodesy 85 (2011) 475-485, eqs. 7, 9, 11, 35-36). Within 4 degrees of the central
meridian the series is accurate to well under a millimetre. A non-zero latitude of
origin is handled by subtracting ``k0 * A * xi(lat0)``, the scaled rectifying latitude
of ``lat0`` (equal to ``k0`` times the meridian arc from the equator to ``lat0``).

Datums: NAD83 and WGS 84 are treated as the same datum (they differ by about a metre in
New Mexico, far below the precision a search box needs); only the ellipsoid differs
(GRS80 vs WGS 84, a sub-millimetre effect). NAD27 is refused: converting it correctly
needs the NADCON datum-shift grids, which rgis-mcp does not ship.

Stdlib ``math`` only; no pyproj, GDAL or numpy.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from rgis_mcp.catalog.records import Bbox

__all__ = [
    "GEOGRAPHIC",
    "GRS80_A",
    "GRS80_F",
    "SUPPORTED",
    "US_SURVEY_FOOT_M",
    "WGS84_A",
    "WGS84_F",
    "CrsError",
    "TmParams",
    "bbox_to_wgs84",
    "describe_supported",
    "forward",
    "inverse",
    "is_nad27",
]


class CrsError(ValueError):
    """An unsupported or refused CRS, or coordinates it cannot convert.

    The message says what to do instead; it is safe to show to an agent.
    """


#: One US survey foot in metres (exactly 1200/3937 m).
US_SURVEY_FOOT_M = 1200.0 / 3937.0

#: GRS 1980 (EPSG:7019): a = 6378137 m, 1/f = 298.257222101.
GRS80_A = 6378137.0
GRS80_F = 1.0 / 298.257222101
#: WGS 84 (EPSG:7030): a = 6378137 m, 1/f = 298.257223563.
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563


@dataclass(frozen=True)
class TmParams:
    """Transverse Mercator parameters of one projected CRS.

    Angles are degrees, false easting and northing are metres, and ``unit_m`` is the
    length of one CRS unit in metres (1.0, or 1200/3937 for US survey feet).
    """

    name: str
    a: float
    f: float
    lat0_deg: float
    lon0_deg: float
    k0: float
    false_easting_m: float
    false_northing_m: float
    unit_m: float


def _dms(deg: int, minutes: int) -> float:
    return deg + minutes / 60.0


def _utm(name: str, a: float, f: float, zone: int) -> TmParams:
    # UTM (EPSG method 9807 with the UTM conventions): lat0 0, lon0 = 6*zone - 183,
    # k0 0.9996, FE 500000 m, FN 0 (northern hemisphere).
    return TmParams(name, a, f, 0.0, float(6 * zone - 183), 0.9996, 500000.0, 0.0, 1.0)


# NAD83 New Mexico State Plane (EPSG:32112-32114 metres, EPSG:2257-2259 ftUS). Values as
# in the EPSG registry (conversions 13031-13033 and 15339-15341):
#   East    lat0 31 N, lon0 104 20' W, k0 0.999909091, FE 165000 m    = 541337.5 ftUS
#   Central lat0 31 N, lon0 106 15' W, k0 0.9999,      FE 500000 m    = 1640416.667 ftUS
#   West    lat0 31 N, lon0 107 50' W, k0 0.999916667, FE 830000 m    = 2723091.667 ftUS
# FN 0 everywhere. The ftUS false eastings are the EPSG literals; the rounded ones differ
# from the metre zones by about 0.1 mm.
_NM_EAST_LON0 = -_dms(104, 20)
_NM_CENTRAL_LON0 = -_dms(106, 15)
_NM_WEST_LON0 = -_dms(107, 50)

#: The projected CRSs rgis-mcp converts, by EPSG code.
SUPPORTED: dict[int, TmParams] = {
    26912: _utm("NAD83 / UTM zone 12N", GRS80_A, GRS80_F, 12),
    26913: _utm("NAD83 / UTM zone 13N", GRS80_A, GRS80_F, 13),
    26914: _utm("NAD83 / UTM zone 14N", GRS80_A, GRS80_F, 14),
    32612: _utm("WGS 84 / UTM zone 12N", WGS84_A, WGS84_F, 12),
    32613: _utm("WGS 84 / UTM zone 13N", WGS84_A, WGS84_F, 13),
    32614: _utm("WGS 84 / UTM zone 14N", WGS84_A, WGS84_F, 14),
    32112: TmParams(
        "NAD83 / New Mexico East",
        GRS80_A,
        GRS80_F,
        31.0,
        _NM_EAST_LON0,
        0.999909091,
        165000.0,
        0.0,
        1.0,
    ),
    32113: TmParams(
        "NAD83 / New Mexico Central",
        GRS80_A,
        GRS80_F,
        31.0,
        _NM_CENTRAL_LON0,
        0.9999,
        500000.0,
        0.0,
        1.0,
    ),
    32114: TmParams(
        "NAD83 / New Mexico West",
        GRS80_A,
        GRS80_F,
        31.0,
        _NM_WEST_LON0,
        0.999916667,
        830000.0,
        0.0,
        1.0,
    ),
    2257: TmParams(
        "NAD83 / New Mexico East (ftUS)",
        GRS80_A,
        GRS80_F,
        31.0,
        _NM_EAST_LON0,
        0.999909091,
        541337.5 * US_SURVEY_FOOT_M,
        0.0,
        US_SURVEY_FOOT_M,
    ),
    2258: TmParams(
        "NAD83 / New Mexico Central (ftUS)",
        GRS80_A,
        GRS80_F,
        31.0,
        _NM_CENTRAL_LON0,
        0.9999,
        1640416.667 * US_SURVEY_FOOT_M,
        0.0,
        US_SURVEY_FOOT_M,
    ),
    2259: TmParams(
        "NAD83 / New Mexico West (ftUS)",
        GRS80_A,
        GRS80_F,
        31.0,
        _NM_WEST_LON0,
        0.999916667,
        2723091.667 * US_SURVEY_FOOT_M,
        0.0,
        US_SURVEY_FOOT_M,
    ),
}

#: Geographic lon/lat codes passed through unchanged: WGS 84 (4326) and NAD83 (4269).
#: NAD83 is treated as WGS 84; in New Mexico they differ by about a metre.
GEOGRAPHIC: frozenset[int] = frozenset({4326, 4269})

_GEOGRAPHIC_NAMES: dict[int, str] = {4326: "WGS 84 lon/lat", 4269: "NAD83 lon/lat"}

# NAD27 codes we are certain of: geographic NAD27 (4267), NAD27 / UTM zones 1N-22N
# (26701-26722) and NAD27 / New Mexico East, Central, West (32012-32014).
_NAD27_CODES: frozenset[int] = frozenset({4267, *range(26701, 26723), 32012, 32013, 32014})


def is_nad27(code: int) -> bool:
    """Return True if ``code`` is a NAD27 CRS that rgis-mcp refuses to convert."""
    return code in _NAD27_CODES


def describe_supported() -> str:
    """Return a one-line, human-readable list of the accepted EPSG codes."""
    parts = [f"EPSG:{c} ({_GEOGRAPHIC_NAMES[c]})" for c in sorted(GEOGRAPHIC)]
    parts += [f"EPSG:{c} ({p.name})" for c, p in sorted(SUPPORTED.items())]
    return "; ".join(parts)


# --------------------------------------------------------------------------- series


@dataclass(frozen=True)
class _Series:
    e: float
    e2m: float  # 1 - e^2
    big_a: float  # rectifying radius A
    alpha: tuple[float, ...]
    beta: tuple[float, ...]


def _series(a: float, f: float) -> _Series:
    n = f / (2.0 - f)
    n2 = n * n
    n3 = n2 * n
    n4 = n3 * n
    n5 = n4 * n
    n6 = n5 * n
    e2 = f * (2.0 - f)
    big_a = a / (1.0 + n) * (1.0 + n2 / 4.0 + n4 / 64.0 + n6 / 256.0)
    # Karney (2011) eq. 35 (alpha) and eq. 36 (beta), to n^6.
    alpha = (
        n / 2 - 2 * n2 / 3 + 5 * n3 / 16 + 41 * n4 / 180 - 127 * n5 / 288 + 7891 * n6 / 37800,
        13 * n2 / 48 - 3 * n3 / 5 + 557 * n4 / 1440 + 281 * n5 / 630 - 1983433 * n6 / 1935360,
        61 * n3 / 240 - 103 * n4 / 140 + 15061 * n5 / 26880 + 167603 * n6 / 181440,
        49561 * n4 / 161280 - 179 * n5 / 168 + 6601661 * n6 / 7257600,
        34729 * n5 / 80640 - 3418889 * n6 / 1995840,
        212378941 * n6 / 319334400,
    )
    beta = (
        n / 2 - 2 * n2 / 3 + 37 * n3 / 96 - n4 / 360 - 81 * n5 / 512 + 96199 * n6 / 604800,
        n2 / 48 + n3 / 15 - 437 * n4 / 1440 + 46 * n5 / 105 - 1118711 * n6 / 3870720,
        17 * n3 / 480 - 37 * n4 / 840 - 209 * n5 / 4480 + 5569 * n6 / 90720,
        4397 * n4 / 161280 - 11 * n5 / 504 - 830251 * n6 / 7257600,
        4583 * n5 / 161280 - 108847 * n6 / 3991680,
        20648693 * n6 / 638668800,
    )
    return _Series(math.sqrt(e2), 1.0 - e2, big_a, alpha, beta)


_SERIES_CACHE: dict[tuple[float, float], _Series] = {}


def _get_series(a: float, f: float) -> _Series:
    key = (a, f)
    s = _SERIES_CACHE.get(key)
    if s is None:
        s = _SERIES_CACHE[key] = _series(a, f)
    return s


def _taupf(tau: float, e: float) -> float:
    """Conformal tan(chi) from geodetic tan(phi) (Karney 2011 eqs. 7-9)."""
    tau1 = math.hypot(1.0, tau)
    sig = math.sinh(e * math.atanh(e * tau / tau1))
    return math.hypot(1.0, sig) * tau - sig * tau1


def _tauf(taup: float, s: _Series) -> float:
    """Geodetic tan(phi) from conformal tan(chi) by Newton's method (Karney 2011 eq. 19-21)."""
    tau = taup / s.e2m
    tol = math.sqrt(2.220446049250313e-16) * 0.1
    for _ in range(8):
        taupa = _taupf(tau, s.e)
        dtau = (
            (taup - taupa)
            * (1.0 + s.e2m * tau * tau)
            / (s.e2m * math.hypot(1.0, tau) * math.hypot(1.0, taupa))
        )
        tau += dtau
        if abs(dtau) < tol * max(1.0, abs(tau)):
            break
    return tau


def _xi0(p: TmParams, s: _Series) -> float:
    """The series ``xi`` of (lat0, lon0): the rectifying latitude of lat0, radians."""
    if p.lat0_deg == 0.0:
        return 0.0
    chi = math.atan(_taupf(math.tan(math.radians(p.lat0_deg)), s.e))
    return chi + sum(a * math.sin(2 * (j + 1) * chi) for j, a in enumerate(s.alpha))


def _params(code: int) -> TmParams:
    if is_nad27(code):
        raise CrsError(_nad27_message(code))
    p = SUPPORTED.get(code)
    if p is None:
        raise CrsError(_unknown_message(code))
    return p


def _nad27_message(code: int) -> str:
    return (
        f"EPSG:{code} is NAD27. Converting NAD27 needs a datum-shift grid (NADCON) that "
        "rgis-mcp does not ship, so it is refused rather than guessed (errors reach "
        "tens of metres). Give the box in NAD83 or WGS 84 instead, as lon/lat "
        "(EPSG:4326) or in one of: " + describe_supported() + "."
    )


def _unknown_message(code: int) -> str:
    return f"EPSG:{code} is not supported. Use one of: {describe_supported()}."


def forward(code: int, lon: float, lat: float) -> tuple[float, float]:
    """Project WGS84/NAD83 ``lon``, ``lat`` (degrees) to (easting, northing) in CRS units."""
    p = _params(code)
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise CrsError("Longitude and latitude must be finite numbers.")
    if not (-90.0 < lat < 90.0):
        raise CrsError(f"Latitude {lat} is outside (-90, 90).")
    dlon = math.remainder(lon - p.lon0_deg, 360.0)
    if abs(dlon) >= 90.0:
        raise CrsError(f"Longitude {lon} is too far from the central meridian of EPSG:{code}.")
    s = _get_series(p.a, p.f)
    lam = math.radians(dlon)
    taup = _taupf(math.tan(math.radians(lat)), s.e)
    xip = math.atan2(taup, math.cos(lam))
    etap = math.asinh(math.sin(lam) / math.hypot(taup, math.cos(lam)))
    xi = xip
    eta = etap
    for j, a in enumerate(s.alpha):
        k = 2 * (j + 1)
        xi += a * math.sin(k * xip) * math.cosh(k * etap)
        eta += a * math.cos(k * xip) * math.sinh(k * etap)
    scale = p.k0 * s.big_a
    x_m = p.false_easting_m + scale * eta
    y_m = p.false_northing_m + scale * (xi - _xi0(p, s))
    return x_m / p.unit_m, y_m / p.unit_m


def inverse(code: int, x: float, y: float) -> tuple[float, float]:
    """Unproject (easting, northing) in CRS units to WGS84/NAD83 (lon, lat) degrees."""
    p = _params(code)
    if not (math.isfinite(x) and math.isfinite(y)):
        raise CrsError("Easting and northing must be finite numbers.")
    s = _get_series(p.a, p.f)
    scale = p.k0 * s.big_a
    try:
        xi = (y * p.unit_m - p.false_northing_m) / scale + _xi0(p, s)
        eta = (x * p.unit_m - p.false_easting_m) / scale
        if abs(eta) > 3.0 or abs(xi) > math.pi:
            raise OverflowError
        xip = xi
        etap = eta
        for j, b in enumerate(s.beta):
            k = 2 * (j + 1)
            xip -= b * math.sin(k * xi) * math.cosh(k * eta)
            etap -= b * math.cos(k * xi) * math.sinh(k * eta)
        sh = math.sinh(etap)
        c = math.cos(xip)
        # cos(xi') < 0 is past the pole (|lon - lon0| > 90 degrees), outside the domain
        # forward() accepts: atan2 would fold it to a plausible but wrong place.
        if c < 0.0 or (c == 0.0 and sh != 0.0):
            raise OverflowError
        r = math.hypot(sh, c)
        if r == 0.0:
            lat = math.copysign(90.0, xip)
            lam = 0.0
        else:
            taup = math.sin(xip) / r
            lat = math.degrees(math.atan(_tauf(taup, s)))
            lam = math.degrees(math.atan2(sh, c))
    except (OverflowError, ValueError):
        raise CrsError(
            f"Coordinates ({x}, {y}) are outside the area EPSG:{code} can describe; "
            "check the units and the axis order (easting, northing)."
        ) from None
    lon = math.remainder(p.lon0_deg + lam, 360.0)
    return lon, lat


def _round_down(v: float) -> float:
    return round(math.floor(v * 1e7) / 1e7, 7)


def _round_up(v: float) -> float:
    return round(math.ceil(v * 1e7) / 1e7, 7)


def _check_rect(
    code: int, bbox: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    """Validate a box and return it as four floats; raise :class:`CrsError` otherwise."""
    try:
        values = tuple(bbox)
    except TypeError:
        values = ()
    if len(values) != 4 or not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) for v in values
    ):
        raise CrsError("A box is four numbers: (xmin, ymin, xmax, ymax).")
    try:
        xmin, ymin, xmax, ymax = (float(v) for v in values)
    except OverflowError:
        raise CrsError("Box coordinates must be finite numbers.") from None
    if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
        raise CrsError("Box coordinates must be finite numbers.")
    if xmin >= xmax or ymin >= ymax:
        raise CrsError(
            f"Invalid box for EPSG:{code}: need xmin < xmax and ymin < ymax "
            "(order: west/xmin, south/ymin, east/xmax, north/ymax)."
        )
    return xmin, ymin, xmax, ymax


def bbox_to_wgs84(code: int, bbox: tuple[float, float, float, float], *, densify: int = 8) -> Bbox:
    """Convert a (xmin, ymin, xmax, ymax) box in ``code`` to a WGS84 (W, S, E, N) box.

    Projected boxes are sampled at ``densify`` segments per edge, inverse-projected and
    enclosed; the result is rounded outward to 7 decimals. Geographic boxes (4326, 4269)
    are validated and returned unchanged. Raises :class:`CrsError` with advice otherwise.
    """
    if is_nad27(code):
        raise CrsError(_nad27_message(code))
    if code not in GEOGRAPHIC and code not in SUPPORTED:
        raise CrsError(_unknown_message(code))
    xmin, ymin, xmax, ymax = _check_rect(code, bbox)
    if code in GEOGRAPHIC:
        if not (xmin >= -180.0 and xmax <= 180.0 and ymin >= -90.0 and ymax <= 90.0):
            raise CrsError(
                f"Box ({xmin}, {ymin}, {xmax}, {ymax}) is outside lon [-180, 180] / "
                "lat [-90, 90]; give (west, south, east, north) in degrees."
            )
        return (xmin, ymin, xmax, ymax)
    if all(abs(v) <= 360.0 for v in (xmin, ymin, xmax, ymax)):
        raise CrsError(
            f"Box ({xmin}, {ymin}, {xmax}, {ymax}) looks like lon/lat degrees, not "
            f"EPSG:{code} {'feet' if SUPPORTED[code].unit_m != 1.0 else 'metres'}; "
            "use EPSG:4326 for degrees."
        )
    if isinstance(densify, bool) or not isinstance(densify, int) or not 1 <= densify <= 1000:
        raise CrsError("densify must be an integer between 1 and 1000.")
    p = SUPPORTED[code]
    lons: list[float] = []
    lats: list[float] = []
    for i in range(densify + 1):
        t = i / densify
        xs = xmin + (xmax - xmin) * t
        ys = ymin + (ymax - ymin) * t
        for px, py in ((xs, ymin), (xs, ymax), (xmin, ys), (xmax, ys)):
            lon, lat = inverse(code, px, py)
            lons.append(lon)
            lats.append(lat)
    # Along a line of constant northing the latitude peaks (troughs, south of the
    # equator) on the central meridian, so sample it there too; the other extremes of a
    # TM rectangle are at its corners.
    cm_x = p.false_easting_m / p.unit_m
    if xmin < cm_x < xmax:
        for py in (ymin, ymax):
            lon, lat = inverse(code, cm_x, py)
            lons.append(lon)
            lats.append(lat)
    # inverse() wraps longitudes into [-180, 180]; undo that (|lon - lon0| < 180 before
    # wrapping) so a box that crosses the antimeridian is refused, not turned into a box
    # spanning nearly every longitude.
    lons = [p.lon0_deg + math.remainder(lon - p.lon0_deg, 360.0) for lon in lons]
    west, east = min(lons), max(lons)
    south, north = min(lats), max(lats)
    if not (-180.0 <= west <= east <= 180.0 and -90.0 <= south <= north <= 90.0):
        raise CrsError(
            f"Box converts to lon/lat outside [-180, 180] / [-90, 90] for EPSG:{code}; "
            "check the units and the axis order."
        )
    return (
        max(-180.0, _round_down(west)),
        max(-90.0, _round_down(south)),
        min(180.0, _round_up(east)),
        min(90.0, _round_up(north)),
    )
