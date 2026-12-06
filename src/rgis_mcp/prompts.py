"""MCP prompts (DESIGN.md section 4): four task recipes that steer an agent through the tools.

``rgis_find_data_for_place`` goes from a place (and topic) to datasets, previews and
citations; ``rgis_sample_vector_data`` from one vector layer to a small attribute sample;
``rgis_imagery_for_area`` from a place (and year or product) to imagery tiles with dates
and sizes; ``rgis_cite_datasets`` from uuids to citations, credit lines and use constraints.

Prompts are pure: they make no upstream request and need no tool context. Arguments are
validated here (unknown names, control characters, lengths, per-argument formats), and
every user string placed inside an example tool call is rendered as a JSON literal, so a
quote in the input cannot break the call. The recipes name only tools and inputs that exist;
``tests/test_prompts_v02.py`` checks that against the registry.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mcp import types as t

from rgis_mcp.errors import ToolError

FIND_DATA = "rgis_find_data_for_place"
SAMPLE_VECTOR = "rgis_sample_vector_data"
IMAGERY = "rgis_imagery_for_area"
CITE = "rgis_cite_datasets"

#: Default longest argument value, in characters after collapsing whitespace.
MAX_ARG_CHARS = 120
#: Most attribute names ``rgis_sample_vector_data`` takes in ``fields``.
MAX_FIELDS = 10
#: Most datasets ``rgis_cite_datasets`` takes in ``uuids``.
MAX_CITE_UUIDS = 10
#: The longest bad token or argument name echoed back in an error.
_ECHO_CHARS = 40

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I | re.A)
_FIELD_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_YEAR_RE = re.compile(r"^(\d{4})(?:\s*-\s*(\d{4}))?$", re.A)
_PRODUCT_RE = re.compile(r"^[A-Za-z0-9 .'-]{1,40}$")
_UUID_SPLIT = re.compile(r"[\s,;]+")
_STYLES = ("text", "bibtex")
_YEAR_MIN, _YEAR_MAX = 1900, 2100
#: Bidirectional embedding, override and isolate controls (Unicode category Cf).
_BIDI = frozenset("‪‫‬‭‮⁦⁧⁨⁩")

_FOOTER_POLICY = (
    "Licence status for RGIS data is unverified: report each dataset's own use constraints and\n"
    "originators (rgis://guide/data-policy). If the place is a tribal nation's land, follow the\n"
    "data-sovereignty guidance in that guide."
)


@dataclass(frozen=True)
class _Arg:
    name: str
    description: str
    required: bool = False
    max_chars: int = MAX_ARG_CHARS


@dataclass(frozen=True)
class _Prompt:
    name: str
    title: str
    description: str
    arguments: tuple[_Arg, ...]


PROMPTS: tuple[_Prompt, ...] = (
    _Prompt(
        FIND_DATA,
        "Find RGIS data for a place",
        "Walk through finding, inspecting and previewing New Mexico RGIS datasets "
        "for a place (county, tribal area, quad, town or feature) and an optional topic.",
        (
            _Arg(
                "place",
                "A New Mexico place: 'Bernalillo County', 'Zuni', 'Santa Fe', "
                "'quad:Albuquerque West' or 'New Mexico'.",
                required=True,
            ),
            _Arg(
                "topic",
                "What the data is about: 'roads', 'soils', 'flood zones', "
                "'2024 aerial imagery'. Optional.",
            ),
        ),
    ),
    _Prompt(
        SAMPLE_VECTOR,
        "Sample an RGIS vector layer",
        "Find a vector dataset, check its fields and preview a few features with their "
        "attributes from its WFS, for an optional place.",
        (
            _Arg(
                "dataset",
                "A vector dataset: its uuid, its file or layer name ('NM911_Address_202611', "
                "'tl_2020_35_aiannh20') or title words ('road centerlines').",
                required=True,
            ),
            _Arg(
                "place",
                "Where to sample, small enough for a preview (at most 1 degree across): "
                "'Santa Fe', 'Zuni', '35106-A6'. Default: the layer's centre.",
            ),
            _Arg(
                "fields",
                f"Comma-separated attribute names to show (up to {MAX_FIELDS}).",
                max_chars=400,
            ),
        ),
    ),
    _Prompt(
        IMAGERY,
        "Find RGIS imagery for an area",
        "Find aerial imagery and other raster tiles (NAIP, DOQQ, DEM, US Topo) covering a "
        "New Mexico place, with acquisition dates, sizes and a map preview.",
        (
            _Arg(
                "place",
                "A county, tribal area, USGS quad ('35106-A6', 'quad:Albuquerque West') or "
                "town or feature.",
                required=True,
            ),
            _Arg("year", "Acquisition year or range: '2014' or '2011-2020'.", max_chars=20),
            _Arg("product", "Imagery words: 'NAIP', 'DOQQ', 'US Topo', 'DEM'.", max_chars=40),
        ),
    ),
    _Prompt(
        CITE,
        "Cite RGIS datasets",
        "Citations, credit lines and use constraints for RGIS datasets a work used, with "
        "EDAC/RGIS as distributor.",
        (
            _Arg(
                "uuids",
                "RGIS dataset uuids (from rgis_search_datasets), separated by commas, spaces "
                f"or new lines; up to {MAX_CITE_UUIDS}.",
                required=True,
                max_chars=500,
            ),
            _Arg("style", "text (default) or bibtex."),
        ),
    ),
)

_BY_NAME = {p.name: p for p in PROMPTS}


def list_prompts() -> list[t.Prompt]:
    return [
        t.Prompt(
            name=p.name,
            title=p.title,
            description=p.description,
            arguments=[
                t.PromptArgument(name=a.name, description=a.description, required=a.required)
                for a in p.arguments
            ],
        )
        for p in PROMPTS
    ]


def _lit(value: str | list[str]) -> str:
    """A JSON literal for a value placed inside an example tool call."""
    return json.dumps(value, ensure_ascii=False)


def _echo(text: str) -> str:
    return text[:_ECHO_CHARS]


def _bad(message: str, name: str, **details: object) -> ToolError:
    return ToolError("invalid_argument", message, details={"argument": name, **details})


def _validate(prompt: _Prompt, arguments: Mapping[str, str] | None) -> dict[str, str]:
    """Collapsed, checked values of the arguments given; absent or empty ones are left out."""
    given = dict(arguments or {})
    known = [a.name for a in prompt.arguments]
    unknown = sorted(_echo(str(k)) for k in given if k not in known)
    if unknown:
        raise ToolError(
            "invalid_argument",
            f"Unknown argument(s) for {prompt.name}: {', '.join(unknown)}.",
            details={"valid": known},
        )
    values: dict[str, str] = {}
    for arg in prompt.arguments:
        raw = given.get(arg.name)
        value = " ".join(str(raw).split()) if raw is not None else ""
        if not value:
            if arg.required:
                raise _bad(f"{arg.name} is required.", arg.name)
            continue
        if any(unicodedata.category(c) == "Cc" or c in _BIDI for c in value):
            raise _bad(f"{arg.name} holds a control character.", arg.name)
        if len(value) > arg.max_chars:
            raise _bad(
                f"{arg.name} is longer than {arg.max_chars} characters.",
                arg.name,
                max=arg.max_chars,
            )
        values[arg.name] = value
    return values


# ---------------------------------------------------------------- rgis_find_data_for_place


def _find_data_text(place: str, topic: str) -> str:
    want = f"{topic} data" if topic else "data"
    query = f", query={_lit(topic)}" if topic else ""
    return f"""Find New Mexico RGIS {want} for {place}.

