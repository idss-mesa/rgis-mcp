"""MCP resources (DESIGN.md section 4).

Static Markdown (``resources_static/``):

* ``rgis://guide/agent-workflow``: how an agent moves from a question to a dataset.
* ``rgis://reference/search-parameters``: how each search filter is applied, by strategy.
* ``rgis://guide/data-policy``: licence status, citation, tribal data (CARE) and politeness.
* ``rgis://guide/ogc-cookbook``: using the WMS, WFS, WCS and download URLs directly.

Derived JSON (no upstream request):

* ``rgis://reference/endpoint-status``: the GSToRE routes and behaviours known to be broken
  (RESEARCH.md section 2) plus live circuit-breaker, cache, rate-limit and index state.
* ``rgis://reference/themes``: every folder of the theme tree with its id (bundled snapshot).
* ``rgis://reference/counties`` and ``rgis://reference/tribal-areas``: the extents
  ``rgis_resolve_place`` uses without a request.
* ``rgis://reference/plss``: the bundled PLSS township snapshot (source, date, counts,
  meridians) and the descriptions ``rgis_resolve_place`` accepts.
* ``rgis://reference/categories``: the legacy theme > subtheme > groupname labels of the
  vector and file records, with counts, from the D13 index.
* ``rgis://reference/stac-profile``: the GSToRE -> STAC 1.1 mapping the crosswalk
  implements (:func:`rgis_mcp.crosswalk.profile`, DESIGN.md section 6).

Templates (they run ``rgis_get_dataset`` and so make upstream requests):

* ``rgis://dataset/{uuid}``: services, downloads, citation and licence.
* ``rgis://dataset/{uuid}/metadata``: the same plus the metadata summary.
* ``rgis://dataset/{uuid}/fields``: the same plus the vector attribute fields.
* ``rgis://dataset/{uuid}/stac``: only the STAC 1.1 Item (``as_stac=true`` with
  ``include=['metadata']``), as ``application/geo+json``.
"""

from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from mcp import types as t

from rgis_mcp.crosswalk import profile as stac_profile
from rgis_mcp.errors import ToolError
from rgis_mcp.gstore.endpoints import FORBIDDEN_SUFFIXES
from rgis_mcp.places import plss
from rgis_mcp.places.resolve import (
    ALIQUOT_NOTE,
    PLSS_UNAVAILABLE,
    TRIBAL_ALIASES,
    counties,
    tribal_areas,
)
from rgis_mcp.sanitize import sanitize
from rgis_mcp.snapshots import snapshot
from rgis_mcp.themes import snapshot_tree
from rgis_mcp.tools.places import TRIBAL_NOTE

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext

STATIC_DIR = Path(__file__).parent / "resources_static"
STATIC_TTL_MS = 86_400_000
STATUS_TTL_MS = 60_000
DATASET_TTL_MS = 3_600_000


@dataclass(frozen=True)
class ResourceContent:
    text: str
    mime_type: str
    ttl_ms: int
    cache_scope: Literal["public", "private"] = "public"


@dataclass(frozen=True)
class _Static:
    uri: str
    file: str
    mime_type: str
    title: str
    description: str


@dataclass(frozen=True)
class _Derived:
    uri: str
    mime_type: str
    title: str
    description: str


STATIC: tuple[_Static, ...] = (
    _Static(
        "rgis://guide/agent-workflow",
        "agent-workflow.md",
        "text/markdown",
        "Agent workflow",
        "How to go from a question to an RGIS dataset: check the server, resolve the place, "
        "search, inspect, preview; GSToRE quirks, politeness limits and error codes.",
    ),
    _Static(
        "rgis://reference/search-parameters",
        "search-parameters.md",
        "text/markdown",
        "Search parameters",
        "How rgis_search_datasets applies each filter: the gstore, index and gstore+filter "
        "strategies, area overlap versus GSToRE's inside-only box, latest_only, sorting, "
        "cursors and the GSToRE quirks handled.",
    ),
    _Static(
        "rgis://guide/data-policy",
        "data-policy.md",
        "text/markdown",
        "Data policy",
        "Licence status (unverified), how to cite a dataset and its originators, tribal "
        "lands and Indigenous data (CARE principles), personal data, downloads and politeness. "
        "Read it before advising on redistribution or tribal data.",
    ),
    _Static(
        "rgis://guide/ogc-cookbook",
        "ogc-cookbook.md",
        "text/markdown",
        "OGC cookbook",
        "Using RGIS WMS, WFS, WCS and downloads directly (QGIS, GDAL): URL patterns, layer "
        "names from GetCapabilities, axis order, the broken FILTER and FEATUREID, size limits.",
    ),
)

