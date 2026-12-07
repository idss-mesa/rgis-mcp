"""The only place GSToRE route templates and the network allow-list live (DESIGN.md D2).

Tools never accept URLs: they take a uuid, a place name or an enum, and the client
builds requests from these templates. Every hop (including redirects) is checked
against :data:`ALLOWED_PATHS` with :func:`check_url`; only GET and HEAD are sent
(DESIGN.md D1). Verified routes and their quirks: RESEARCH.md section 2.

Some families also restrict their query parameters (:class:`ParamRules`, checked by
:func:`check_params` on every hop, redirects included): the WFS takes only the
parameters D5 allows (never ``FILTER``, ``FEATUREID``, ``RESOURCEID`` or ``STARTINDEX``),
and the feature stream (``dataset.geojson``, E18) only a small ``limit`` and an
``offset``, because without ``limit`` it streams the whole dataset (D4).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from string import Formatter
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

ALLOWED_METHODS = frozenset({"GET", "HEAD"})
#: host -> allowed path prefixes. ``rgisarchive`` is search-only and off in v0.1 (D15).
#: GSToRE moved to ``gstore.edacnm.org`` on 2026-12-02/03 and EDAC's viewer now goes
#: through the ``rgis.unm.edu/gstoredev/`` proxy; the old ``gstore.unm.edu`` and
#: ``rgis.unm.edu/gstore/`` answer 503 since 2026-12-04 (RESEARCH.md E28) but stay
#: allow-listed as one-line fallbacks (``upstream.base_url``).
ALLOWED_PATHS: dict[str, tuple[str, ...]] = {
    "gstore.edacnm.org": ("/apps/rgis/",),
    "gstore.unm.edu": ("/apps/rgis/",),
    "rgis.unm.edu": ("/gstore/", "/gstoredev/"),
}
#: Every allow-listed GSToRE v3 base (same app, same corpus, same routes). The first is
#: the default ``upstream.base_url``. Absolute URLs found in records may name any of them.
GSTORE_BASES: tuple[str, ...] = (
    "https://gstore.edacnm.org/apps/rgis/",
    "https://rgis.unm.edu/gstoredev/",
    "https://gstore.unm.edu/apps/rgis/",
    "https://rgis.unm.edu/gstore/",
)
#: Routes that exist but are broken or leak internals; never call them (RESEARCH.md E19).
FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    "search/tileindexes.json",
    "search/collections.json",
    "search/features.json",
)

Family = Literal[
    "search",
    "folders",
    "gazetteer",
    "records",
    "metadata",
    "wms",
    "wfs",
    "wfs-hits",
    "wcs",
    "downloads-head",
    "stream",
]


class EndpointRefused(ValueError):
    """A URL or method outside the allow-list; raised before any socket opens."""


#: Characters allowed in a route part (uuid, gazetteer name, metadata standard, extension).
_PART_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


@dataclass(frozen=True)
class ParamRules:
    """The query parameters a route family may send (checked on every hop).

    Names in :attr:`allowed` are canonical spellings. With :attr:`case_sensitive` false
    (MapServer), names match whatever their case; with it true (GSToRE's own routes,
    which ignore an unknown spelling such as ``LIMIT``), only the exact spelling passes.
    :attr:`forbidden` is always compared case-insensitively, as a second layer.
    """

    #: Canonical parameter names; ``None`` allows any name not forbidden.
    allowed: frozenset[str] | None = None
    forbidden: frozenset[str] = frozenset()
    #: Names that must be present.
    required: tuple[str, ...] = ()
    #: ``(name, low, high)``: an integer within ``[low, high]`` (inclusive).
    int_ranges: tuple[tuple[str, int, int], ...] = ()
    #: ``(name, values)``: the only values a parameter may take (case-insensitive).
    values: tuple[tuple[str, frozenset[str]], ...] = ()
    #: ``(name, value, needs)``: when ``name`` equals ``value``, ``needs`` must be present
    #: (a GetFeature always carries MAXFEATURES), with no exemption.
    requires_with: tuple[tuple[str, str, str], ...] = ()
    case_sensitive: bool = False
    #: Refuse every redirect of this family (a hop could drop ``limit``).
    follow_redirects: bool = True


@dataclass(frozen=True)
class Route:
    """One GSToRE route template, relative to ``upstream.base_url``."""

    family: Family
    template: str
    #: Always-sent query parameters (``version=3`` on search, DESIGN.md D3).
    fixed_params: tuple[tuple[str, str], ...] = ()
    #: Query parameter rules (``None``: no restriction beyond the allow-list).
    rules: ParamRules | None = None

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
#: WFS parameters that are broken upstream (D5) or unreliable (STARTINDEX, D6): never sent.
WFS_FORBIDDEN: frozenset[str] = frozenset({"FILTER", "FEATUREID", "RESOURCEID", "STARTINDEX"})
#: Largest MAXFEATURES any request may carry (previews take at most limits.max_features).
WFS_MAX_FEATURES = 1000
WFS_RULES = ParamRules(
    allowed=frozenset(
        {
            "SERVICE",
            "VERSION",
            "REQUEST",
            "TYPENAME",
            "BBOX",
            "MAXFEATURES",
            "PROPERTYNAME",
        }
    ),
    forbidden=WFS_FORBIDDEN,
    required=("SERVICE", "VERSION", "REQUEST"),
    int_ranges=(("MAXFEATURES", 1, WFS_MAX_FEATURES),),
    values=(
        ("SERVICE", frozenset({"WFS"})),
        ("VERSION", frozenset({"1.0.0", "1.1.0"})),
        ("REQUEST", frozenset({"GetCapabilities", "DescribeFeatureType", "GetFeature"})),
    ),
    # Every GetFeature on this family carries MAXFEATURES, on every hop. RESULTTYPE is not
    # allowed here: WFS 1.0.0 has no resultType, and a server that ignores it would answer
    # a "count" with the whole layer. Counts use WFS_HITS (VERSION pinned to 1.1.0).
    requires_with=(("REQUEST", "GetFeature", "MAXFEATURES"),),
)
#: A count (WFS 1.1.0 ``RESULTTYPE=hits``): no features, so no MAXFEATURES or PROPERTYNAME.
WFS_HITS_RULES = ParamRules(
    allowed=frozenset({"SERVICE", "VERSION", "REQUEST", "TYPENAME", "BBOX", "RESULTTYPE"}),
    forbidden=WFS_FORBIDDEN,
    required=("SERVICE", "VERSION", "REQUEST", "TYPENAME", "RESULTTYPE"),
    values=(
        ("SERVICE", frozenset({"WFS"})),
        ("VERSION", frozenset({"1.1.0"})),
        ("REQUEST", frozenset({"GetFeature"})),
        ("RESULTTYPE", frozenset({"hits"})),
    ),
)
WFS = Route("wfs", "datasets/{uuid}/services/ogc/wfs", rules=WFS_RULES)
#: The same URL as :data:`WFS`, with its own breaker and cache keys (counts can be slow).
WFS_HITS = Route("wfs-hits", "datasets/{uuid}/services/ogc/wfs", rules=WFS_HITS_RULES)
WCS = Route("wcs", "datasets/{uuid}/services/ogc/wcs")
DOWNLOAD = Route("downloads-head", "datasets/{uuid}/{name}.{kind}.{ext}")
#: Largest ``limit`` on the feature stream: a 50-feature page plus one look-ahead row.
STREAM_MAX_LIMIT = 51
#: Largest ``offset`` on the feature stream.
STREAM_MAX_OFFSET = 10_000
STREAM_RULES = ParamRules(
    allowed=frozenset({"limit", "offset"}),
    required=("limit",),
    int_ranges=(("limit", 1, STREAM_MAX_LIMIT), ("offset", 0, STREAM_MAX_OFFSET)),
    case_sensitive=True,
    follow_redirects=False,
)
#: Feature stream (RESEARCH.md E18), the WFS fallback: only ever with a small ``limit``;
#: without one GSToRE streams the whole dataset (D4). Only ``geojson`` is used.
STREAM = Route("stream", "datasets/{uuid}/dataset.{fmt}", rules=STREAM_RULES)
STREAM_FORMATS: frozenset[str] = frozenset({"geojson"})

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
    WFS_HITS,
    WCS,
    DOWNLOAD,
    STREAM,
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


_INT_RE = re.compile(r"^[0-9]{1,9}$")


def _family_rules() -> dict[str, ParamRules]:
    rules: dict[str, ParamRules] = {}
    for route in ROUTES:
        if route.rules is None:
            continue
        if rules.setdefault(route.family, route.rules) is not route.rules:
            raise RuntimeError(f"routes of family {route.family!r} disagree on their rules")
    return rules


#: Family -> its parameter rules (every route of a family shares them).
FAMILY_RULES: dict[str, ParamRules] = _family_rules()


def follows_redirects(family: Family) -> bool:
    """False for a family whose redirects are refused outright (the feature stream)."""
    rules = FAMILY_RULES.get(family)
    return rules is None or rules.follow_redirects


def check_params(family: Family, params: Sequence[tuple[str, str]]) -> None:
    """Refuse a query that breaks ``family``'s :class:`ParamRules` (no-op without rules).

    Raised before any socket opens, on the first hop and on every redirect hop (whose
    query comes from the Location header). A name given twice (in any case) is refused,
    so a server can never see two different values.
    """
    rules = FAMILY_RULES.get(family)
    if rules is None:
        return

    def norm(name: str) -> str:
        return name if rules.case_sensitive else name.upper()

    allowed = {norm(n) for n in rules.allowed} if rules.allowed is not None else None
    given: dict[str, str] = {}
    seen: set[str] = set()
    for name, value in params:
        folded = name.strip().upper()
        if folded in rules.forbidden:
            raise EndpointRefused(f"parameter {folded} is never sent to the {family} route")
        if folded in seen:
            raise EndpointRefused(f"parameter {name!r} is given more than once")
        seen.add(folded)
        key = norm(name)
        if allowed is not None and key not in allowed:
            raise EndpointRefused(f"parameter {name!r} is not allowed on the {family} route")
        given[key] = value
    for name in rules.required:
        if norm(name) not in given:
            raise EndpointRefused(f"the {family} route requires {name}")
    for name, low, high in rules.int_ranges:
        number = given.get(norm(name))
        if number is None:
            continue
        if not _INT_RE.fullmatch(number) or not low <= int(number) <= high:
            raise EndpointRefused(f"{name} must be an integer from {low} to {high}")
    for name, values in rules.values:
        choice = given.get(norm(name))
        if choice is not None and choice.lower() not in {v.lower() for v in values}:
            raise EndpointRefused(f"{name}={choice!r} is not allowed on the {family} route")

    def has(name: str, value: str) -> bool:
        current = given.get(norm(name))
        return current is not None and current.lower() == value.lower()

    for name, value, needs in rules.requires_with:
        if has(name, value) and norm(needs) not in given:
            raise EndpointRefused(f"{name}={value} on the {family} route requires {needs}")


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


def split_base(url: str) -> tuple[str, str] | None:
    """``(base, rest)`` for a URL under an allow-listed GSToRE base, else ``None``.

    ``base`` is the canonical spelling from :data:`GSTORE_BASES` (``https``, lower-case
    host, no port); ``rest`` is the decoded path after it. The scheme, port and
    credentials are not checked here: :func:`check_url` does that before any request.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = unquote(parts.path)
    for prefix in ALLOWED_PATHS.get(host, ()):
        if path.startswith(prefix):
            return f"https://{host}{prefix}", path[len(prefix) :]
    return None


