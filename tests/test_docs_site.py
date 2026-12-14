"""The documentation site is current, complete, valid OKF v0.2 and free of leaks.

Hermetic: no network, no Zensical, no upstream fixtures. The generators run offline from
the registry, config, resources and prompts, so every other workstream that adds a tool,
setting, resource, prompt, error code or page has to document it here too.
"""

from __future__ import annotations

import datetime
import importlib.util
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, get_args

import pytest
import yaml

import rgis_mcp.tools  # noqa: F401  (registers every tool)
from rgis_mcp import errors, prompts, resources, sanitize
from rgis_mcp.config import Config
from rgis_mcp.crosswalk import stac
from rgis_mcp.registry import get_registered_tools

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
GENERATORS = ("gen_tools_reference", "gen_config_reference", "gen_resource_docs", "gen_llms_txt")
NON_PAGE_DIRS = {"assets", "stylesheets"}
RESERVED = {"index.md", "log.md"}
TYPES = {"Guide", "Tutorial", "Reference", "Policy", "MCP Tool Reference"}
ACTOR_RE = re.compile(r"^(human:.+|process:.+|[\w.-]+/[\w.-]+)$")
DATE_HEADING_RE = re.compile(r"^##\s+\d{4}-\d{2}-\d{2}\s*$")
FRONT_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
GENERATED_BLOCK = re.compile(r"<!-- BEGIN GENERATED .*?<!-- END GENERATED [A-Z]+ -->", re.DOTALL)
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args], cwd=ROOT, capture_output=True, text=True, check=False
    )


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_docs_{name}", ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pages() -> list[Path]:
    return [
        p for p in sorted(DOCS.rglob("*.md")) if p.relative_to(DOCS).parts[0] not in NON_PAGE_DIRS
    ]


def _frontmatter(path: Path) -> dict[str, Any] | None:
    m = FRONT_RE.match(path.read_text(encoding="utf-8"))
    if not m:
        return None
    data = yaml.safe_load(m.group(1))
    assert isinstance(data, dict), f"{path}: frontmatter is not a mapping"
    return data


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _corpus(*, without_generated: bool = False) -> str:
    texts = [_text(p) for p in _pages()]
    if without_generated:
        texts = [GENERATED_BLOCK.sub("", t) for t in texts]
    return "\n".join(texts)


class _MkdocsLoader(yaml.SafeLoader):
    """SafeLoader that reads mkdocs.yml's ``!!python/name:`` tags as None."""


_MkdocsLoader.add_multi_constructor("tag:yaml.org,2002:python/", lambda _l, _s, _n: None)