Work through these steps with the rgis-mcp tools, keeping requests few (the server allows
1 upstream request per second and 8 per tool call):

1. rgis_resolve_place(name={_lit(place)}). If several candidates come back, pick the one that
   fits the request or ask me. Note its kind and bounding box.
2. rgis_search_datasets(place={_lit(place)}{query}, latest_only=true). Results are ranked by
   how well each dataset's extent fits the place. If nothing useful comes back, try
   rgis_browse_themes to find a folder and search with folder=..., or broaden the words.
   For aerial imagery add data_type="imagery".
3. For the two or three most relevant results, call rgis_get_dataset(uuid=...) to read the
   abstract, time period, services, download links, citation and use constraints. Download
   sizes are not read by default: for a dataset the user may download, call it again with
   include=["metadata", "sizes"] (up to 4 HEAD requests). include replaces the default
   ["metadata"], so keep "metadata" in it; add "fields" the same way for attribute fields.
4. To show the data, use rgis_render_map(uuid=..., place={_lit(place)}) for a picture, or
   rgis_preview_features(uuid=..., place=...) for a few attribute rows (vector only; the
   area must be at most 1 degree across, so use a smaller place or a bbox for large areas).
5. Summarise: what each dataset is, its date, its originator, how to get it (service URLs
   or downloads with their sizes) and how to cite it.

