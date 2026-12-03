"""The dataset citation text shared by ``rgis_get_dataset`` and the STAC crosswalk (pure, D8).

The caller passes strings that have already been cleaned (``rgis_mcp.sanitize.sanitize``
on the server); this module never sees raw upstream text and imports only the stdlib.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

#: Originators named before "et al.".
MAX_NAMED_ORIGINATORS = 3
DISTRIBUTOR = (
    "Distributed by the New Mexico Resource Geographic Information System (RGIS), "
    "Earth Data Analysis Center, University of New Mexico."
)


def build_citation(
    *,
    originators: Sequence[str],
    year: str | None,
    title: str,
    url: str,
    accessed: dt.date,
) -> str:
    """``"<who> (<year>). <title>. Distributed by ... <url> (accessed <date>)."``

    ``who`` is the first three originators joined with ", ", followed by ", et al." when
    there are more. A missing ``who`` or ``year`` drops its part of the lead; a ``who``
    that already ends in a period (``et al.``) gets no second one.
    """
    who = ", ".join(originators[:MAX_NAMED_ORIGINATORS])
    if len(originators) > MAX_NAMED_ORIGINATORS:
        who += ", et al."
    if who and year:
        lead = f"{who} ({year}). "
    elif who:
        # "A, B, C, et al." already ends in a period: no second one.
        lead = who + ("" if who.endswith(".") else ".") + " "
    elif year:
        lead = f"({year}). "
    else:
        lead = ""
    return f"{lead}{title}. {DISTRIBUTOR} {url} (accessed {accessed.isoformat()})."


__all__ = ["DISTRIBUTOR", "MAX_NAMED_ORIGINATORS", "build_citation"]
