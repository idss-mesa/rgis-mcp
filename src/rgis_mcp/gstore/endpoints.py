"""The only place GSToRE route templates and the network allow-list live (DESIGN.md D2).

Tools never accept URLs: they take a uuid, a place name or an enum, and the client
builds requests from these templates. Every hop (including redirects) is checked
against :data:`ALLOWED_PATHS` with :func:`check_url`; only GET and HEAD are sent
(DESIGN.md D1). Verified routes and their quirks: RESEARCH.md section 2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from string import Formatter
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

ALLOWED_METHODS = frozenset({"GET", "HEAD"})
#: host -> allowed path prefixes. ``rgisarchive`` is search-only and off in v0.1 (D15).
ALLOWED_PATHS: dict[str, tuple[str, ...]] = {
    "gstore.unm.edu": ("/apps/rgis/",),
    "rgis.unm.edu": ("/gstore/",),
}
#: Routes that exist but are broken or leak internals; never call them (RESEARCH.md E19).
FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    "search/tileindexes.json",
    "search/collections.json",
    "search/features.json",
)

Family = Literal[
    "search", "folders", "gazetteer", "records", "metadata", "wms", "wfs", "wcs", "downloads-head"
]


class EndpointRefused(ValueError):
    """A URL or method outside the allow-list; raised before any socket opens."""


#: Characters allowed in a route part (uuid, gazetteer name, metadata standard, extension).
_PART_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


@dataclass(frozen=True)
class Route:
    """One GSToRE route template, relative to ``upstream.base_url``."""

    family: Family
    template: str
    #: Always-sent query parameters (``version=3`` on search, DESIGN.md D3).
    fixed_params: tuple[tuple[str, str], ...] = ()

    def path(self, **parts: str) -> str:
        """Fill the template; every part is validated and percent-quoted (no traversal)."""
        for key, value in parts.items():
            if not _PART_RE.fullmatch(value) or value in {".", ".."}:
                raise EndpointRefused(f"invalid {key} {value!r}")
        return self.template.format(**{k: quote(v, safe=":") for k, v in parts.items()})


SEARCH_DATASETS = Route("search", "search/datasets.json", (("version", "3"),))
FOLDERS = Route("folders", "folders.json")
CATEGORIES = Route("folders", "search/categories.json")
GAZETTEER = Route("gazetteer", "search/{name}.json")
GAZETTEERS: frozenset[str] = frozenset({"nm_counties", "nm_quads", "nm_gnis"})
SERVICES = Route("records", "datasets/{uuid}/services.json")
ATTRIBUTES = Route("records", "datasets/{uuid}/attributes.json")
METADATA = Route("metadata", "datasets/{uuid}/metadata/{standard}.{fmt}")
METADATA_STANDARDS: frozenset[str] = frozenset({"FGDC-STD-001-1998", "ISO-19115:2003", "GSTORE"})
WMS = Route("wms", "datasets/{uuid}/services/ogc/wms")
WFS = Route("wfs", "datasets/{uuid}/services/ogc/wfs")
WCS = Route("wcs", "datasets/{uuid}/services/ogc/wcs")
DOWNLOAD = Route("downloads-head", "datasets/{uuid}/{name}.{kind}.{ext}")

ROUTES: tuple[Route, ...] = (
    SEARCH_DATASETS,
    FOLDERS,
    CATEGORIES,
    GAZETTEER,
    SERVICES,
    ATTRIBUTES,
    METADATA,
    WMS,
    WFS,
    WCS,
    DOWNLOAD,
)


def check_url(method: str, url: str) -> None:
    """Refuse anything but GET/HEAD over https to an allow-listed host and path prefix."""
    if method.upper() not in ALLOWED_METHODS:
        raise EndpointRefused(f"method {method!r} is not allowed (GET/HEAD only)")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise EndpointRefused("only https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise EndpointRefused("credentials in URLs are not allowed")
    try:
        port = parts.port
    except ValueError:
        raise EndpointRefused("invalid port") from None
    if port not in (None, 443):
        raise EndpointRefused(f"port {port} is not allowed")
    host = (parts.hostname or "").lower()
    if host not in ALLOWED_PATHS:
        raise EndpointRefused(f"host {host!r} is not allow-listed")
    # Decode before checking: Apache decodes %2e%2e and removes dot segments.
    path = unquote(parts.path)
    if "\\" in path or "%" in path or ".." in path.split("/"):
        raise EndpointRefused("path traversal or encoded separators are not allowed")
    if not any(path.startswith(prefix) for prefix in ALLOWED_PATHS[host]):
        raise EndpointRefused(f"path {parts.path!r} is outside the allow-list for {host}")
    if any(path.rstrip("/").endswith(suffix) for suffix in FORBIDDEN_SUFFIXES):
        raise EndpointRefused(f"{parts.path!r} is a known-broken route (RESEARCH.md E19)")


def _route_pattern(route: Route) -> re.Pattern[str]:
    """``route.template`` as a regex: each ``{part}`` is one path segment (no "/")."""
    out = ""
    for literal, part, _spec, _conv in Formatter().parse(route.template):
        out += re.escape(literal)
        if part is not None:
            out += r"[A-Za-z0-9_.:-]{1,128}"
    return re.compile(out + "/?")


_ROUTE_PATTERNS: tuple[tuple[Family, re.Pattern[str]], ...] = tuple(
    (route.family, _route_pattern(route)) for route in ROUTES
)


def route_families(url: str) -> frozenset[Family]:
    """The families of every route template ``url``'s path matches (query ignored).

    Empty for a URL off the allow-list or naming no known route. Several families can
    match one path (``search/datasets.json`` is also a gazetteer-shaped path).
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = unquote(parts.path)
    for prefix in ALLOWED_PATHS.get(host, ()):
        if path.startswith(prefix):
            rest = path[len(prefix) :]
            return frozenset(fam for fam, pat in _ROUTE_PATTERNS if pat.fullmatch(rest))
    return frozenset()


def check_redirect(method: str, family: Family, url: str) -> None:
    """Refuse a redirect hop that leaves the original request's route family.

    On top of :func:`check_url`: an OGC, metadata or search GET can never be redirected
    into a download route (D4, never fetch download bodies), and a download HEAD only
    to another download route.
    """
    check_url(method, url)
    families = route_families(url)
    if family not in families:
        raise EndpointRefused(f"redirect leaves the {family!r} route family")
    if family != "downloads-head" and "downloads-head" in families:
        raise EndpointRefused("redirect into a download route")