{_FOOTER_POLICY}"""


def _find_data(v: Mapping[str, str]) -> tuple[str, str]:
    place, topic = v["place"], v.get("topic", "")
    description = f"Find RGIS data for {place}" + (f" about {topic}" if topic else "")
    return description, _find_data_text(place, topic)


# ---------------------------------------------------------------- rgis_sample_vector_data


def _fields(text: str) -> list[str]:
    names = [s.strip() for s in text.split(",") if s.strip()]
    bad = next((n for n in names if not _FIELD_RE.match(n)), None)
    if bad is not None:
        raise _bad(
            "fields takes attribute names of letters, digits, '_', '.' and '-' (at most 80 "
            "characters each), separated by commas.",
            "fields",
            input=_echo(bad),
        )
    names = list(dict.fromkeys(names))
    if not 1 <= len(names) <= MAX_FIELDS:
        raise _bad(f"fields takes 1 to {MAX_FIELDS} attribute names.", "fields", max=MAX_FIELDS)
    return names


def _sample(v: Mapping[str, str]) -> tuple[str, str]:
    dataset, place = v["dataset"], v.get("place", "")
    uuid = dataset.lower() if UUID_RE.match(dataset) else None
    if uuid:
        dataset = uuid
    fields = _fields(v["fields"]) if "fields" in v else None
    u = _lit(uuid) if uuid else "..."
    where_in = f" in {place}" if place else ""
    if uuid:
        step1 = f"1. The dataset's uuid is {uuid}."
    else:
        step1 = f"""1. Find the dataset:
   rgis_search_datasets(query={_lit(dataset)}, data_type="vector", limit=5)
   A file or layer name such as NM911_Address_202611 is matched by name in the local index;
   other words go to full-text search. Use the best vector match, or ask me if several fit
   equally. If nothing fits, try fewer words, or rgis_browse_themes and search with
   folder=..."""
    call = f"rgis_preview_features(uuid={u}"
    call += f", place={_lit(place)}" if place else ""
    call += ", limit=10, include_geometry=false"
    call += f", properties={_lit(fields)}" if fields else ""
    call += ")"
    if place:
        area = """   If the place is more than 1 degree across (a large county or the state), the tool
   refuses it: use a smaller place or a bbox inside it (rgis_resolve_place shows boxes)."""
    else:
        area = """   With no area it samples a 0.05-degree box at the layer's centre; if that returns
   nothing, pass a bbox inside the dataset's bbox from step 2."""
    pick = (
        ""
        if fields
        else "\n   Pass properties=[...] with up to 8 informative fields from step 2 rather than all."
    )
    description = f"Sample the RGIS vector dataset {dataset}" + where_in
    text = f"""Show me a sample of the New Mexico RGIS vector dataset {dataset}{where_in}.

Use the rgis-mcp tools and keep requests few (the server allows 1 upstream request per
second and 8 per tool call):

{step1}
2. Read its record:
   rgis_get_dataset(uuid={u}, include=["metadata", "fields"])
   Check that type is "vector" and that services include wfs; if not, say so and offer
   rgis_render_map instead (only vector layers have features to sample). Note the field
   names and types, the abstract, the time period and the use constraints.
3. An attribute table first:
   {call}
{area}{pick}
   where={{"FIELD": "value"}} filters only the fetched page (the result is marked partial);
   GSToRE's WFS cannot filter on the server. Add with_count=true for the number of features
   in the area (one more WFS request; a failed count is only a note, see countStatus).
   If truncated is true the page was full: WFS paging is unavailable upstream, so query the
   boxes in nextBoxes one at a time rather than raising limit. If via is "stream", the WFS
   failed and the features came from the layer's GeoJSON stream, NOT limited to the area
   (areaApplied is false): say so, and pass nextCursor as cursor for more.
4. If the shapes matter, call it again with include_geometry=true, limit=5 and
   coord_precision=5 (the GeoJSON preview is capped at 64 KB by default).
5. Summarise: what one feature represents, a small table of fields with example values,
   the geometry type, how many features came back and whether more exist (truncated, and
   count if asked for), the date and originator, and how to get the whole layer: the WFS
   GetCapabilities URL for QGIS or GDAL (rgis://guide/ogc-cookbook) or the downloads from
   step 2 (ask before reading sizes with include=["metadata", "sizes"]). This is a sample,
   not the dataset.

Some layers describe people or property (NM911 address points, parcels): show only what the
task needs and do not profile individuals. Licence status for RGIS data is unverified:
report the dataset's own use constraints and originators (rgis://guide/data-policy)."""
    return description, text


