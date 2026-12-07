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

#: Every placeholder :func:`sanitize` emits. The HTML-tag pattern spares them, so that
#: sanitizing already sanitized text keeps them (idempotence: a citation sanitized twice,
#: once by the tool and once by the crosswalk, still reads the same).
PLACEHOLDERS: tuple[str, ...] = (
    "<host>",
    "<path>",
    "<query>",
    "<redacted>",
    "<upstream-exception>",
    "<upstream-class>",
    "<es-node>",
    "<es-index>",
    "<search-backend-error>",
)
_PLACEHOLDER_NAMES = "|".join(re.escape(p[1:-1]) for p in PLACEHOLDERS)

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Raw HTML tags first, so the placeholders below survive; our own placeholders are
    # not tags (a second pass must keep them).
    (re.compile(rf"<(?!(?:{_PLACEHOLDER_NAMES})>)[^>]{{1,200}}>"), " "),
    # Elasticsearch 1.x echoes the query DSL ("Failed to parse source [{...}]" or bare JSON).
    (re.compile(r"(?:Failed to parse source|source)\s{0,5}\[\{.{0,4000}?\}\]", re.S), "<query>"),
    # Elasticsearch node ids ([xO-4_6hnQ6mFLV0H4pIZNg]) and index/shard pairs ([gstore][2]).
    (re.compile(r"\[[A-Za-z0-9_-]{20,24}\]"), "[<es-node>]"),
    (re.compile(r"\[[a-z][a-z0-9_-]{0,64}\]\[\d{1,4}\]"), "[<es-index>]"),
    # Transport addresses: inet[host/ip:port], IPv6 with port, IPv4 (with port), host:ES-port.
    (re.compile(r"inet\[[^\]]{0,200}\]"), "<host>"),
    (re.compile(r"\[[0-9A-Fa-f:]{2,45}\](?::\d{2,5})?"), "<host>"),
    (re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\.?\d)(?::\d{2,5})?"), "<host>"),
    # Bare IPv6 (any address, private or not, on any upstream host): a hex/colon token
    # with "::" or eight groups, with at least one hex digit, and an optional zone.
    (
        re.compile(
            r"(?<![\w:.])(?=[0-9A-Fa-f:]{0,39}[0-9A-Fa-f])"
            r"(?:(?=[0-9A-Fa-f:]{0,39}::)|(?=(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]))"
            r"[0-9A-Fa-f:]{2,39}(?:%[\w.-]{1,20})?(?![\w:])"
        ),
        "<host>",
    ),
    (re.compile(r"\b[A-Za-z0-9][A-Za-z0-9_.-]{0,120}:(?:9200|9300)\b"), "<host>"),
    # Names that only resolve inside a network (any upstream host's error page may echo
    # them): localhost and the private-use suffixes, with an optional port.
    (
        re.compile(
            r"\b(?:localhost|(?:[A-Za-z0-9-]{1,63}\.){1,8}"
            r"(?:localdomain|local|lan|internal|intranet|corp|home\.arpa))\b(?::\d{2,5})?",
            re.I,
        ),
        "<host>",
    ),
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
#: Bare query DSL ({"query": ...}): replaced from its start to the last closing brace,
#: found without a backtracking ``.*`` (which made hostile input quadratic).
_QUERY_START = re.compile(r"\{\s*\"(?:query|filtered|filter|bool|sort|aggs|size|from|fields)\"")
#: Longest text sanitized; beyond it the input is cut (before any pattern runs) so that
#: every pattern stays linear in practice. Upstream messages are far shorter.
MAX_INPUT_CHARS = 100_000

#: Markers that must never survive sanitizing (asserted by tests).
LEAK_MARKERS: tuple[str, ...] = (
    "/geodata/",
    "SearchPhaseExecutionException",
    ":9300",
    "shardFailures",
    "No mapping found",
    "releaseDate",
)


def _cut(text: str) -> str:
    """``text`` cut to :data:`MAX_INPUT_CHARS`, without the possibly split last token.

    Dropping the partial token keeps a cut from leaving a fragment of an address or
    path that the patterns below would no longer recognise.
    """
    if len(text) <= MAX_INPUT_CHARS:
        return text
    head = text[: MAX_INPUT_CHARS - 2]  # room for the " …" mark
    split = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"), head.rfind("<"))
    return (head[:split] if split > 0 else "") + " …"