def _nav_paths(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _nav_paths(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _nav_paths(value)


def _iso(value: Any) -> datetime.datetime:
    if isinstance(value, datetime.datetime):
        return value
    return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", GENERATORS)
def test_generators_are_current(name: str) -> None:
    result = _run(f"scripts/{name}.py", "--check")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", GENERATORS)
def test_generation_is_deterministic(name: str) -> None:
    module = _load(name)
    assert module.render() == module.render()


def test_reference_and_family_pages_cover_every_tool() -> None:
    reference = _text(DOCS / "tools" / "reference.md")
    family_pages = _load("gen_tools_reference").FAMILY_PAGES
    specs = get_registered_tools()
    assert len(specs) >= 7
    for spec in specs:
        assert f"## {spec.name}\n" in reference, spec.name
        page = DOCS / "tools" / family_pages.get(spec.surface, "roadmap.md")
        assert spec.name in GENERATED_BLOCK.sub("", _text(page)), (
            f"{spec.name} is not described on {page.name}"
        )


def test_resources_prompts_and_guides_are_documented() -> None:
    corpus = _corpus()
    prose = _corpus(without_generated=True)
    for res in resources.list_resources():
        assert str(res.uri) in corpus, res.uri
        if str(res.uri).startswith("rgis://guide/"):
            assert str(res.uri) in prose, f"{res.uri} needs a hand-written mention"
    for tpl in resources.list_resource_templates():
        assert tpl.uri_template in corpus, tpl.uri_template
    for prompt in prompts.list_prompts():
        assert prompt.name in corpus, prompt.name
        assert prompt.name in prose, f"prompt {prompt.name} needs a hand-written mention"


def test_guide_mirrors_match_the_bundled_files() -> None:
    gen = _load("gen_resource_docs")
    for name, page in gen.GUIDE_PAGES.items():
        assert gen.render_guide(name) in _text(page), name
        assert gen.demote(_text(gen.STATIC / name)).startswith("## "), name


def test_heading_demotion_skips_fenced_code() -> None:
    gen = _load("gen_resource_docs")
    source = "# Title\n\n## Part\n\n```\n# a shell comment\n```\n\n~~~~\n# also\n~~~~\n"
    assert gen.demote(source) == (
        "## Title\n\n### Part\n\n```\n# a shell comment\n```\n\n~~~~\n# also\n~~~~\n"
    )


# ---------------------------------------------------------------------------
# OKF v0.2 conformance (the rules of the UNM-CARC/docs okf_validate.py)
# ---------------------------------------------------------------------------


def test_okf_bundle_is_valid() -> None:
    problems: list[str] = []
    now = datetime.datetime.now(datetime.UTC)
    for path in _pages():
        rel = path.relative_to(DOCS).as_posix()
        text = _text(path)
        fm = _frontmatter(path)
        if path.name == "index.md":
            if path.parent == DOCS:
                if fm is None or str(fm.get("okf_version")) != "0.2":
                    problems.append(f"{rel}: the root index must declare okf_version 0.2")
                elif set(fm) - {"okf_version", "title", "description"}:
                    problems.append(f"{rel}: unexpected root keys {sorted(fm)}")
            elif fm is not None:
                problems.append(f"{rel}: section index.md files carry no frontmatter")
            continue
        if path.name == "log.md":
            if fm is not None:
                problems.append(f"{rel}: log.md carries no frontmatter")
            for line in text.splitlines():
                if line.startswith("## ") and not DATE_HEADING_RE.match(line):
                    problems.append(f"{rel}: log heading {line!r} is not ## YYYY-MM-DD")
            continue
        if fm is None:
            problems.append(f"{rel}: missing YAML frontmatter")
            continue
        if fm.get("type") not in TYPES:
            problems.append(f"{rel}: type {fm.get('type')!r} not in {sorted(TYPES)}")
        for key in ("title", "description"):
            value = fm.get(key)
            if not isinstance(value, str) or not value.strip() or "\n" in value.strip():
                problems.append(f"{rel}: {key} must be a non-empty single line")
        if not isinstance(fm.get("tags"), list) or not fm["tags"]:
            problems.append(f"{rel}: tags must be a non-empty list")
        if fm.get("status") not in ("draft", "stable", "deprecated"):
            problems.append(f"{rel}: status {fm.get('status')!r}")
        if "verified" in fm:
            problems.append(f"{rel}: only humans add verified:")
        gen = fm.get("generated")
        if not isinstance(gen, dict) or not ACTOR_RE.match(str(gen.get("by", ""))):
            problems.append(f"{rel}: generated.by must follow the OKF actor convention")
        else:
            _iso(gen.get("at"))
            if str(gen["by"]).startswith("claude/") and fm.get("status") != "draft":
                problems.append(f"{rel}: hand-written pages launch as draft")
        sources = fm.get("sources")
        if not isinstance(sources, list) or not sources:
            problems.append(f"{rel}: sources must be a non-empty list")
        else:
            for src in sources:
                if not isinstance(src, dict) or set(src) != {"id", "resource", "title", "author"}:
                    problems.append(f"{rel}: source {src!r} needs id, resource, title, author")
        if "stale_after" in fm and _iso(fm["stale_after"]) <= now:
            problems.append(f"{rel}: stale (stale_after {fm['stale_after']})")
        if f"\n# {fm.get('title')}\n" not in "\n" + FRONT_RE.sub("", text):
            problems.append(f"{rel}: the H1 should equal the frontmatter title")
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# Navigation, llms.txt and links
# ---------------------------------------------------------------------------


def test_nav_and_llms_cover_every_page() -> None:
    config = yaml.load(_text(ROOT / "mkdocs.yml"), Loader=_MkdocsLoader)  # noqa: S506
    nav = set(_nav_paths(config["nav"]))
    pages = {p.relative_to(DOCS).as_posix() for p in _pages()}
    assert nav == pages, {"not in nav": pages - nav, "nav without a page": nav - pages}
    llms = _text(DOCS / "llms.txt")
    full = _text(DOCS / "llms-full.txt")
    base = config["site_url"].rstrip("/") + "/"
    for rel in pages:
        if rel.endswith("index.md"):
            continue
        url = base + rel.removesuffix(".md") + "/"
        if rel != "log.md":
            assert f"]({url})" in llms, f"{rel} is missing from llms.txt"
        assert f"---8<--- {url}\n" in full, f"{rel} is missing from llms-full.txt"


def test_relative_links_resolve_inside_the_bundle() -> None:
    problems: list[str] = []
    docs_root = DOCS.resolve()
    for path in _pages():
        body = re.sub(r"```.*?```", "", _text(path), flags=re.DOTALL)
        for target in LINK_RE.findall(body):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
                continue
            rel = target.split("#", 1)[0]
            resolved = (path.parent / rel).resolve()
            if rel.endswith("/"):
                resolved = resolved / "index.md"
            name = path.relative_to(DOCS)
            if not resolved.is_relative_to(docs_root):
                problems.append(f"{name}: {target} leaves docs/ (use an absolute GitHub URL)")
            elif not resolved.exists():
                problems.append(f"{name}: {target} does not exist")
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# Leaks (DESIGN.md D11) and facts that must match the code
# ---------------------------------------------------------------------------


def _leak_pattern() -> re.Pattern[str]:
    # Built from pieces so this file itself never matches the CI leak grep.
    parts = [
        r"129\.24\.[0-9]+\.[0-9]+",
        r"[A-Za-z]+(Transport|SearchParse|SearchPhaseExecution|QueryParsing)" + "Exception",
        "/geo" + r"data/[A-Za-z0-9_-]{3,}/",
        "/tmp" + "/claude-",
        "/ho" + "me/[a-z]+/",
        "shard" + "Failures",
        "No mapping " + "found for",
        r"Parse Failure \[",
        "<" + "html",
    ]
    return re.compile("|".join(parts), re.IGNORECASE)


def test_docs_contain_no_leaks() -> None:
    pattern = _leak_pattern()
    files = [
        *sorted(p for p in DOCS.rglob("*") if p.is_file()),
        *sorted(p for p in (ROOT / "featuring").rglob("*") if p.is_file()),
        ROOT / "mkdocs.yml",
    ]
    problems: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for marker in sanitize.LEAK_MARKERS:
            if marker.lower() in text.lower():
                problems.append(f"{path.relative_to(ROOT)}: leak marker {marker!r}")
        m = pattern.search(text)
        if m:
            problems.append(f"{path.relative_to(ROOT)}: matches the leak grep ({m.group(0)!r})")
    assert not problems, "\n".join(problems)


def _row(page: str, key: str) -> str:
    for line in _text(DOCS / page).splitlines():
        if line.startswith(f"| `{key}` |"):
            return line
    raise AssertionError(f"{page} has no table row for {key}")


def test_politeness_page_matches_config_defaults() -> None:
    cfg = Config()
    up = cfg.upstream
    for key, value in (
        ("upstream.requests_per_second", up.requests_per_second),
        ("upstream.burst", up.burst),
        ("upstream.max_concurrency", up.max_concurrency),
        ("upstream.max_requests_per_call", up.max_requests_per_call),
        ("upstream.max_attempts", up.max_attempts),
        ("upstream.breaker_failures", up.breaker_failures),
        ("upstream.breaker_cooldown_s", up.breaker_cooldown_s),
        ("cache.stale_if_error_s", cfg.cache.stale_if_error_s),
        ("limits.max_head_requests", cfg.limits.max_head_requests),
    ):
        assert f"| `{value}` |" in _row("guides/politeness.md", key), key
    politeness = " ".join(_text(DOCS / "guides" / "politeness.md").split())
    assert f"most {up.max_requests_per_call} upstream requests per tool call" in politeness
    assert f"opens after **{up.breaker_failures}** consecutive failures" in politeness
    assert f"**{int(up.breaker_cooldown_s)} s**" in politeness
    assert f"{cfg.cache.stale_if_error_s // 86400} days" in politeness
    maps = " ".join(_text(DOCS / "tools" / "maps.md").split())
    assert f"**{cfg.limits.max_map_pixels} px by default**" in maps
    features = " ".join(_text(DOCS / "tools" / "features.md").split())
    assert f"({cfg.limits.max_features} by default)" in features
    assert f"**{cfg.limits.max_feature_bytes // 1024} KB** by default" in features


def test_http_page_describes_the_disk_cache_honestly() -> None:
    http = " ".join(_text(DOCS / "getting-started" / "http.md").split())
    assert "cache.disk_dir" in http and "cache.disk_max_mb" in http
    assert "disk cache is stdio-only" not in http.lower()
    assert "disk_max_mb" in type(Config().cache).model_fields


def test_stac_page_names_profile_version() -> None:
    assert f"**{stac.PROFILE_VERSION}**" in _text(DOCS / "guides" / "stac-crosswalk.md")


def test_troubleshooting_covers_every_error_code() -> None:
    page = _text(DOCS / "guides" / "troubleshooting.md")
    for code in get_args(errors.ErrorCode):
        assert f"| `{code}` |" in page, code


# ---------------------------------------------------------------------------
# The docs workflow publishes nothing unless the owner opens every gate
# ---------------------------------------------------------------------------


def test_docs_workflow_deploys_only_through_the_owner_gate() -> None:
    raw = _text(ROOT / ".github" / "workflows" / "docs.yml")
    assert "private == false" not in raw and "!github.event.repository.private" not in raw
    wf = yaml.safe_load(raw)
    triggers = wf.get("on", wf.get(True))
    assert {"push", "pull_request", "workflow_dispatch"} <= set(triggers)
    assert wf["permissions"] == {"contents": "read"}
    assert wf["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    deploy = wf["jobs"]["deploy"]
    gate = " ".join(str(deploy["if"]).split())
    for clause in (
        "github.event.repository.visibility == 'public'",
        "vars.RGIS_DOCS_DEPLOY == 'true'",
        "github.ref == 'refs/heads/main'",
        "github.event_name != 'pull_request'",
    ):
        assert clause in gate, clause
    assert deploy["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert deploy["concurrency"] == {"group": "pages", "cancel-in-progress": False}
    for name, job in wf["jobs"].items():
        if name != "deploy":
            assert "pages" not in job.get("permissions", {}), name
            assert "id-token" not in job.get("permissions", {}), name
    for step in deploy["steps"]:
        if str(step.get("uses", "")).startswith("actions/configure-pages"):
            assert step["with"]["enablement"] is False
    uploads = [
        s
        for s in wf["jobs"]["build"]["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-pages-artifact")
    ]
    assert uploads and all("visibility == 'public'" in str(s.get("if", "")) for s in uploads)


def test_featuring_drafts_are_marked_as_drafts() -> None:
    readme = _text(ROOT / "featuring" / "README.md")
    assert "draft" in readme.lower() and "go-public" in readme.lower()
    for path in sorted((ROOT / "featuring").rglob("*.md")):
        if path.name == "README.md":
            continue
        fm = _frontmatter(path)
        assert fm is not None and fm.get("status") == "draft", path
        assert "verified" not in fm, path
