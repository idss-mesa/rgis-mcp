"""The bundled GSToRE snapshots in ``resources_static/`` (built by ``scripts/snapshot_static.py``).

They are the offline fallbacks of DESIGN.md section 5 and the only source of tribal-area
extents (no gazetteer has them, RESEARCH.md E11) and PLSS township boxes. Tools that
serve them say so and give the retrieval date.

A snapshot is ``{name}.snapshot.json`` or, gzipped, ``{name}.snapshot.json.gz``.
Optional snapshots (``plss_townships``) may be absent from a build: check
:func:`snapshot_exists` first.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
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
    #: The document's other top-level keys (``dataset``, ``query``, counts, ...).
    meta: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def snapshot_path(name: str) -> Path | None:
    """The file of snapshot ``name`` (plain or gzipped), or ``None`` when absent."""
    for suffix in (".snapshot.json", ".snapshot.json.gz"):
        path = STATIC_DIR / f"{name}{suffix}"
        if path.is_file():
            return path
    return None


def snapshot_exists(name: str) -> bool:
    return snapshot_path(name) is not None


@cache
def snapshot(name: str) -> Snapshot:
    """``folders``, ``categories``, ``counties``, ``tribal`` or ``plss_townships``
    (read once per process). Raises :class:`FileNotFoundError` when absent."""
    path = snapshot_path(name)
    if path is None:
        raise FileNotFoundError(f"no bundled snapshot {name!r}")
    raw = path.read_bytes()
    text = (gzip.decompress(raw) if path.suffix == ".gz" else raw).decode("utf-8")
    doc = json.loads(text)
    meta = {k: v for k, v in doc.items() if k not in ("data", "retrieved", "source")}
    return Snapshot(
        name, doc["data"], str(doc.get("retrieved", "")), str(doc.get("source", "")), meta
    )


__all__ = ["STATIC_DIR", "Snapshot", "snapshot", "snapshot_exists", "snapshot_path"]
