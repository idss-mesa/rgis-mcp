"""Text helpers shared by places, themes and the local index (pure stdlib).

GSToRE's gazetteers find nothing for accented input ("Española", "Doña Ana"; RESEARCH.md
E11), so every name is accent-folded before it is sent or compared.
"""

from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[a-z0-9]+")
_SPACES = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    """``"Española, Doña Ana"`` -> ``"Espanola, Dona Ana"`` (case kept)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def fold(text: str) -> str:
    """Accent-free, case-folded, single-spaced text for comparisons."""
    return _SPACES.sub(" ", strip_accents(text).casefold()).strip()


def words(text: str) -> list[str]:
    """Folded alphanumeric words: ``"NM911_Address-Points"`` -> ``["nm911", "address", "points"]``."""
    return _WORD.findall(fold(text).replace("_", " "))


def matches_all_words(needle: str, *haystacks: str) -> bool:
    """True when every word of ``needle`` starts a word of some haystack."""
    wanted = words(needle)
    if not wanted:
        return False
    have = [w for text in haystacks for w in words(text)]
    return all(any(h.startswith(w) for h in have) for w in wanted)


__all__ = ["fold", "matches_all_words", "strip_accents", "words"]
