"""The bundled GSToRE snapshots in ``resources_static/`` (built by ``scripts/snapshot_static.py``).

They are the offline fallbacks of DESIGN.md section 5 and the only source of tribal-area
extents (no gazetteer has them, RESEARCH.md E11). Tools that serve them say so and give
the retrieval date.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

STATIC_DIR = Path(__file__).parent / "resources_static"


@dataclass(frozen=True)
class Snapshot:
    name: str
    data: Any
    retrieved: str
    source: str


@cache
def snapshot(name: str) -> Snapshot:
    """``folders``, ``categories``, ``counties`` or ``tribal`` (read once per process)."""
    doc = json.loads((STATIC_DIR / f"{name}.snapshot.json").read_text(encoding="utf-8"))
    return Snapshot(name, doc["data"], str(doc.get("retrieved", "")), str(doc.get("source", "")))


__all__ = ["STATIC_DIR", "Snapshot", "snapshot"]