DERIVED: tuple[_Derived, ...] = (
    _Derived(
        "rgis://reference/endpoint-status",
        "application/json",
        "Endpoint status",
        "GSToRE routes and behaviours known to be broken, plus live circuit-breaker, cache and "
        "rate-limit state of this server. Read it after an upstream_unavailable error.",
    ),
    _Derived(
        "rgis://reference/themes",
        "application/json",
        "Theme folders",
        "Every folder of the RGIS theme tree (22 themes, 366 folders) with its path and id, "
        "for rgis_search_datasets(folder=...). From the bundled snapshot.",
    ),
    _Derived(
        "rgis://reference/counties",
        "application/json",
        "New Mexico counties",
        "The 33 counties with WGS84 bounding boxes (bundled nm_counties snapshot).",
    ),
    _Derived(
        "rgis://reference/tribal-areas",
        "application/json",
        "Tribal areas",
        "The 38 tribal areas of the 2020 Census AIANNH layer with bounding boxes and the name "
        "variants rgis_resolve_place accepts; includes a data-sovereignty note.",
    ),
    _Derived(
        "rgis://reference/plss",
        "application/json",
        "PLSS townships",
        "The PLSS (township, range, section) descriptions rgis_resolve_place accepts, and the "
        "BLM CadNSDI township snapshot behind them when it is bundled ('available' says "
        "whether it is): source, date, counts and meridians; how sections and aliquot parts "
        "are found.",
    ),
    _Derived(
        "rgis://reference/categories",
        "application/json",
        "Categories",
        "The legacy theme > subtheme > groupname labels used by vector and file datasets, with "
        "dataset counts, for rgis_search_datasets(theme=, subtheme=, groupname=). From the "
        "local index.",
    ),
    _Derived(
        "rgis://reference/stac-profile",
        "application/json",
        "STAC profile",
        "How a GSToRE record maps to a STAC 1.1 Item (rgis_get_dataset as_stac, "
        "rgis://dataset/{uuid}/stac): extensions, datetime rules, assets, links and the rgis: "
        "properties. Shared contract with rgis-stac.",
    ),
)


@dataclass(frozen=True)
class _Template:
    uri_template: str
    suffix: str
    include: tuple[str, ...]
    title: str
    description: str
    mime_type: str = "application/json"
    #: Run ``rgis_get_dataset`` with ``as_stac=true`` and return only the Item.
    as_stac: bool = False


TEMPLATES: tuple[_Template, ...] = (
    _Template(
        "rgis://dataset/{uuid}",
        "",
        (),
        "Dataset",
        "One dataset: type, services, downloads, citation and licence (rgis_get_dataset with "
        "include=[]). Makes 1 upstream request.",
    ),
    _Template(
        "rgis://dataset/{uuid}/metadata",
        "/metadata",
        ("metadata",),
        "Dataset metadata",
        "The dataset plus its FGDC or ISO metadata summary: abstract, originators, time "
        "period, keywords and use constraints. Makes 2-3 upstream requests.",
    ),
    _Template(
        "rgis://dataset/{uuid}/fields",
        "/fields",
        ("fields",),
        "Dataset fields",
        "The dataset plus its attribute fields (vector only). Makes 2 upstream requests.",
    ),
    _Template(
        "rgis://dataset/{uuid}/stac",
        "/stac",
        ("metadata",),
        "Dataset STAC Item",
        "Only the dataset as a STAC 1.1 Item (GeoJSON Feature with STAC field names), enriched "
        "with its metadata and WMS layer names; mapping in rgis://reference/stac-profile. "
        "Makes 2-4 upstream requests.",
        mime_type="application/geo+json",
        as_stac=True,
    ),
)
_DATASET_URI = re.compile(r"rgis://dataset/([^/?#]+)(/metadata|/fields|/stac)?")

