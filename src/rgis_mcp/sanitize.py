"""Strip upstream internals from any text that may reach a user, a log or a fixture.

GSToRE error pages (seen on HTTP 520 responses) echo internal network addresses,
Elasticsearch exception names and query DSL, and server filesystem paths
(RESEARCH.md E20). rgis-mcp never echoes upstream HTML (DESIGN.md D11); anything
derived from an upstream body passes through :func:`sanitize` first.
"""

from __future__ import annotations

import re

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Raw HTML tags first, so the placeholders below survive.
    (re.compile(r"<[^>]{1,200}>"), " "),
    # Elasticsearch 1.x echoes the query DSL ("Failed to parse source [{...}]" or bare JSON).
    (re.compile(r"(?:Failed to parse source|source)\s*\[\{.*?\}\]", re.S), "<query>"),
    (
        re.compile(r"\{\s*\"(?:query|filtered|filter|bool|sort|aggs|size|from|fields)\".*\}", re.S),
        "<query>",
    ),
    # Transport addresses: inet[host/ip:port], IPv6 with port, IPv4 (with port), host:ES-port.
    (re.compile(r"inet\[[^\]]*\]"), "<host>"),
    (re.compile(r"\[[0-9A-Fa-f:]{2,}\](?::\d{2,5})?"), "<host>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b"), "<host>"),
    (re.compile(r"\b[A-Za-z0-9][A-Za-z0-9_.-]*:(?:9200|9300)\b"), "<host>"),
    # Server-side filesystem paths (not URL paths: no preceding word, slash, dot or colon).
    (
        re.compile(r"(?<![\w/.:-])/(?:geodata|data|mnt|tmp|etc|var|opt|srv|home|usr)/[^\s\"'<>)]*"),
        "<path>",
    ),
    (
        re.compile(r"<path>(?: [^\s/]+\.(?:tif|tiff|shp|map|img|sid|ecw|zip|vrt|xml|json))+", re.I),
        "<path>",
    ),
    # Java stack frames, fully qualified class names, exception names.
    (re.compile(r"\bat [\w.$]+\([^)]*\)"), ""),
    (re.compile(r"\b(?:org|com|java|javax)\.[a-z][\w.$]+"), "<upstream-class>"),
    (re.compile(r"\b[A-Za-z0-9_.$]+(?:Exception|Error)\b(?:\[[^\]]*\])?"), "<upstream-exception>"),
)
_WS = re.compile(r"\s+")

#: Markers that must never survive sanitizing (asserted by tests).
LEAK_MARKERS: tuple[str, ...] = ("/geodata/", "SearchPhaseExecutionException", ":9300")


def sanitize(text: str | None) -> str:
    """Return ``text`` with internal hosts, paths, exceptions and HTML removed."""
    if not text:
        return ""
    out = text
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    return _WS.sub(" ", out).strip()
