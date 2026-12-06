"""Server instructions returned by ``server/discover`` (kept under 1 200 characters)."""

from __future__ import annotations

SERVER_INSTRUCTIONS = (
    "rgis-mcp exposes RGIS, New Mexico's Resource Geographic Information System clearinghouse "
    "run by the Earth Data Analysis Center (EDAC) at UNM: about 92,000 public datasets "
    "(boundaries, transportation, hydrology, geology, climate, aerial imagery) served by EDAC "
    "GSToRE v3 with per-dataset WMS/WFS/WCS. No account or key is needed. Flow: "
    "rgis_resolve_place -> rgis_browse_themes or rgis_search_datasets -> rgis_get_dataset "
    "-> rgis_render_map (PNG) or rgis_preview_features (GeoJSON). Prompts: "
    "rgis_find_data_for_place, rgis_sample_vector_data, rgis_imagery_for_area, "
    "rgis_cite_datasets. "
    "Datasets are identified by uuid. About 98% of records are imagery tiles; filter by "
    "data_type for vector layers. Cite EDAC/RGIS and each dataset's originator; licence "
    "terms are unverified and vary by agency (rgis://guide/data-policy). rgis-mcp never "
    "downloads whole files and keeps its load on EDAC small: one shared 1 request/s limit, "
    "at most 8 upstream requests per call, and caching."
)
