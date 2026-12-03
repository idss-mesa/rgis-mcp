"""GSToRE -> STAC crosswalk (pure, DESIGN.md D8 and section 6).

Imports only the Python stdlib and its own modules (pydantic is also allowed by D8), so it
can move to an ``rgis-crosswalk`` package in rgis-stac (v0.4). An import-boundary test
enforces this.
"""

from __future__ import annotations

from .citation import build_citation
from .stac import (
    GSTORE_BASE,
    PROFILE_VERSION,
    PROJ_EXT,
    SCI_EXT,
    STAC_VERSION,
    WEB_MAP_LINKS_EXT,
    CrosswalkError,
    Enrichment,
    parse_title_dates,
    profile,
    to_item,
)

__all__ = [
    "GSTORE_BASE",
    "PROFILE_VERSION",
    "PROJ_EXT",
    "SCI_EXT",
    "STAC_VERSION",
    "WEB_MAP_LINKS_EXT",
    "CrosswalkError",
    "Enrichment",
    "build_citation",
    "parse_title_dates",
    "profile",
    "to_item",
]