#: Every marker in one case-insensitive pass; the multi-word one tolerates any blanks.
_MARKER_RE = re.compile(
    "|".join(r"\s+".join(re.escape(word) for word in m.split(" ")) for m in LEAK_MARKERS),
    re.I,
)
#: What a removed marker becomes. Its first and last characters ("<", ">") occur in no
#: marker, so no marker can be rebuilt across a replacement: one pass removes them all.
_MARKER_PLACEHOLDER = "<redacted>"


def _drop_markers(text: str) -> str:
    """Remove every :data:`LEAK_MARKERS` occurrence in one linear pass; none can re-form.

    Replacing with a blank (as before) let removal and blank-collapsing rebuild a nested
    "No mapping No mapping found found" one layer per pass. The placeholder cannot take
    part in a marker, so a single pass is a fixed point; the final check is a backstop
    that withholds the whole text should that ever stop holding.
    """
    out = _MARKER_RE.sub(_MARKER_PLACEHOLDER, text)
    out = _WS.sub(" ", out)
    if _MARKER_RE.search(out) is not None:  # pragma: no cover - unreachable by construction
        return _MARKER_PLACEHOLDER
    return out


#: Most passes :func:`_settle` makes before giving up on a fixed point (never reached in
#: practice: a pass only turns text into placeholders, which no later pass matches).
_MAX_PASSES = 8


def _pass(text: str) -> str:
    """One run of every pattern over ``text`` (already cut to :data:`MAX_INPUT_CHARS`)."""
    out = text
    for pattern, repl in _PATTERNS[:1]:  # HTML first
        out = pattern.sub(repl, out)
    out = _WS.sub(" ", out)  # "No\nmapping found" must match like "No mapping found"
    es = _ES_ERROR.search(out)
    if es is not None:
        # Keep only what precedes the error document ("520 Unknown Error"), never its body.
        head = out[: es.start()]
        cut = min((i for i in (head.find("{"), head.find("[")) if i >= 0), default=len(head))
        out = f"{head[:cut]} {_ES_PLACEHOLDER}"
    if (q := _QUERY_START.search(out)) is not None:
        end = out.rfind("}")
        if end > q.start():
            out = f"{out[: q.start()]}<query>{out[end + 1 :]}"
    for pattern, repl in _PATTERNS[1:]:
        out = pattern.sub(repl, out)
    # Whatever surrounds it, the GSToRE data root never survives (LEAK_MARKERS invariant).
    out = _GEODATA.sub("<path>", out)
    return _drop_markers(_WS.sub(" ", out)).strip()


def _settle(text: str) -> str:
    """:func:`_pass` repeated until nothing changes (its fixed point).

    One pass can expose a new match: a placeholder changes what precedes the text after
    it ("Exception/data/x" -> "<upstream-exception>/data/x", whose path is then no longer
    glued to a word). Running to the fixed point makes :func:`sanitize` idempotent. Text
    with no fixed point within :data:`_MAX_PASSES` is withheld whole.
    """
    out = _pass(text)
    if out == text:
        return out
    for _ in range(_MAX_PASSES):
        nxt = _pass(out)
        if nxt == out:
            return out
        out = nxt
    return _MARKER_PLACEHOLDER  # pragma: no cover - a backstop; see above


def sanitize(text: str | None) -> str:
    """Return ``text`` with internal hosts, paths, exceptions and HTML removed.

    Idempotent: ``sanitize(sanitize(x)) == sanitize(x)``. Its placeholders survive a
    second pass, and the result is a fixed point of every pattern, at most
    :data:`MAX_INPUT_CHARS` long.
    """
    if not text:
        return ""
    out = _settle(_cut(text))
    if len(out) > MAX_INPUT_CHARS:
        # Placeholders longer than what they replaced grew it past the cap: cut again.
        out = _settle(_cut(out))
    return out if len(out) <= MAX_INPUT_CHARS else _MARKER_PLACEHOLDER
