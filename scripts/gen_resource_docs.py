#!/usr/bin/env python3
"""Render the resource and prompt table and the guide mirrors of the docs site.

1. Writes a table of every resource, resource template and prompt the server lists
   (``resources.list_resources()``, ``resources.list_resource_templates()`` and
   ``prompts.list_prompts()``) between the ``BEGIN GENERATED RESOURCES`` and
   ``END GENERATED RESOURCES`` markers in ``docs/tools/resources-and-prompts.md``.
2. Copies each bundled Markdown resource in ``src/rgis_mcp/resources_static/`` into the
   page that mirrors it, between ``BEGIN GENERATED GUIDE <file>`` and
   ``END GENERATED GUIDE``. The only change is that ATX headings outside fenced code
   blocks move down one level, so the page keeps its own H1.

The frontmatter and the hand-written text outside the markers are never touched.
Offline and deterministic; needs only the standard library and the rgis_mcp package.

Usage: python scripts/gen_resource_docs.py [--check]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
STATIC = ROOT / "src" / "rgis_mcp" / "resources_static"
sys.path.insert(0, str(ROOT / "src"))

from rgis_mcp import prompts, resources  # noqa: E402

TABLE_PAGE = DOCS / "tools" / "resources-and-prompts.md"
TABLE_BEGIN = "<!-- BEGIN GENERATED RESOURCES (scripts/gen_resource_docs.py; do not edit) -->"
TABLE_END = "<!-- END GENERATED RESOURCES -->"
GUIDE_END = "<!-- END GENERATED GUIDE -->"

#: Bundled Markdown resource -> the docs page that mirrors it.
GUIDE_PAGES: dict[str, Path] = {
    "agent-workflow.md": DOCS / "guides" / "agent-workflow.md",
    "data-policy.md": DOCS / "guides" / "data-policy.md",
    "ogc-cookbook.md": DOCS / "guides" / "ogc-cookbook.md",
    "search-parameters.md": DOCS / "tools" / "search-parameters.md",
}

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_ATX = re.compile(r"^(#{1,5})(\s)")


def guide_begin(name: str) -> str:
    return f"<!-- BEGIN GENERATED GUIDE {name} (scripts/gen_resource_docs.py; do not edit) -->"


def _cell(text: Any) -> str:
    return " ".join(str(text or "").replace("|", "\\|").split())


def demote(markdown: str) -> str:
    """Move every ATX heading outside fenced code down one level."""
    out: list[str] = []
    fence: str | None = None
    for line in markdown.splitlines():
        m = _FENCE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker[0] * len(marker)
            elif line.strip().startswith(fence):
                fence = None
            out.append(line)
            continue
        out.append(_ATX.sub(r"#\1\2", line) if fence is None else line)
    return "\n".join(out).rstrip() + "\n"


def render_table() -> str:
    """The resources, templates and prompts block, markers included."""
    lines = [
        TABLE_BEGIN,
        "",
        "**Resources** (no upstream request)",
        "",
        "| URI | Title | MIME type | Description |",
        "| --- | --- | --- | --- |",
    ]
    for res in resources.list_resources():
        lines.append(
            f"| `{res.uri}` | {_cell(res.title)} | `{res.mime_type}` | {_cell(res.description)} |"
        )
    lines += [
        "",
        "**Resource templates** (each runs `rgis_get_dataset`, so it makes upstream requests)",
        "",
        "| URI template | Title | MIME type | Description |",
        "| --- | --- | --- | --- |",
    ]
    for tpl in resources.list_resource_templates():
        lines.append(
            f"| `{tpl.uri_template}` | {_cell(tpl.title)} | `{tpl.mime_type}` | "
            f"{_cell(tpl.description)} |"
        )
    lines += [
        "",
        "**Prompts**",
        "",
        "| Prompt | Title | Arguments | Description |",
        "| --- | --- | --- | --- |",
    ]
    for prompt in prompts.list_prompts():
        args = "<br>".join(
            f"`{a.name}`{' (required)' if a.required else ''}: {_cell(a.description)}"
            for a in prompt.arguments or []
        )
        lines.append(
            f"| `{prompt.name}` | {_cell(prompt.title)} | {args or 'none'} | "
            f"{_cell(prompt.description)} |"
        )
    lines += ["", TABLE_END]
    return "\n".join(lines)


def render_guide(name: str) -> str:
    """The mirror block for one bundled resource file, markers included."""
    text = (STATIC / name).read_text(encoding="utf-8")
    return f"{guide_begin(name)}\n\n{demote(text)}\n{GUIDE_END}"


def _splice(text: str, begin: str, end: str, block: str, page: Path) -> str:
    start = text.find(begin)
    stop = text.find(end, start + len(begin)) if start >= 0 else -1
    if start < 0 or stop < 0:
        raise ValueError(f"markers missing in {page.relative_to(ROOT)}")
    return text[:start] + block + text[stop + len(end) :]


def render() -> dict[Path, str]:
    """Every target page's new text, keyed by path. Deterministic."""
    out: dict[Path, str] = {}
    page_text = TABLE_PAGE.read_text(encoding="utf-8")
    out[TABLE_PAGE] = _splice(page_text, TABLE_BEGIN, TABLE_END, render_table(), TABLE_PAGE)
    for name, page in GUIDE_PAGES.items():
        current = out.get(page) or page.read_text(encoding="utf-8")
        out[page] = _splice(current, guide_begin(name), GUIDE_END, render_guide(name), page)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if a page is stale")
    args = parser.parse_args(argv)
    try:
        pages = render()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    stale = [p for p, text in pages.items() if p.read_text(encoding="utf-8") != text]
    if args.check:
        if stale:
            names = ", ".join(str(p.relative_to(ROOT)) for p in stale)
            print(f"out of date: {names}; run: uv run python scripts/gen_resource_docs.py")
            return 1
        print("resource table and guide mirrors are up to date")
        return 0
    for page in stale:
        page.write_text(pages[page], encoding="utf-8")
    print(f"resource docs: {len(pages)} pages checked, {len(stale)} rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main())
