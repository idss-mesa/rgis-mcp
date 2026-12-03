"""Vendor the STAC JSON Schemas the crosswalk is validated against (tests run offline).

    uv run python scripts/vendor_stac_schemas.py          # LIVE: fetch into tests/schemas/
    uv run python scripts/vendor_stac_schemas.py check    # offline: every $ref resolves

Fetches the STAC 1.1.0 Item schema and the extension schemas the crosswalk declares, then
follows every remote ``$ref`` recursively. Only the hosts below are contacted (never
GSToRE). The PROJJSON schema (proj.org, MIT) comes in through the projection extension.
The files are stored by URL in ``tests/schemas/index.json`` so the validator can
resolve references without the network. STAC schemas are Apache-2.0 (see NOTICE).
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1] / "tests" / "schemas"
SEEDS = (
    "https://schemas.stacspec.org/v1.1.0/item-spec/json-schema/item.json",
    "https://stac-extensions.github.io/projection/v2.0.0/schema.json",
    "https://stac-extensions.github.io/web-map-links/v1.2.0/schema.json",
    "https://stac-extensions.github.io/scientific/v1.0.0/schema.json",
)
HOSTS = {"schemas.stacspec.org", "stac-extensions.github.io", "geojson.org", "proj.org"}


def _refs(node: Any, base: str) -> set[str]:
    out: set[str] = set()
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#"):
            out.add(urldefrag(urljoin(base, ref)).url)
        for value in node.values():
            out |= _refs(value, base)
    elif isinstance(node, list):
        for value in node:
            out |= _refs(value, base)
    return out


def _name(url: str) -> str:
    parts = urlsplit(url)
    digest = hashlib.sha256(url.encode()).hexdigest()[:8]
    return f"{parts.netloc}_{Path(parts.path).stem}_{digest}.json"


def fetch() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    index: dict[str, str] = {}
    queue = list(SEEDS)
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        while queue:
            url = queue.pop(0)
            if url in index:
                continue
            if urlsplit(url).netloc not in HOSTS:
                raise SystemExit(f"refusing to fetch {url}: host not allowed")
            response = client.get(url)
            response.raise_for_status()
            doc = response.json()
            name = _name(url)
            (ROOT / name).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
            index[url] = name
            print(f"  {url}")
            queue += sorted(_refs(doc, url) - set(index))
            time.sleep(0.5)
    (ROOT / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True) + "\n")


def check() -> int:
    index = json.loads((ROOT / "index.json").read_text())
    missing = 0
    for url, name in index.items():
        doc = json.loads((ROOT / name).read_text())
        for ref in sorted(_refs(doc, url)):
            if ref not in index:
                print(f"unresolved $ref {ref} (from {url})")
                missing += 1
    print(f"{len(index)} schemas, {missing} problem(s)")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(check() if sys.argv[1:] == ["check"] else (fetch() or 0))
