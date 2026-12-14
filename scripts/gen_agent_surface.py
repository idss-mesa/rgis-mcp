#!/usr/bin/env python3
"""Post-build step: make the rendered rgis-mcp site readable by AI agents.

Run it after ``zensical build --clean --strict``. It:

1. Mirrors every source Markdown page, OKF v0.2 frontmatter intact, into the built site
   at the page's pretty URL plus ``index.md``:
       docs/a/b.md      -> site/a/b/index.md
       docs/a/index.md  -> site/a/index.md
   so an agent turns any page URL into its Markdown by appending ``index.md``.
2. Adds to each page's <head> a ``<link rel="alternate" type="text/markdown">`` to that
   mirror and ``okf:*`` meta tags (type, status, trust-tier, generated-at, generated-by,
   stale-after).
3. Writes robots.txt with the sitemap, llms.txt, llms-full.txt, the Markdown-mirror
   convention and the agent guide.
4. Deletes the empty objects.inv stub the build emits.

``--check`` verifies an already post-processed site (mirrors, head links, robots.txt)
without changing it. The base URL comes from ``site_url`` in mkdocs.yml.

Adapted from idss-mesa/ameriflux-mcp ``scripts/postbuild_agent_surface.py`` (MIT; see
NOTICE). Needs only the standard library and PyYAML (an rgis_mcp dependency). It writes
only inside the site directory and makes no network request.

Usage: python scripts/gen_agent_surface.py [--check] [site_dir]
"""

from __future__ import annotations

import argparse
import html
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
NON_PAGE_DIRS = frozenset({"assets", "stylesheets"})
MD_LINK = 'rel="alternate" type="text/markdown"'

AI_AGENTS = (
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-User",
    "Claude-SearchBot",
    "Google-Extended",
    "GoogleOther",
    "PerplexityBot",
    "Applebot-Extended",
    "CCBot",
    "cohere-ai",
    "meta-externalagent",
    "Amazonbot",
    "DuckAssistBot",
    "MistralAI-User",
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
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", path.read_text(encoding="utf-8"), re.DOTALL)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def trust_tier(fm: dict[str, Any]) -> str:
    """OKF section 5.3: unverified, machine-confirmed or human-reviewed."""
    verified = fm.get("verified")
    if not verified:
        return "unverified"
    entries = verified if isinstance(verified, list) else [verified]
    actors = [str(e.get("by", "")) for e in entries if isinstance(e, dict)]
    if any(a.startswith("human:") for a in actors):
        return "human-reviewed"
    return "machine-confirmed" if actors else "unverified"


def head_block(fm: dict[str, Any]) -> str:
    lines = [f'<link {MD_LINK} title="Markdown source (OKF v0.2 frontmatter)" href="index.md">']

    def meta(name: str, value: Any) -> None:
        if value:
            lines.append(f'<meta name="{name}" content="{html.escape(str(value), quote=True)}">')

    if fm:
        meta("okf:type", fm.get("type"))
        meta("okf:status", fm.get("status", "stable"))
        meta("okf:trust-tier", trust_tier(fm))
        gen = fm.get("generated") or {}
        if isinstance(gen, dict):
            meta("okf:generated-at", gen.get("at"))
            meta("okf:generated-by", gen.get("by"))
        meta("okf:stale-after", fm.get("stale_after"))
    return "\n".join(lines) + "\n"


def pages() -> list[Path]:
    """Every Markdown page under docs/, relative to it."""
    return [
        p.relative_to(DOCS)
        for p in sorted(DOCS.rglob("*.md"))
        if p.relative_to(DOCS).parts[0] not in NON_PAGE_DIRS
    ]


def dest_for(rel: Path, site: Path) -> Path:
    if rel.name == "index.md":
        return site / rel
    return site / rel.parent / rel.stem / "index.md"


def robots(base: str) -> str:
    agents = "".join(f"User-agent: {a}\nAllow: /\n\n" for a in AI_AGENTS)
    return (
        f"# rgis-mcp documentation: {base}\n"
        "# Published for people and for AI agents.\n"
        "User-agent: *\n"
        "Allow: /\n"
        "\n" + agents + f"Sitemap: {base}sitemap.xml\n"
        "\n"
        "# AI agents:\n"
        f"#   Outline:            {base}llms.txt\n"
        f"#   Full corpus:        {base}llms-full.txt\n"
        "#   Markdown of a page: append `index.md` to its URL (OKF v0.2 frontmatter).\n"
        f"#   Agent guide:        {base}about/ai-agents/\n"
        "#   For New Mexico geospatial data, connect to the rgis-mcp server (stdio or\n"
        "#   Streamable HTTP) instead of scraping these pages.\n"
    )


def apply(site: Path) -> tuple[int, int]:
    """Post-process ``site`` in place; returns (mirrored, annotated). Idempotent."""
    inv = site / "objects.inv"
    if inv.exists() and inv.stat().st_size == 0:
        inv.unlink()
    fms: dict[Path, dict[str, Any]] = {}
    for rel in pages():
        dest = dest_for(rel, site)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DOCS / rel, dest)
        fms[dest.parent.resolve()] = frontmatter(DOCS / rel)
    annotated = 0
    for page in sorted(site.rglob("index.html")):
        fm = fms.get(page.parent.resolve())
        if fm is None:
            continue
        text = page.read_text(encoding="utf-8")
        if MD_LINK in text:
            continue
        page.write_text(text.replace("</head>", head_block(fm) + "</head>", 1), encoding="utf-8")
        annotated += 1
    (site / "robots.txt").write_text(robots(site_url()), encoding="utf-8")
    return len(fms), annotated


def check(site: Path) -> list[str]:
    """Problems with an already post-processed ``site`` (empty when it is complete)."""
    problems: list[str] = []
    for rel in pages():
        dest = dest_for(rel, site)
        if not dest.exists():
            problems.append(f"missing Markdown mirror {dest.relative_to(site)}")
        elif dest.read_bytes() != (DOCS / rel).read_bytes():
            problems.append(f"stale Markdown mirror {dest.relative_to(site)}")
        page = dest.parent / "index.html"
        if page.exists() and MD_LINK not in page.read_text(encoding="utf-8"):
            problems.append(f"no Markdown alternate link in {page.relative_to(site)}")
    robots_txt = site / "robots.txt"
    if not robots_txt.exists() or robots_txt.read_text(encoding="utf-8") != robots(site_url()):
        problems.append("robots.txt missing or stale")
    for name in ("llms.txt", "llms-full.txt"):
        if not (site / name).exists():
            problems.append(f"{name} missing from the site root")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("site", nargs="?", default=str(ROOT / "site"), help="built site dir")
    parser.add_argument("--check", action="store_true", help="verify without changing")
    args = parser.parse_args(argv)
    site = Path(args.site)
    if not site.is_dir():
        print(f"error: {site} not found; run `zensical build` first", file=sys.stderr)
        return 2
    if args.check:
        problems = check(site)
        for p in problems:
            print(f"ERROR {p}")
        print(f"agent surface: {len(problems)} problem(s)")
        return 1 if problems else 0
    mirrored, annotated = apply(site)
    print(f"agent surface: mirrored {mirrored} pages, annotated {annotated}, wrote robots.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
