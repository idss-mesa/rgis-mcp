"""The USGS 7.5-minute quadrangle grid (pure; no upstream request).

A quad code is ``<lat><lon>-<row><col>`` such as ``35106-A5``. The one-degree cell has
its south-east corner at 35°N 106°W. Rows A-H run north from that corner and columns 1-8
run west, each 7.5' (0.125°). An optional quarter (``NE``, ``NW``, ``SE`` or ``SW``)
names a 3.75' quarter-quad, the DOQQ tile unit. RGIS's ``nm_quads`` gazetteer returns
the same boxes (``Albuquerque East - 35106-A5`` is ``[-106.625, 35.0, -106.5, 35.125]``).
"""

from __future__ import annotations

import math
import re

STEP = 0.125
QUAD_CODE_RE = re.compile(
    r"^\s*(?P<lat>\d{2})(?P<lon>\d{3})\s*[-_ ]?\s*(?P<row>[A-Ha-h])\s*(?P<col>[1-8])"
    r"(?:\s*[-_ ]?\s*(?P<quarter>(?i:NE|NW|SE|SW)))?\s*$"
)

Bbox = tuple[float, float, float, float]


def parse_quad_code(text: str) -> tuple[str, Bbox] | None:
    """``"35106a5"`` -> ``("35106-A5", (-106.625, 35.0, -106.5, 35.125))``; ``None`` if not a code."""
    m = QUAD_CODE_RE.match(text)
    if not m:
        return None
    lat, lon = int(m["lat"]), int(m["lon"])
    if not (0 <= lat < 90 and 0 <= lon < 180):
        return None
    row = "ABCDEFGH".index(m["row"].upper())
    col = int(m["col"])
    south = lat + row * STEP
    east = -(lon + (col - 1) * STEP)
    box: Bbox = (east - STEP, south, east, south + STEP)
    code = f"{lat:02d}{lon:03d}-{m['row'].upper()}{col}"
    quarter = (m["quarter"] or "").upper()
    if quarter:
        half = STEP / 2
        west, south, east, north = box
        mid_x, mid_y = west + half, south + half
        box = (
            mid_x if quarter.endswith("E") else west,
            mid_y if quarter.startswith("N") else south,
            east if quarter.endswith("E") else mid_x,
            north if quarter.startswith("N") else mid_y,
        )
        code = f"{code}-{quarter}"
    return code, tuple(round(v, 6) for v in box)  # type: ignore[return-value]


def quad_code_at(lon: float, lat: float) -> str | None:
    """The 7.5' quad containing a western-hemisphere, northern point (``None`` elsewhere)."""
    if not (-180 < lon < 0 and 0 <= lat < 90):
        return None
    west = -lon
    lat_deg, lon_deg = math.floor(lat), math.floor(west)
    row = min(int((lat - lat_deg) / STEP), 7)
    col = min(int((west - lon_deg) / STEP), 7) + 1
    return f"{lat_deg:02d}{lon_deg:03d}-{'ABCDEFGH'[row]}{col}"


__all__ = ["QUAD_CODE_RE", "parse_quad_code", "quad_code_at"]