#: GSToRE behaviour rgis-mcp avoids or works around (RESEARCH.md E6, E7, E11, E15-E19, E30).
KNOWN_ISSUES: tuple[dict[str, str], ...] = (
    {
        "route": "*",
        "status": "moved",
        "detail": "GSToRE moved to https://gstore.edacnm.org/apps/rgis/ (also proxied at "
        "https://rgis.unm.edu/gstoredev/) on 2026-12-02/03, with the same app and corpus. The "
        "old https://gstore.unm.edu/apps/rgis/ and https://rgis.unm.edu/gstore/ answer HTTP 503 "
        "since 2026-12-04; they stay allow-listed as upstream.base_url fallbacks.",
        "ref": "E28, E29",
    },
    *(
        {
            "route": suffix,
            "status": "never called",
            "detail": "Broken upstream (HTTP 520, always empty, or a stub); refused by the "
            "allow-list.",
            "ref": "E19",
        }
        for suffix in FORBIDDEN_SUFFIXES
    ),
    {
        "route": "search/datasets.json",
        "status": "worked around",
        "detail": "box= matches only datasets lying entirely inside the box; area search uses "
        "the local non-imagery index for vector and file data.",
        "ref": "E6",
    },
    {
        "route": "search/datasets.json",
        "status": "worked around",
        "detail": "No parameter matches a dataset's file or layer name; the local index does.",
        "ref": "E7",
    },
    {
        "route": "search/datasets.json",
        "status": "avoided",
        "detail": "epsg= with a projected CRS returns HTTP 520; only EPSG:4326 boxes are sent. "
        "version=3 is always sent because version 2 returns truncated JSON.",
        "ref": "E5, E19",
    },
    {
        "route": "search/nm_{counties,quads,gnis}.json",
        "status": "worked around",
        "detail": "Accented names find nothing; queries are sent without accents. Other "
        "gazetteer names return HTTP 520.",
        "ref": "E11",
    },
    {
        "route": "datasets/{uuid}/services/ogc/wfs",
        "status": "avoided",
        "detail": "FILTER and FEATUREID are broken; WFS 1.0.0 ignores SRSNAME. Previews use "
        "BBOX and MAXFEATURES only, and select and filter attributes client-side; "
        "PROPERTYNAME is sent only with upstream.wfs_propertyname on, since the relocated host "
        "answers it with HTTP 520 (E30).",
        "ref": "E16",
    },
    {
        "route": "datasets/{uuid}/services/ogc/wfs",
        "status": "worked around",
        "detail": "On the relocated host every WFS GetFeature carrying PROPERTYNAME answers HTTP "
        "520 (a UTF-8 decode error), whatever the fields or area. upstream.wfs_propertyname is "
        "off by default: full features are fetched and fields picked locally; with it on, a 520 "
        "is retried once without PROPERTYNAME.",
        "ref": "E30",
    },
    {
        "route": "datasets/{uuid}/services/ogc/wcs",
        "status": "per dataset",
        "detail": "HTTP 520 on every LiDAR raster tested (backing files missing); works on NAIP "
        "and DOQQ.",
        "ref": "E17",
    },
    {
        "route": "datasets/{uuid}/services/ogc/*",
        "status": "handled",
        "detail": "Some OGC errors arrive as HTTP 200 exception reports; the client detects them.",
        "ref": "E15",
    },
)


