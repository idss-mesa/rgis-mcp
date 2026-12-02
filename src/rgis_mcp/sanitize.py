"""Strip upstream internals from any text that may reach a user, a log or a fixture.

GSToRE error pages (seen on HTTP 520 responses) echo internal network addresses,
Elasticsearch exception names and query DSL, and server filesystem paths
(RESEARCH.md E20). rgis-mcp never echoes upstream HTML (DESIGN.md D11); anything
derived from an upstream body passes through :func:`sanitize` first.
"""

from __future__ import annotations

import re

#: Text that marks an Elasticsearch failure (RESEARCH.md E20). Such an error is replaced
#: whole: its node ids, index names, query DSL and field names are all internal.
_ES_ERROR = re.compile(
    r"shardFailures|all shards failed|Parse Failure|search/phase/|SearchPhaseExecution"
    r"|QueryParsing|SearchParse|RemoteTransport|ElasticsearchException|No mapping found for"
    r"|Failed to parse source|Failed to execute phase|failed to find geo_shape field"
    r"|failed to create query",
    re.I,
)
_ES_PLACEHOLDER = "<search-backend-error>"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Raw HTML tags first, so the placeholders below survive.
    (re.compile(r"<[^>]{1,200}>"), " "),
    # Elasticsearch 1.x echoes the query DSL ("Failed to parse source [{...}]" or bare JSON).
    (re.compile(r"(?:Failed to parse source|source)\s{0,5}\[\{.{0,4000}?\}\]", re.S), "<query>"),
    (
        re.compile(r"\{\s*\"(?:query|filtered|filter|bool|sort|aggs|size|from|fields)\".*\}", re.S),
        "<query>",
    ),
    # Elasticsearch node ids ([xO-4_6hnQ6mFLV0H4pIZNg]) and index/shard pairs ([gstore][2]).
    (re.compile(r"\[[A-Za-z0-9_-]{20,24}\]"), "[<es-node>]"),
    (re.compile(r"\[[a-z][a-z0-9_-]{0,64}\]\[\d{1,4}\]"), "[<es-index>]"),
    # Transport addresses: inet[host/ip:port], IPv6 with port, IPv4 (with port), host:ES-port.
    (re.compile(r"inet\[[^\]]{0,200}\]"), "<host>"),
    (re.compile(r"\[[0-9A-Fa-f:]{2,45}\](?::\d{2,5})?"), "<host>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b"), "<host>"),
    (re.compile(r"\b[A-Za-z0-9][A-Za-z0-9_.-]{0,120}:(?:9200|9300)\b"), "<host>"),
    # GDAL virtual filesystems and file: URLs naming server paths (/vsizip//geodata/..).
    (
        re.compile(
            r"(?:/vsi[a-z0-9_]{1,16}/+|file:/{0,3})/?"
            r"(?:geodata|data|mnt|tmp|etc|var|opt|srv|home|usr)/[^\s\"'<>)]{0,400}"
        ),
        "<path>",
    ),
    # Server-side filesystem paths (not URL paths: no preceding word, slash, dot or colon).
    (
        re.compile(
            r"(?<![\w/.:-])/(?:geodata|data|mnt|tmp|etc|var|opt|srv|home|usr)/[^\s\"'<>)]{0,400}"
        ),
        "<path>",
    ),
    (
        re.compile(r"<path>(?: [^\s/]+\.(?:tif|tiff|shp|map|img|sid|ecw|zip|vrt|xml|json))+", re.I),
        "<path>",
    ),
    # Java stack frames, fully qualified class names, exception names.
    (re.compile(r"\bat [\w.$]{1,200}\([^)]{0,200}\)"), ""),
    (re.compile(r"\b(?:org|com|java|javax)\.[a-z][\w.$]{0,200}"), "<upstream-class>"),
    (
        re.compile(r"\b[A-Za-z0-9_.$]{1,120}(?:Exception|Error)\b(?:\[[^\]]{0,500}\])?"),
        "<upstream-exception>",
    ),
)
_WS = re.compile(r"\s+")
_GEODATA = re.compile(r"/geodata/[^\s\"'<>)]{0,400}")

#: Markers that must never survive sanitizing (asserted by tests).
LEAK_MARKERS: tuple[str, ...] = (
    "/geodata/",
    "SearchPhaseExecutionException",
    ":9300",
    "shardFailures",
    "No mapping found",
    "releaseDate",
)


def sanitize(text: str | None) -> str:
    """Return ``text`` with internal hosts, paths, exceptions and HTML removed."""
    if not text:
        return ""
    out = text
    for pattern, repl in _PATTERNS[:1]:  # HTML first
        out = pattern.sub(repl, out)
    es = _ES_ERROR.search(out)
    if es is not None:
        # Keep only what precedes the error document ("520 Unknown Error"), never its body.
        head = out[: es.start()]
        cut = min((i for i in (head.find("{"), head.find("[")) if i >= 0), default=len(head))
        out = f"{head[:cut]} {_ES_PLACEHOLDER}"
    for pattern, repl in _PATTERNS[1:]:
        out = pattern.sub(repl, out)
    # Whatever surrounds it, the GSToRE data root never survives (LEAK_MARKERS invariant).
    out = _GEODATA.sub("<path>", out)
    return _WS.sub(" ", out).strip()
