"""PLSS legal descriptions to boxes, without I/O beyond the bundled snapshot (v0.2).

The Public Land Survey System divides New Mexico into townships (about 6 x 6 miles,
numbered north or south of a meridian's base line and east or west of the meridian) and
each township into 36 sections of about one square mile. The data is BLM CadNSDI:

* townships: ``PLSSID`` is ``NM`` + meridian code (2) + township number (3) + fraction
  (1) + N/S + range number (3) + fraction (1) + E/W + duplicate code (1), e.g.
  ``NM230100N0040E0`` (T10N R4E, New Mexico Principal Meridian). Their boxes come from
  the bundled ``plss_townships.snapshot.json.gz``, so a township costs no request. It is
  built once by ``scripts/snapshot_static.py refresh plss``, by default from BLM's
  national CadNSDI service (DESIGN.md D20; RGIS's copy, dataset ``c2bc5cff-...``,
  typename ``PLSSTownship``, is the alternative source). The reader does not care which:
  the snapshot's ``source`` and other keys travel in :attr:`PlssTable.meta`;
* sections: dataset ``eab0d833-...`` (typename ``PLSSFirstDivision``); ``FRSTDIVID`` is
  the PLSSID + ``SN`` + the 2-digit section + a duplicate digit, e.g.
  ``NM230100N0040E0SN150``. They are looked up live (:mod:`rgis_mcp.places.plss_wfs`)
  at the position computed here.

Sections are numbered boustrophedon from the north-east corner: the top row is 6 5 4 3 2 1
west to east, the next 7..12, then 18..13, 19..24, 30..25 and 31..36. Aliquot parts
("NE1/4 SW1/4", "NESW", "N2") are computed by halving a section's box and are always
approximate (lots along a township's north and west edges are irregular).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Literal

from rgis_mcp.sanitize import sanitize
from rgis_mcp.snapshots import snapshot, snapshot_exists
from rgis_mcp.textutil import fold

Bbox = tuple[float, float, float, float]

SNAPSHOT_NAME = "plss_townships"
#: BLM CadNSDI 2021 on RGIS (pinned): the ``--plss-source gstore`` build and the fallback
#: ``townshipsDataset`` of ``rgis://reference/plss`` when a snapshot names no dataset.
TOWNSHIP_UUID = "c2bc5cff-3950-4eef-a757-d58f6ef8c596"
TOWNSHIP_LAYER = "PLSSTownship"
SECTION_UUID = "eab0d833-1e19-4c79-8008-ee622983fbe7"
SECTION_LAYER = "PLSSFirstDivision"
DEFAULT_MERIDIAN = "23"

#: BLM principal meridian codes (PRINMERCD) that can occur in New Mexico, with the names
#: accepted for each. The snapshot decides which exist; other codes show as "Meridian NN".
MERIDIANS: dict[str, str] = {
    "23": "New Mexico Principal Meridian",
    "22": "Navajo Meridian",
    "14": "Gila and Salt River Meridian",
    "31": "Ute Meridian",
}
MERIDIAN_SHORT: dict[str, str] = {"23": "NMPM", "22": "Navajo", "14": "G&SRM", "31": "Ute"}

PLSSID_RE = re.compile(r"^NM(\d{2})(\d{3})([0-3])([NS])(\d{3})([0-3])([EW])(\d)$")
FRSTDIVID_RE = re.compile(
    r"^(?P<plssid>NM\d{5}[0-3][NS]\d{3}[0-3][EW]\d)(?P<typ>[A-Z]{2})(?P<no>\d{2})(?P<dup>\d)$"
)
#: Township and range fractions (TWNSHPFRAC/RANGEFRAC codes; 0 = none, assumed).
FRACTIONS: dict[int, str] = {0: "", 1: " 1/4", 2: " 1/2", 3: " 3/4"}
_FRACTION_CODE = {"1/4": 1, "1/2": 2, "3/4": 3}
MAX_NUMBER = 99
MAX_ALIQUOT_PARTS = 2
#: Every box must lie in New Mexico (with a margin).
NM_LIMITS: Bbox = (-109.2, 31.2, -102.9, 37.1)


class PlssError(ValueError):
    """A string that is PLSS-shaped but invalid (section 37, three aliquot levels, ...)."""


@dataclass(frozen=True)
class PlssRef:
    """A parsed PLSS description; ``aliquot`` is in text order (smallest part first)."""

    twp: int
    twp_dir: Literal["N", "S"]
    rng: int
    rng_dir: Literal["E", "W"]
    twp_frac: int = 0
    rng_frac: int = 0
    section: int | None = None
    aliquot: tuple[str, ...] = ()
    meridian: str | None = None
    #: The input was a literal PLSSID (its duplicate code is then fixed).
    plssid: str | None = None
    #: The input was a literal FRSTDIVID with this duplicate digit.
    section_dup: int | None = None
    #: Leftover words ignored with ``kind='plss'`` (sanitized, short).
    ignored: str | None = None

    @property
    def trs_key(self) -> tuple[int, int, str, int, int, str]:
        return (self.twp, self.twp_frac, self.twp_dir, self.rng, self.rng_frac, self.rng_dir)


@dataclass(frozen=True)
class Township:
    plssid: str
    meridian: str
    twp: int
    twp_frac: int
    twp_dir: str
    rng: int
    rng_frac: int
    rng_dir: str
    dup: int
    bbox: Bbox
    #: TWNSHPLAB as served (e.g. "10N 4E"), sanitized.
    label: str = ""

    @property
    def trs_key(self) -> tuple[int, int, str, int, int, str]:
        return (self.twp, self.twp_frac, self.twp_dir, self.rng, self.rng_frac, self.rng_dir)


@dataclass(frozen=True)
class PlssTable:
    """The bundled township snapshot, indexed."""

    by_id: dict[str, Township]
    by_trs: dict[tuple[int, int, str, int, int, str], tuple[Township, ...]]
    retrieved: str
    source: str
    #: Meridian code -> townships in the snapshot.
    meridians: dict[str, int] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ PLSSID codec


def decode_plssid(plssid: str) -> dict[str, Any] | None:
    m = PLSSID_RE.match(plssid)
    if m is None:
        return None
    return {
        "meridian": m[1],
        "twp": int(m[2]),
        "twp_frac": int(m[3]),
        "twp_dir": m[4],
        "rng": int(m[5]),
        "rng_frac": int(m[6]),
        "rng_dir": m[7],
        "dup": int(m[8]),
    }


def encode_plssid(
    meridian: str,
    twp: int,
    twp_dir: str,
    rng: int,
    rng_dir: str,
    *,
    twp_frac: int = 0,
    rng_frac: int = 0,
    dup: int = 0,
) -> str:
    return f"NM{meridian}{twp:03d}{twp_frac}{twp_dir}{rng:03d}{rng_frac}{rng_dir}{dup}"


def section_id(plssid: str, section: int, dup: int = 0) -> str:
    """The FRSTDIVID of a section: ``NM230100N0040E0`` + ``SN`` + ``15`` + ``0``."""
    return f"{plssid}SN{section:02d}{dup}"


def parse_frstdivid(value: str) -> tuple[str, int, int] | None:
    """``(plssid, section, dup)`` of a section FRSTDIVID, else ``None``."""
    m = FRSTDIVID_RE.match(value)
    if m is None or m["typ"] != "SN" or not 1 <= int(m["no"]) <= 36:
        return None
    return m["plssid"], int(m["no"]), int(m["dup"])


def meridian_name(code: str) -> str:
    return MERIDIANS.get(code, f"Meridian {code}")


def trs_label(twp: int, twp_frac: int, twp_dir: str, rng: int, rng_frac: int, rng_dir: str) -> str:
    """``T10N R4E``; a fraction shows as ``T10 1/2N``."""
    return (
        f"T{twp}{FRACTIONS.get(twp_frac, '')}{twp_dir} R{rng}{FRACTIONS.get(rng_frac, '')}{rng_dir}"
    )


def aliquot_label(parts: tuple[str, ...]) -> str:
    """``('NE', 'SW')`` -> ``NE1/4 SW1/4``; halves are ``N1/2``."""
    return " ".join(f"{p}1/4" if len(p) == 2 else f"{p}1/2" for p in parts)


def place_label(
    township: Township, section: int | None = None, aliquot: tuple[str, ...] = ()
) -> str:
    """``T10N R4E S15 NE1/4 SW1/4, New Mexico Principal Meridian``."""
    text = trs_label(*township.trs_key)
    if section is not None:
        text += f" S{section}"
    if aliquot:
        text += f" {aliquot_label(aliquot)}"
    text += f", {meridian_name(township.meridian)}"
    if township.dup:
        text += f" (duplicate survey {township.dup})"
    return text


# ------------------------------------------------------------------ snapshot


def _row_box(values: Any) -> Bbox | None:
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        return None
    try:
        w, s, e, n = (round(float(v), 6) for v in values)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (w, s, e, n)):
        return None
    lw, ls, le, ln = NM_LIMITS
    if not (lw <= w < e <= le and ls <= s < n <= ln):
        return None
    return (w, s, e, n)


def build_table(rows: Any, *, retrieved: str = "", source: str = "") -> PlssTable:
    """Index snapshot rows ``[PLSSID, label, meridian code, w, s, e, n]``; bad rows are
    skipped (the snapshot check refuses them at build time)."""
    by_id: dict[str, Township] = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, list) or len(row) != 7 or not isinstance(row[0], str):
            continue
        decoded = decode_plssid(row[0])
        box = _row_box(row[3:7])
        if decoded is None or box is None:
            continue
        label = sanitize(row[1]) if isinstance(row[1], str) else ""
        by_id[row[0]] = Township(plssid=row[0], bbox=box, label=label[:40], **decoded)
    by_trs: dict[tuple[int, int, str, int, int, str], list[Township]] = {}
    meridians: dict[str, int] = {}
    for twp in by_id.values():
        by_trs.setdefault(twp.trs_key, []).append(twp)
        meridians[twp.meridian] = meridians.get(twp.meridian, 0) + 1
    return PlssTable(
        by_id=by_id,
        by_trs={k: tuple(sorted(v, key=_rank_key)) for k, v in by_trs.items()},
        retrieved=retrieved,
        source=source,
        meridians=dict(sorted(meridians.items())),
    )


def _rank_key(twp: Township) -> tuple[int, int, str]:
    return (twp.meridian != DEFAULT_MERIDIAN, twp.dup, twp.plssid)


@cache
def townships() -> PlssTable | None:
    """The bundled township table, or ``None`` when this build has no snapshot."""
    if not snapshot_exists(SNAPSHOT_NAME):
        return None
    snap = snapshot(SNAPSHOT_NAME)
    table = build_table(snap.data, retrieved=snap.retrieved, source=snap.source)
    meta = {k: v for k, v in snap.meta.items() if k not in ("data",)}
    return PlssTable(
        table.by_id, table.by_trs, table.retrieved, table.source, table.meridians, meta
    )


# ------------------------------------------------------------------ parser

_MERIDIAN_PATTERNS: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (re.compile(r"\bn\s?m\s?p\s?m\b"), "23"),
    (re.compile(r"\bnew mexico(?: principal)?(?: meridian| pm| p m)\b"), "23"),
    (re.compile(r"\bnavajo(?: principal)?(?: meridian| pm)?\b"), "22"),
    (re.compile(r"\bgila (?:and |& ?)?salt river(?: meridian| pm)?\b"), "14"),
    (re.compile(r"\bg ?& ?s ?r ?m\b|\bgsrm\b"), "14"),
    (re.compile(r"\bute(?: principal)?(?: meridian| pm)\b"), "31"),
    (re.compile(r"\b(?:principal meridian|meridian|prin mer|pm)\s*(?:code\s*)?(\d{2})\b"), None),
)
_FRAC = r"(?:\s*(1/4|1/2|3/4))?"
_TOWNSHIP = re.compile(
    r"\b(?:t|tp|tps|twp|tsp|twnshp|township)\s*(\d{1,3})" + _FRAC + r"\s*(n|s|north|south)\b"
)
_RANGE = re.compile(r"\b(?:r|rg|rge|rng|range)\s*(\d{1,3})" + _FRAC + r"\s*(e|w|east|west)\b")
_BARE_TR = re.compile(r"\b(\d{1,3})" + _FRAC + r"\s*(n|s)\s*(\d{1,3})" + _FRAC + r"\s*(e|w)\b")
#: ``(?!\s*/)``: the ``s 1`` of ``s 1/2`` (a south half) is never a section.
_SECTION = re.compile(r"\b(?:s|sec|secs|sect|section)\s*(\d{1,3})\b(?!\s*/)")
_SOUTH_HALF = re.compile(r"s\s*2")
_BARE_NUMBER = re.compile(r"^\s*(\d{1,3})\s*$")
_ALIQUOT_PART = re.compile(r"(ne|nw|se|sw)(?:1/4|/4|4|quarter|qtr)?|(n|s|e|w)(?:1/2|/2|2|half)")
_SPACED_SUFFIX = re.compile(r"\b(ne|nw|se|sw|n|s|e|w) (1/4|/4|1/2|/2|quarter|qtr|half)\b")
_FILLER = frozenset({"of", "the", "in", "and", "nm", "new", "mexico", "county", "plss"})


def _normalize(text: str) -> str:
    s = fold(text.replace("§", " sec ")).replace("⁄", "/")
    s = s.replace(".", "")
    s = re.sub(r"[,;:()\[\]\-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _dir(word: str) -> str:
    return word[0].upper()


def _frac(token: str | None) -> int:
    return _FRACTION_CODE.get(token or "", 0)


def _cut(text: str, m: re.Match[str]) -> str:
    return f"{text[: m.start()]} {text[m.end() :]}"


def _literal(text: str) -> PlssRef | None:
    raw = text.strip().upper()
    if (div := parse_frstdivid(raw)) is not None:
        plssid, sec, dup = div
        decoded = decode_plssid(plssid)
        if decoded is not None:  # always: FRSTDIVID_RE embeds a valid PLSSID
            return _ref_from_decoded(decoded, plssid, section=sec, section_dup=dup)
    decoded = decode_plssid(raw)
    if decoded is None:
        return None
    return _ref_from_decoded(decoded, raw)


def _ref_from_decoded(
    d: dict[str, Any], plssid: str, *, section: int | None = None, section_dup: int | None = None
) -> PlssRef:
    if not (1 <= d["twp"] <= MAX_NUMBER and 1 <= d["rng"] <= MAX_NUMBER):
        raise PlssError("Township and range numbers must be 1 to 99.")
    return PlssRef(
        twp=d["twp"],
        twp_dir=d["twp_dir"],
        rng=d["rng"],
        rng_dir=d["rng_dir"],
        twp_frac=d["twp_frac"],
        rng_frac=d["rng_frac"],
        section=section,
        meridian=d["meridian"],
        plssid=plssid,
        section_dup=section_dup,
    )


def _aliquot(text: str) -> tuple[tuple[str, ...], str]:
    """Aliquot parts found in ``text`` (in text order) and the text without them.

    A word counts only when it is made entirely of parts: ``ne4``, ``nesw``, ``nw4se4``,
    ``e2ne4``, ``n1/2``; ``ne 1/4`` and ``ne quarter`` are joined first.
    """
    joined = _SPACED_SUFFIX.sub(r"\1\2", text)
    parts: list[str] = []
    rest: list[str] = []
    for word in joined.split():
        pos, found = 0, []
        while pos < len(word) and (m := _ALIQUOT_PART.match(word, pos)) is not None:
            found.append((m[1] or m[2]).upper())
            pos = m.end()
        if found and pos == len(word):
            parts += found
        else:
            rest.append(word)
    return tuple(parts), " ".join(rest)


def _pick_section(text: str) -> re.Match[str] | None:
    """The section token: one spelled ``sec``/``section`` wins over a bare ``s`` (``S2``
    may be the south half), else the last ``s<n>`` that is not ``s2`` (when there are
    several)."""
    found = list(_SECTION.finditer(text))
    if not found:
        return None
    worded = [m for m in found if not re.match(r"s\s*\d", m[0])]
    if worded:
        return worded[-1]
    # Several bare tokens: one reading as a south half (``S2``) is the aliquot part.
    sections = [m for m in found if not _SOUTH_HALF.fullmatch(m[0])]
    return (sections or found)[-1]


def parse_plss(text: str, *, strict: bool = False) -> PlssRef | None:
    """Parse a PLSS description; ``None`` when ``text`` is not one.

    Accepted: ``T10N R4E``, ``T10N R4E S15``, ``T 10 N, R 4 E, Sec. 15``, ``Township 10
    North Range 4 East Section 15``, ``10N 4E``, ``T10N R04E S15 NMPM``, a meridian name
    or code, aliquot parts (``NE4``, ``NE1/4 SW1/4``, ``NESW``, ``N2``), a literal PLSSID
    or section FRSTDIVID. Both township and range are required.

    With ``strict`` (``kind='plss'``) an invalid description raises :class:`PlssError`
    and leftover words are kept in :attr:`PlssRef.ignored`; otherwise any leftover or
    invalid part means "not PLSS", so road names ("US 550", "NM 14") never match.
    """
    try:
        return _parse(text, strict=strict)
    except PlssError:
        if strict:
            raise
        return None


def _parse(text: str, *, strict: bool) -> PlssRef | None:
    literal = _literal(text)
    if literal is not None:
        return literal
    s = _normalize(text)
    if not s or len(s) > 160:
        return None
    meridian: str | None = None
    for pattern, code in _MERIDIAN_PATTERNS:
        m = pattern.search(s)
        if m is not None:
            meridian = code or m[1]
            s = _cut(s, m)
            break
    tm, rm = _TOWNSHIP.search(s), None
    if tm is not None:
        s = _cut(s, tm)
        rm = _RANGE.search(s)
    if tm is None or rm is None:
        bare = _BARE_TR.search(s) if tm is None else None
        if bare is None:
            if strict and (tm is not None or _RANGE.search(s) is not None):
                raise PlssError("A PLSS description needs both a township and a range.")
            return None
        s = _cut(s, bare)
        twp, twp_frac, twp_dir = int(bare[1]), _frac(bare[2]), _dir(bare[3])
        rng, rng_frac, rng_dir = int(bare[4]), _frac(bare[5]), _dir(bare[6])
        bare_form = True
    else:
        s = _cut(s, rm)
        twp, twp_frac, twp_dir = int(tm[1]), _frac(tm[2]), _dir(tm[3])
        rng, rng_frac, rng_dir = int(rm[1]), _frac(rm[2]), _dir(rm[3])
        bare_form = False
    if not (1 <= twp <= MAX_NUMBER and 1 <= rng <= MAX_NUMBER):
        raise PlssError("Township and range numbers must be 1 to 99.")
    section: int | None = None
    sm = _pick_section(s)
    if sm is not None:
        section = int(sm[1])
        s = _cut(s, sm)
    aliquot, s = _aliquot(s)
    if section is None and bare_form and (num := _BARE_NUMBER.match(s)) is not None:
        section, s = int(num[1]), ""
    if section is not None and not 1 <= section <= 36:
        raise PlssError(f"Section {section} does not exist; sections are numbered 1 to 36.")
    if aliquot and section is None:
        raise PlssError("Aliquot parts (NE1/4, N1/2) need a section.")
    if len(aliquot) > MAX_ALIQUOT_PARTS:
        raise PlssError("At most two aliquot levels are supported (e.g. 'NE1/4 SW1/4').")
    leftover = " ".join(w for w in s.split() if w not in _FILLER)
    if leftover and not strict:
        return None
    return PlssRef(
        twp=twp,
        twp_dir=twp_dir,  # type: ignore[arg-type]
        rng=rng,
        rng_dir=rng_dir,  # type: ignore[arg-type]
        twp_frac=twp_frac,
        rng_frac=rng_frac,
        section=section,
        aliquot=aliquot,
        meridian=meridian,
        ignored=sanitize(leftover)[:40] or None,
    )


# ------------------------------------------------------------------ geometry


def section_cell_index(section: int) -> tuple[int, int]:
    """``(row from the north, column from the west)``, both 0-5: 1 is NE, 6 NW, 36 SE."""
    if not 1 <= section <= 36:
        raise ValueError("section must be 1-36")
    row, k = divmod(section - 1, 6)
    return row, (5 - k if row % 2 == 0 else k)


def _cell(box: Bbox, row: int, col: int, rows: int = 1, cols: int = 1) -> Bbox:
    w, s, e, n = box
    cw, ch = (e - w) / 6, (n - s) / 6
    return (
        round(w + col * cw, 6),
        round(n - (row + rows) * ch, 6),
        round(w + (col + cols) * cw, 6),
        round(n - row * ch, 6),
    )


def section_cell(township_box: Bbox, section: int) -> Bbox:
    """The section's 1/36 cell of the township box (the approximate section box)."""
    row, col = section_cell_index(section)
    return _cell(township_box, row, col)