def rebase_url(url: str, base: str) -> str:
    """``url`` moved onto ``base`` when it lies under any allow-listed GSToRE base.

    Records and metadata name the host that served them (the pre-move gstore.unm.edu or
    the new gstore.edacnm.org, RESEARCH.md E29); a link shown to a user should point at
    the configured base. The raw remainder (path, query, fragment) is kept unchanged.
    Any other URL, or one with credentials or a non-https scheme, is returned as is.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or parts.username is not None:
        return url
    try:
        port = parts.port
    except ValueError:
        return url
    if port not in (None, 443):
        return url
    host = (parts.hostname or "").lower()
    for prefix in ALLOWED_PATHS.get(host, ()):
        if parts.path.startswith(prefix):
            rest = parts.path[len(prefix) :]
            query = f"?{parts.query}" if parts.query else ""
            fragment = f"#{parts.fragment}" if parts.fragment else ""
            return f"{base}{rest}{query}{fragment}"
    return url


def route_families(url: str) -> frozenset[Family]:
    """The families of every route template ``url``'s path matches (query ignored).

    Empty for a URL off the allow-list or naming no known route. Several families can
    match one path (``search/datasets.json`` is also a gazetteer-shaped path). The
    same route on any allow-listed base (:data:`GSTORE_BASES`) has the same families,
    so a redirect may cross between bases, never between families.
    """
    split = split_base(url)
    if split is None:
        return frozenset()
    rest = split[1]
    return frozenset(fam for fam, pat in _ROUTE_PATTERNS if pat.fullmatch(rest))


def _check_bases() -> None:
    """:data:`GSTORE_BASES` and :data:`ALLOWED_PATHS` name exactly the same bases."""
    listed = {f"https://{host}{prefix}" for host, ps in ALLOWED_PATHS.items() for prefix in ps}
    if listed != set(GSTORE_BASES) or len(GSTORE_BASES) != len(listed):
        raise RuntimeError("GSTORE_BASES and ALLOWED_PATHS disagree")


_check_bases()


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
