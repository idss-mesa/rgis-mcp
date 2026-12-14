#!/usr/bin/env python3
"""Generate docs/llms.txt and docs/llms-full.txt from the rgis-mcp OKF bundle.

llms.txt       A linked outline of the site (the llmstxt.org convention): every page with
               its frontmatter description, grouped by section, with absolute URLs built
               from ``site_url`` in mkdocs.yml.
llms-full.txt  The whole corpus as Markdown, frontmatter included, each page prefixed by
               ``---8<--- <url>``, so an agent can read the bundle in one file.

Both files live in docs/ so the build serves them at the site root. They are committed;
``--check`` (run by the tests and by docs.yml) fails when they drift from the pages.

Sections follow ``SECTION_ORDER`` and pages the mkdocs.yml nav; a directory missing from it is still included, after
the listed ones, so a new section can never drop out of llms.txt silently. Pages at the
root of docs/ other than index.md and log.md are listed under "More".

Run it after the other generators (gen_tools_reference, gen_config_reference and
gen_resource_docs), because llms-full.txt includes their output.

Adapted from idss-mesa/ameriflux-mcp ``scripts/gen_llms_txt.py`` (MIT; see NOTICE).
Needs only the standard library and the rgis_mcp package's dependencies (PyYAML).

Usage: python scripts/gen_llms_txt.py [--check]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
LLMS = DOCS / "llms.txt"
LLMS_FULL = DOCS / "llms-full.txt"

SECTION_ORDER = ["getting-started", "tools", "guides", "about"]
#: Directories under docs/ that hold site assets, not pages.
NON_PAGE_DIRS = frozenset({"assets", "stylesheets"})

INTRO = (
    "> rgis-mcp is a Model Context Protocol (MCP 2026-07-28) server for RGIS, New Mexico's "
    "Resource Geographic Information System clearinghouse run by the Earth Data Analysis "
    "Center (EDAC) at the University of New Mexico (EDAC GSToRE v3 API, keyless, "
    "read-only). It is an independent client by IDSS-MESA at UNM, not operated or endorsed "
    "by EDAC. Agents resolve New Mexico places (counties, tribal areas, USGS quads, GNIS "
    "names), browse the theme tree, search about 91,600 datasets, read metadata, citations "
    "and STAC 1.1 Items, render WMS maps and preview WFS features. The docs cover "
    "installation, stdio and HTTP clients, configuration, each tool, the data policy "
    "(licence unverified; tribal data and the CARE principles), the STAC crosswalk and the "
    "network-politeness rules. The source is an Open Knowledge Format (OKF v0.2) bundle: "
    "every page carries YAML frontmatter with type, provenance (generated, sources) and "
    "lifecycle (status, stale_after) fields."
)


class _MkdocsLoader(yaml.SafeLoader):
    """SafeLoader that reads mkdocs.yml's ``!!python/name:`` tags as None."""


_MkdocsLoader.add_multi_constructor("tag:yaml.org,2002:python/", lambda _l, _s, _n: None)


def mkdocs_config() -> dict[str, Any]:
    """mkdocs.yml as a dict (``!!python/name:`` tags become None)."""
    data = yaml.load((ROOT / "mkdocs.yml").read_text(encoding="utf-8"), Loader=_MkdocsLoader)  # noqa: S506
    return data if isinstance(data, dict) else {}


def site_url() -> str:
    return str(mkdocs_config().get("site_url") or "/").rstrip("/") + "/"


def frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def nav_order() -> dict[str, int]:
    """Position of each page in the mkdocs.yml nav (pages keep the site's order)."""
    nav = mkdocs_config()["nav"]
    out: dict[str, int] = {}

    def walk(node: object) -> None:
        if isinstance(node, str):
            out.setdefault(node, len(out))
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)

    walk(nav)
    return out


def page_url(base: str, rel: Path) -> str:
    """The pretty URL of a page (``a/b.md`` -> ``<base>a/b/``)."""
    if rel.name == "index.md":
        tail = "" if str(rel.parent) == "." else rel.parent.as_posix() + "/"
    else:
        tail = rel.with_suffix("").as_posix() + "/"
    return base + tail


def section_heading(section_dir: Path) -> str:
    idx = section_dir / "index.md"
    if idx.exists():
        for line in idx.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    return section_dir.name.replace("-", " ").capitalize()