def section_probe_box(township_box: Bbox, section: int) -> Bbox:
    """The central third of the section's cell: it hits the section, not its neighbours."""
    w, s, e, n = section_cell(township_box, section)
    dx, dy = (e - w) / 3, (n - s) / 3
    return (round(w + dx, 6), round(s + dy, 6), round(e - dx, 6), round(n - dy, 6))


def section_window_box(township_box: Bbox, section: int) -> Bbox:
    """The 3 x 3 cells around the section's cell, clamped to the township."""
    row, col = section_cell_index(section)
    r0, c0 = max(row - 1, 0), max(col - 1, 0)
    r1, c1 = min(row + 1, 5), min(col + 1, 5)
    return _cell(township_box, r0, c0, r1 - r0 + 1, c1 - c0 + 1)


def aliquot_box(box: Bbox, parts: tuple[str, ...]) -> Bbox:
    """Halve ``box`` for each part, applied right to left (``('NE', 'SW')`` is the NE
    quarter of the SW quarter)."""
    for part in reversed(parts):
        w, s, e, n = box
        mx, my = (w + e) / 2, (s + n) / 2
        box = {
            "NE": (mx, my, e, n),
            "NW": (w, my, mx, n),
            "SE": (mx, s, e, my),
            "SW": (w, s, mx, my),
            "N": (w, my, e, n),
            "S": (w, s, e, my),
            "E": (mx, s, e, n),
            "W": (w, s, mx, n),
        }[part]
    return (round(box[0], 6), round(box[1], 6), round(box[2], 6), round(box[3], 6))