# ---------------------------------------------------------------- rgis_imagery_for_area


def _years(text: str) -> tuple[int, int]:
    match = _YEAR_RE.match(text)
    first = int(match.group(1)) if match else 0
    last = int(match.group(2) or first) if match else 0
    if not match or not (_YEAR_MIN <= first <= last <= _YEAR_MAX):
        raise _bad(
            f"year takes a year or a range of years from {_YEAR_MIN} to {_YEAR_MAX}: "
            "'2014' or '2011-2020'.",
            "year",
            input=_echo(text),
        )
    return first, last


def _imagery(v: Mapping[str, str]) -> tuple[str, str]:
    place = v["place"]
    years = _years(v["year"]) if "year" in v else None
    product = v.get("product")
    if product is not None and not _PRODUCT_RE.match(product):
        raise _bad(
            "product takes imagery words of letters, digits, spaces, '.', \"'\" and '-'.",
            "product",
            input=_echo(product),
        )
    single = str(years[0]) if years and years[0] == years[1] else None
    year_label = "" if years is None else single if single else f"{years[0]}-{years[1]}"
    words = " ".join(w for w in (single, product) if w)
    if years is None:
        when = ""
    elif single:
        when = f" acquired in {single}"
    else:
        when = f" acquired between {years[0]} and {years[1]}"
    what = f" ({product})" if product else ""
    query = f", query={_lit(words)}" if words else ""
    span = ""
    if years is not None and not single:
        span = f"""
   - The query cannot express a range: search without year words, read each title's year
     and keep {years[0]} to {years[1]}; if too many tiles come back, search one year at a time
     (at most 3 searches)."""
    mosaic_words = "the county or nation name" + (f" and {single}" if single else "")
    description = f"Find RGIS imagery for {place}" + (f", {year_label}" if year_label else "")
    text = f"""Find aerial imagery and raster tiles on New Mexico RGIS covering
{place}{when}{what}.

Background: about 98% of RGIS records are imagery tiles, mostly NAIP and DOQQ quarter-quad
orthophotos plus DEM and US Topo tiles. A tile's name and title carry its quad and
acquisition date, e.g. m_3510659_sw_13_1_20140609, "Albuquerque West, SW, NM, 2014 NAIP".
An imagery search with an area returns only tiles lying entirely inside the area, and RGIS
dates are when a record was added, not when the imagery was flown.

Use the rgis-mcp tools and keep requests few (1 upstream request per second, 8 per tool call):

1. Resolve the place:
   rgis_resolve_place(name={_lit(place)})
   Pick the right candidate (ask me if unsure) and note its box and whether isPoint is true.
2. Search for tiles inside it:
   rgis_search_datasets(place={_lit(place)}, data_type="imagery"{query}, limit=10)
   - For a point place (isPoint true: a town, summit or building) add pad_km=8: the default
     2 km box is smaller than one quarter-quad tile (about 5.5 x 7 km), so no tile lies inside
     it. Use pad_km=15 for whole 7.5-minute quad products such as US Topo.
   - total is how many tiles lie inside the area; a county holds thousands, so narrow with
     words (a year, NAIP) instead of paging. Do not pass latest_only: tiles are not grouped
     into series.{span}
   - Statewide or county mosaics do not lie inside a smaller area. If they are wanted, also
     search without an area, with {mosaic_words} as query words and
     data_type="imagery".
3. For the 1 to 3 tiles that best cover the area and year, call
   rgis_get_dataset(uuid=..., include=["metadata", "sizes"]) for the acquisition period,
   resolution (often in the abstract), originator, services and download sizes. Some
   originals are tens of GB (one NAIP original is 23.7 GB): tell me the size before
   suggesting any download. This server never downloads files.
4. rgis_render_map(uuid=..., width=512) draws the whole tile over its own extent; pass a
   bbox for a closer look.
5. Summarise in a table: title, acquisition date (from the title or metadata, not the date
   added), product, resolution if stated, download formats and sizes, and the WMS
   GetCapabilities URL for QGIS or GDAL (rgis://guide/ogc-cookbook). Raster subsets (WCS)
   are not offered by this server yet.

{_FOOTER_POLICY}"""
    return description, text