@cache
def _static_text(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def list_resources() -> list[t.Resource]:
    out = [
        t.Resource(
            uri=s.uri,
            name=s.uri.rsplit("/", 1)[-1],
            title=s.title,
            description=s.description,
            mime_type=s.mime_type,
        )
        for s in STATIC
    ]
    out += [
        t.Resource(
            uri=d.uri,
            name=d.uri.rsplit("/", 1)[-1],
            title=d.title,
            description=d.description,
            mime_type=d.mime_type,
        )
        for d in DERIVED
    ]
    return sorted(out, key=lambda r: str(r.uri))


def list_resource_templates() -> list[t.ResourceTemplate]:
    return [
        t.ResourceTemplate(
            uri_template=tpl.uri_template,
            name=tpl.uri_template.removeprefix("rgis://").replace("/{uuid}", ""),
            title=tpl.title,
            description=tpl.description,
            mime_type=tpl.mime_type,
        )
        for tpl in TEMPLATES
    ]


def endpoint_status(ctx: ToolContext) -> dict[str, Any]:
    """The ``rgis://reference/endpoint-status`` document.

    Its cache block carries the same disk fields as ``rgis_ping`` (hits, files, bytes,
    cap, last sweep), never the cache directory's path.
    """
    from rgis_mcp.tools.core import _iso

    gstore = ctx.gstore
    cache = gstore.cache_stats()
    up = ctx.config.upstream
    return {
        "base": up.base_url,
        "knownIssues": list(KNOWN_ISSUES),
        "breakers": [
            {
                "family": b.family,
                "state": b.state,
                "consecutiveFailures": b.consecutive_failures,
                "totalFailures": b.total_failures,
                "retryAfterSeconds": b.retry_after_s,
                "lastError": b.last_error,
            }
            for b in gstore.breaker_status()
        ],
        "breakerPolicy": {
            "failuresToOpen": up.breaker_failures,
            "cooldownSeconds": up.breaker_cooldown_s,
        },
        "cache": {
            "entries": cache.entries,
            "hits": cache.hits,
            "misses": cache.misses,
            "staleServed": cache.stale_served,
            "diskHits": cache.disk_hits,
            "disk": cache.disk_dir is not None,
            "diskFiles": cache.disk_files,
            "diskBytes": cache.disk_bytes,
            "diskMaxBytes": cache.disk_max_bytes,
            "diskPruned": _iso(cache.disk_pruned_at),
            "families": cache.families,
            "oldestAgeS": cache.oldest_age_s,
        },
        "rateLimit": {
            "requestsPerSecond": up.requests_per_second,
            "burst": up.burst,
            "maxConcurrency": up.max_concurrency,
            "maxRequestsPerCall": up.max_requests_per_call,
        },
        "index": ctx.index.status(),
    }


def themes_reference() -> dict[str, Any]:
    tree = snapshot_tree()
    return {
        "source": "GSToRE folders.json (bundled snapshot)",
        "retrieved": tree.retrieved,
        "folders": [
            {"path": f.path_text, "id": f.id, "children": len(f.children)}
            for f in tree.root.walk()
            if f.path
        ],
    }


def counties_reference() -> dict[str, Any]:
    snap = snapshot("counties")
    return {
        "source": "GSToRE search/nm_counties.json (bundled snapshot)",
        "retrieved": snap.retrieved,
        "counties": [
            {"name": name, "bbox": list(box)} for name, box in sorted(counties().values())
        ],
    }


def tribal_reference() -> dict[str, Any]:
    snap = snapshot("tribal")
    variants: dict[str, list[str]] = {}
    for alias, short in TRIBAL_ALIASES.items():
        variants.setdefault(short, []).append(alias)
    return {
        "source": "2020 Census AIANNH for New Mexico via GSToRE WFS (bundled snapshot)",
        "retrieved": snap.retrieved,
        "note": TRIBAL_NOTE,
        "areas": [
            {
                "name": a.name,
                "short": a.short,
                "kind": "reservation or pueblo" if a.is_main else "trust land or joint use",
                "geoid": a.geoid,
                "bbox": list(a.bbox),
                "variants": sorted(variants.get(a.short, [])) if a.is_main else [],
            }
            for a in tribal_areas()
        ],
    }


def plss_reference() -> dict[str, Any]:
    """The ``rgis://reference/plss`` document (no rows: they would exceed the result cap)."""
    rules = {
        "examples": [
            "T10N R4E",
            "T10N R4E S15",
            "T 10 N, R 4 E, Sec. 15",
            "Township 10 North Range 4 East Section 15",
            "10N 4E",
            "T10N R04E S15 NMPM",
            "NE1/4 SW1/4 Sec 15 T10N R4E",
            "NESW S15 T10N R4E",
            "N2 S15 T10N R4E",
            "NM230100N0040E0",
        ],
        "townships": "From the bundled snapshot; no request. The New Mexico Principal "
        "Meridian is assumed unless another meridian is named.",
        "sections": "One WFS GetFeature on the sections layer at the section's computed "
        "position (central third of its 1/36 cell), then one 3 x 3-cell window on a miss; "
        "at most 3 requests with the cached GetCapabilities. When the section is not found "
        "or the WFS fails, the 1/36 cell is returned, flagged approximate.",
        "aliquots": ALIQUOT_NOTE + " Always approximate.",
        "confidence": {
            "township": 1.0,
            "duplicateSurvey": 0.9,
            "otherMeridian": 0.8,
            "sectionFound": 1.0,
            "sectionComputed": 0.6,
            "aliquotOnFoundSection": 0.9,
            "aliquotOnComputedSection": 0.5,
        },
    }
    sections = {"uuid": plss.SECTION_UUID, "typename": plss.SECTION_LAYER}
    table = plss.townships()
    if table is None:
        return {
            "available": False,
            "message": PLSS_UNAVAILABLE
            + " Maintainers build it with `scripts/snapshot_static.py refresh plss`.",
            "townshipsDataset": {"uuid": plss.TOWNSHIP_UUID, "typename": plss.TOWNSHIP_LAYER},
            "sectionsDataset": sections,
            "rules": rules,
        }
    # The snapshot names its own source (BLM CadNSDI or RGIS, DESIGN.md D20); older or
    # minimal documents without a ``dataset`` fall back to the pinned RGIS layer.
    dataset = table.meta.get("dataset")
    if not isinstance(dataset, dict) or not dataset:
        dataset = {"uuid": plss.TOWNSHIP_UUID, "typename": plss.TOWNSHIP_LAYER}
    note = (
        "Boxes are bounding boxes of BLM CadNSDI township polygons (see 'source'), not "
        "legal or survey boundaries."
    )
    extra = table.meta.get("note")
    if isinstance(extra, str) and extra.strip():
        note += " " + sanitize(extra.strip())[:400]
    out: dict[str, Any] = {
        "available": True,
        "source": table.source,
        "retrieved": table.retrieved,
        "townships": len(table.by_id),
        "hits": table.meta.get("hits"),
        "meridians": [
            {"code": code, "name": plss.meridian_name(code), "townships": n}
            for code, n in table.meridians.items()
        ],
        "townshipsDataset": {
            str(k): sanitize(v)[:200] if isinstance(v, str) else v
            for k, v in dataset.items()
            if isinstance(v, (str, int, float))
        },
        "sectionsDataset": sections,
        "note": note,
        "rules": rules,
    }
    provider = table.meta.get("provider")
    if isinstance(provider, str) and provider.strip():
        out["provider"] = sanitize(provider.strip())[:200]
    return out


def categories_reference(ctx: ToolContext) -> dict[str, Any]:
    index = ctx.index.current()
    counts: Counter[tuple[str, ...]] = Counter()
    for rec in index.records:
        for path in {tuple(p for p in c if p) for c in rec.categories}:
            if path:
                counts[path] += 1
    return {
        "source": f"local index of vector and file records ({index.source})",
        "retrieved": index.retrieved,
        "note": "Legacy labels; rgis://reference/themes has the folder tree, which also "
        "covers imagery. Pass each level to rgis_search_datasets as theme, subtheme and "
        "groupname.",
        "categories": [
            {"path": " > ".join(path), "datasets": n}
            for path, n in sorted(counts.items(), key=lambda kv: [p.lower() for p in kv[0]])
        ],
    }


async def _dataset_resource(match: re.Match[str], server: Any) -> ResourceContent:
    uri = match.group(0)
    uuid, suffix = match.group(1), match.group(2) or ""
    tpl = next(t_ for t_ in TEMPLATES if t_.suffix == suffix)
    args: dict[str, Any] = {"uuid": uuid, "include": list(tpl.include)}
    if tpl.as_stac:
        args["as_stac"] = True
    outcome = await server.call("rgis_get_dataset", args)
    if outcome.is_error:
        error = outcome.payload.get("error", {})
        raise ToolError(
            error.get("code", "upstream_error"),
            error.get("message", "The dataset could not be read."),
            details={"uri": uri, **(error.get("details") or {})},
            hint=error.get("hint"),
        )
    if tpl.as_stac:
        return _stac_content(uri, outcome.payload)
    text = json.dumps(outcome.payload, indent=1, ensure_ascii=False)
    return ResourceContent(text, "application/json", DATASET_TTL_MS)


#: The tool note that carries the crosswalk's reason for refusing a record.
_STAC_REFUSED_NOTE = "The STAC Item could not be built"


def _stac_content(uri: str, payload: dict[str, Any]) -> ResourceContent:
    """Only the Item; when there is none, an error carrying the tool's (sanitized) notes.

    Two cases. The record came from the local index (GSToRE could not return it): an
    ``upstream_unavailable`` worth retrying. Otherwise the crosswalk refused the record
    (no usable date, no box, ...): a property of the record, so retrying cannot help,
    and the error says so (``invalid_argument``: this uuid has no STAC Item).
    """
    item = payload.get("stac")
    if isinstance(item, dict):
        text = json.dumps(item, indent=1, ensure_ascii=False)
        return ResourceContent(text, "application/geo+json", DATASET_TTL_MS)
    notes = [str(n) for n in payload.get("notes") or []]
    details = {"uri": uri, "notes": notes[-3:]}
    if payload.get("recordSource") == "index":
        raise ToolError(
            "upstream_unavailable",
            "The dataset's STAC Item could not be built: GSToRE could not return the full record.",
            details=details,
            hint="Retry later; rgis_get_dataset(uuid=..., as_stac=true) shows every note.",
        )
    # The notes are already sanitized by the tool; only the uri reaches the wire as a
    # detail, so the reason goes in the message.
    reason = next((n for n in reversed(notes) if n.startswith(_STAC_REFUSED_NOTE)), None)
    raise ToolError(
        "invalid_argument",
        reason or "This dataset's record cannot be mapped to a STAC Item.",
        details=details,
        hint=(
            "This record cannot be mapped to STAC; retrying will not help. "
            "rgis_get_dataset(uuid=...) still returns the record and its citation."
        ),
    )


_DERIVED_DOCS = {
    "rgis://reference/themes": themes_reference,
    "rgis://reference/counties": counties_reference,
    "rgis://reference/tribal-areas": tribal_reference,
    "rgis://reference/plss": plss_reference,
}


async def read_resource(uri: str, ctx: ToolContext, *, server: Any) -> ResourceContent:
    for s in STATIC:
        if s.uri == uri:
            return ResourceContent(_static_text(s.file), s.mime_type, STATIC_TTL_MS)
    if uri == "rgis://reference/endpoint-status":
        text = json.dumps(endpoint_status(ctx), indent=1, ensure_ascii=False)
        # Live state of this process: clients may cache it only briefly.
        return ResourceContent(text, "application/json", STATUS_TTL_MS)
    if uri == "rgis://reference/stac-profile":
        # Hrefs are rebuilt from the configured base, so the profile names that one.
        doc = stac_profile(base=ctx.config.upstream.base_url)
        text = json.dumps(doc, indent=1, ensure_ascii=False)
        return ResourceContent(text, "application/json", STATIC_TTL_MS)
    if uri in _DERIVED_DOCS:
        text = json.dumps(_DERIVED_DOCS[uri](), indent=1, ensure_ascii=False)
        return ResourceContent(text, "application/json", STATIC_TTL_MS)
    if uri == "rgis://reference/categories":
        text = json.dumps(categories_reference(ctx), indent=1, ensure_ascii=False)
        return ResourceContent(text, "application/json", STATIC_TTL_MS)
    if (match := _DATASET_URI.fullmatch(uri)) is not None:
        return await _dataset_resource(match, server)
    known = [s.uri for s in STATIC] + [d.uri for d in DERIVED]
    details: dict[str, Any] = {"uri": uri}
    close = difflib.get_close_matches(uri, known, n=2, cutoff=0.6)
    if close:
        details["didYouMean"] = close
    raise ToolError("not_found", f"No resource {uri!r}.", details=details)