# ------------------------------------------------------------------ townships


@dataclass(frozen=True)
class TownshipMatch:
    township: Township
    confidence: float


def match_townships(table: PlssTable, ref: PlssRef) -> tuple[list[TownshipMatch], list[str]]:
    """The snapshot townships ``ref`` names, best first, and notes (0 requests)."""
    notes: list[str] = []
    label = trs_label(*ref.trs_key)
    if ref.plssid is not None:
        twp = table.by_id.get(ref.plssid)
        if twp is None:
            notes.append(_missing(table, ref.plssid))
            return [], notes
        return [TownshipMatch(twp, 1.0)], notes
    found = list(table.by_trs.get(ref.trs_key, ()))
    if ref.meridian is not None:
        if ref.meridian not in table.meridians:
            names = ", ".join(f"{meridian_name(c)} ({c})" for c in table.meridians)
            notes.append(
                f"{meridian_name(ref.meridian)} has no townships in the PLSS snapshot; "
                f"it has: {names}."
            )
            return [], notes
        found = [t for t in found if t.meridian == ref.meridian]
    if not found:
        notes.append(_missing(table, label))
        return [], notes
    wanted = ref.meridian or DEFAULT_MERIDIAN
    out = []
    for twp in found:
        conf = (1.0 if twp.meridian == wanted else 0.8) - (0.1 if twp.dup else 0.0)
        out.append(TownshipMatch(twp, round(conf, 2)))
    out.sort(key=lambda m: (-m.confidence, m.township.plssid))
    others = {m.township.meridian for m in out}
    if ref.meridian is None and len(others) > 1:
        notes.append(
            f"{label} exists under {len(others)} meridians; add 'NMPM' or 'Navajo' to choose."
        )
    return out, notes


def _missing(table: PlssTable, what: str) -> str:
    return (
        f"{what} is not a New Mexico PLSS township in the bundled BLM CadNSDI township "
        f"snapshot ({table.retrieved})."
    )


__all__ = [
    "DEFAULT_MERIDIAN",
    "MERIDIANS",
    "SECTION_LAYER",
    "SECTION_UUID",
    "SNAPSHOT_NAME",
    "TOWNSHIP_LAYER",
    "TOWNSHIP_UUID",
    "PlssError",
    "PlssRef",
    "PlssTable",
    "Township",
    "TownshipMatch",
    "aliquot_box",
    "aliquot_label",
    "build_table",
    "decode_plssid",
    "encode_plssid",
    "match_townships",
    "meridian_name",
    "parse_frstdivid",
    "parse_plss",
    "place_label",
    "section_cell",
    "section_cell_index",
    "section_id",
    "section_probe_box",
    "section_window_box",
    "townships",
    "trs_label",
]