# ---------------------------------------------------------------- rgis_cite_datasets


def _uuids(text: str) -> list[str]:
    tokens = [s.lower() for s in _UUID_SPLIT.split(text) if s]
    bad = next((s for s in tokens if not UUID_RE.match(s)), None)
    if bad is not None:
        raise _bad(
            "uuids takes RGIS dataset uuids (36 characters, from rgis_search_datasets).",
            "uuids",
            input=_echo(bad),
        )
    uuids = list(dict.fromkeys(tokens))
    if not 1 <= len(uuids) <= MAX_CITE_UUIDS:
        raise _bad(f"uuids takes 1 to {MAX_CITE_UUIDS} uuids.", "uuids", max=MAX_CITE_UUIDS)
    return uuids


def _cite(v: Mapping[str, str]) -> tuple[str, str]:
    uuids = _uuids(v["uuids"])
    style = v.get("style", "text").lower()
    if style not in _STYLES:
        raise _bad("style is text or bibtex.", "style", valid=list(_STYLES))
    bibtex = ""
    if style == "bibtex":
        bibtex = """
   Also give one BibTeX @misc entry per dataset built only from returned values:
   key rgis_<name>; author = the originators, each organisation in double braces; title;
   year; publisher = {Earth Data Analysis Center, University of New Mexico};
   howpublished = {New Mexico Resource Geographic Information System (RGIS)}; url;
   note = {Accessed <access date>}. Leave a field out rather than guess it."""
    n = len(uuids)
    description = f"Cite {n} RGIS dataset" + ("s" if n > 1 else "")
    listed = "\n".join(f"- {u}" for u in uuids)
    text = f"""Cite these New Mexico RGIS datasets:
{listed}

For each uuid, one at a time, call rgis_get_dataset(uuid="..."). Keep the default
include=["metadata"]: without it the citation lacks the originators and the licence block
lacks the use constraints. Each call makes a few upstream requests at 1 request per second.

Then present:
1. A reference list: each dataset's citation exactly as returned (originators, year, title,
   the RGIS/EDAC distribution statement, URL and access date). Do not shorten or reword it.{bibtex}
2. Credit and constraints per dataset: licence.credit verbatim (keep any credit line the
   originator asks for), useConstraints, accessConstraints and disclaimer. Licence status
   is unverified for all RGIS data: do not name a licence the record does not give
   (rgis://guide/data-policy).
3. One acknowledgement of EDAC/RGIS as the distributor.
4. Problems: any uuid not found; any dataset whose notes say the metadata could not be read
   or fetched, or was skipped (its citation then uses the record's author and the date
   added, so say the year is the date added); any whose recordSource is "index" (a
   fallback: retry later for a full citation).
If a dataset's notes say it concerns tribal lands or peoples, add the CARE-principles
reminder from rgis://guide/data-policy and suggest contacting the nation before publishing."""
    return description, text


# ---------------------------------------------------------------- dispatch

_RENDER: dict[str, Callable[[Mapping[str, str]], tuple[str, str]]] = {
    FIND_DATA: _find_data,
    SAMPLE_VECTOR: _sample,
    IMAGERY: _imagery,
    CITE: _cite,
}


def get_prompt(name: str, arguments: Mapping[str, str] | None = None) -> t.GetPromptResult:
    prompt = _BY_NAME.get(name)
    if prompt is None:
        raise ToolError(
            "not_found",
            f"No prompt named {_echo(name)!r}.",
            details={"available": [p.name for p in PROMPTS]},
        )
    description, text = _RENDER[name](_validate(prompt, arguments))
    return t.GetPromptResult(
        description=description,
        messages=[t.PromptMessage(role="user", content=t.TextContent(type="text", text=text))],
    )


__all__ = ["PROMPTS", "get_prompt", "list_prompts"]