def sections() -> list[tuple[str, list[Path]]]:
    """``(heading, pages)`` in site order; every page directory is included."""
    dirs = [d for d in sorted(DOCS.iterdir()) if d.is_dir() and d.name not in NON_PAGE_DIRS]
    ordered = [DOCS / s for s in SECTION_ORDER if (DOCS / s).is_dir()]
    ordered += [d for d in dirs if d not in ordered]
    order = nav_order()

    def key(path: Path) -> tuple[int, str]:
        rel = path.relative_to(DOCS).as_posix()
        return (order.get(rel, len(order)), rel)

    out: list[tuple[str, list[Path]]] = []
    for sdir in ordered:
        pages = sorted((p for p in sdir.rglob("*.md") if p.name != "index.md"), key=key)
        if pages:
            out.append((section_heading(sdir), pages))
    root_pages = sorted(
        (p for p in DOCS.glob("*.md") if p.name not in ("index.md", "log.md")), key=key
    )
    if root_pages:
        out.append(("More", root_pages))
    return out


def _entry(base: str, path: Path) -> str:
    fm = frontmatter(path)
    url = page_url(base, path.relative_to(DOCS))
    title = fm.get("title") or path.stem.replace("-", " ").capitalize()
    desc = " ".join(str(fm.get("description", "")).split())
    suffix = ""
    if fm.get("status") == "deprecated":
        suffix = " (deprecated; kept for history)"
    elif fm.get("status") == "draft":
        suffix = " (draft)"
    return f"- [{title}]({url}): {desc}{suffix}"


def render() -> tuple[str, str]:
    """``(llms.txt, llms-full.txt)`` as strings. Deterministic."""
    base = site_url()
    lines = [
        "# rgis-mcp documentation",
        "",
        INTRO,
        "",
        f"Full corpus for ingestion: {base}llms-full.txt",
        "",
        "Every page's Markdown source (OKF frontmatter included) is served at its URL plus "
        f"`index.md`, for example {base}getting-started/install/index.md. Agent guide: "
        f"{base}about/ai-agents/",
        "",
        "If you want New Mexico geospatial data rather than documentation, connect to the "
        "rgis-mcp server itself (stdio, or Streamable HTTP at /mcp), read the resource "
        "rgis://guide/agent-workflow first and call its tools; the agent guide explains how.",
        "",
    ]
    full = [
        "# rgis-mcp documentation: full corpus",
        "",
        "Each page below begins with its canonical URL followed by its original Markdown, "
        "OKF frontmatter included.",
        "",
    ]
    root = DOCS / "index.md"
    if root.exists():
        full += [f"---8<--- {base}", "", root.read_text(encoding="utf-8").rstrip(), ""]
    for heading, pages in sections():
        lines += [f"## {heading}", ""]
        for path in pages:
            lines.append(_entry(base, path))
            url = page_url(base, path.relative_to(DOCS))
            full += [f"---8<--- {url}", "", path.read_text(encoding="utf-8").rstrip(), ""]
        lines.append("")
    lines += [
        "## Meta",
        "",
        f"- [Documentation update log]({base}log/): dated history of changes to this bundle.",
        "",
    ]
    log = DOCS / "log.md"
    if log.exists():
        full += [f"---8<--- {base}log/", "", log.read_text(encoding="utf-8").rstrip(), ""]
    return "\n".join(lines).rstrip() + "\n", "\n".join(full).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if a file is stale")
    args = parser.parse_args(argv)
    llms, full = render()
    targets = ((LLMS, llms), (LLMS_FULL, full))
    stale = [p for p, text in targets if not p.exists() or p.read_text(encoding="utf-8") != text]
    if args.check:
        if stale:
            names = ", ".join(str(p.relative_to(ROOT)) for p in stale)
            print(f"out of date: {names}; run: uv run python scripts/gen_llms_txt.py")
            return 1
        print("docs/llms.txt and docs/llms-full.txt are up to date")
        return 0
    for path, text in targets:
        path.write_text(text, encoding="utf-8")
    pages = sum(len(p) for _, p in sections())
    print(f"llms.txt: {pages} pages indexed; llms-full.txt: {len(full.encode()) // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
