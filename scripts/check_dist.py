#!/usr/bin/env python3
"""Check the built wheel and sdist before they leave the repository (RELEASING.md).

    uv build && python3 scripts/check_dist.py dist      # exit 0: ok; 1: problems; 2: usage

Stdlib only. One line per problem.

Wheel (exactly one ``rgis_mcp-<__version__>-py3-none-any.whl``):
- every file under ``src/rgis_mcp/resources_static/`` (read from disk, so new snapshots are
  covered), ``rgis_mcp/py.typed``, ``dist-info/licenses/{LICENSE,NOTICE}`` and the
  ``rgis-mcp = rgis_mcp.__main__:main`` entry point;
- METADATA: ``Version == __version__``, a Markdown description and the project URLs;
- no ``tests/``, ``scripts/``, ``research/``, ``__pycache__`` or ``*.pyc``; under 2 MB.

Sdist (exactly one ``rgis_mcp-<__version__>.tar.gz``): only ``src/rgis_mcp/``, README.md,
LICENSE, NOTICE, CHANGELOG.md, pyproject.toml and the generated PKG-INFO/.gitignore. No
tests or fixtures ship until the RGIS licence question (Q1) is settled.

Both: every member is scanned with the ci.yml leak-check regex and exemptions (loaded by
``check_history.load_leak_rule``); wheel paths ``rgis_mcp/...`` are matched as
``src/rgis_mcp/...``.
"""

from __future__ import annotations

import argparse
import re
import sys
import tarfile
import zipfile
from email.parser import HeaderParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_history import LeakRule, decode_member, load_leak_rule

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "rgis_mcp"
MAX_WHEEL_BYTES = 2 * 1024 * 1024
ENTRY_POINT = "rgis-mcp = rgis_mcp.__main__:main"
EXPECTED_URLS = 5
FORBIDDEN_DIRS = ("tests", "scripts", "research", ".github", ".claude", "docs", "site")
SDIST_TOP_FILES = {
    "README.md",
    "LICENSE",
    "NOTICE",
    "CHANGELOG.md",
    "pyproject.toml",
    "PKG-INFO",
    ".gitignore",  # hatchling always adds it
}


def read_version(root: Path) -> str:
    text = (root / "src" / PACKAGE / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'^__version__ = "([^"]+)"', text, re.M)
    if found is None:
        raise ValueError("src/rgis_mcp/__init__.py has no __version__")
    return found.group(1)


def static_files(root: Path) -> list[str]:
    base = root / "src" / PACKAGE / "resources_static"
    return sorted(
        p.relative_to(base).as_posix()
        for p in base.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


def _junk(name: str) -> bool:
    return "__pycache__" in name.split("/") or name.endswith((".pyc", ".pyo"))


def _leaks(rule: LeakRule, member: str, logical: str, data: bytes) -> list[str]:
    if rule.is_exempt(logical):
        return []
    return [
        f"{member}:{line}: leak-check pattern matched ({match!r})"
        for line, match in rule.scan_text(decode_member(member, data))
    ]


def check_wheel(path: Path, version: str, statics: list[str], rule: LeakRule) -> list[str]:
    problems: list[str] = []
    if path.stat().st_size > MAX_WHEEL_BYTES:
        problems.append(f"{path.name}: {path.stat().st_size} bytes, over {MAX_WHEEL_BYTES}")
    dist_info = f"{PACKAGE}-{version}.dist-info"
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        for rel in statics:
            if f"{PACKAGE}/resources_static/{rel}" not in names:
                problems.append(f"{path.name}: missing {PACKAGE}/resources_static/{rel}")
        for needed in (
            f"{PACKAGE}/py.typed",
            f"{PACKAGE}/__init__.py",
            f"{dist_info}/licenses/LICENSE",
            f"{dist_info}/licenses/NOTICE",
            f"{dist_info}/METADATA",
            f"{dist_info}/entry_points.txt",
        ):
            if needed not in names:
                problems.append(f"{path.name}: missing {needed}")
        for name in sorted(names):
            top = name.split("/", 1)[0]
            if top in FORBIDDEN_DIRS or _junk(name):
                problems.append(f"{path.name}: must not contain {name}")
            elif top not in (PACKAGE, dist_info):
                problems.append(f"{path.name}: unexpected top-level entry {name}")
        if f"{dist_info}/entry_points.txt" in names:
            entry = zf.read(f"{dist_info}/entry_points.txt").decode("utf-8")
            if ENTRY_POINT not in entry:
                problems.append(f"{path.name}: entry_points.txt lacks `{ENTRY_POINT}`")
        if f"{dist_info}/METADATA" in names:
            meta_text = zf.read(f"{dist_info}/METADATA").decode("utf-8")
            meta = HeaderParser().parsestr(meta_text)
            if meta.get("Version") != version:
                problems.append(f"{path.name}: METADATA Version {meta.get('Version')} != {version}")
            if meta.get("Description-Content-Type") != "text/markdown":
                problems.append(f"{path.name}: METADATA description is not text/markdown")
            urls = meta.get_all("Project-URL") or []
            if len(urls) != EXPECTED_URLS:
                problems.append(f"{path.name}: {len(urls)} Project-URLs, want {EXPECTED_URLS}")
        for name in sorted(names):
            if name.endswith("/"):
                continue
            logical = f"src/{name}" if name.startswith(f"{PACKAGE}/") else name
            problems.extend(_leaks(rule, f"{path.name}!{name}", logical, zf.read(name)))
    return problems


def check_sdist(path: Path, version: str, rule: LeakRule) -> list[str]:
    problems: list[str] = []
    prefix = f"{PACKAGE}-{version}/"
    with tarfile.open(path, "r:gz") as tf:
        members = [m for m in tf.getmembers() if m.isfile()]
        names = {m.name for m in members}
        for needed in sorted(SDIST_TOP_FILES - {".gitignore"}):
            if prefix + needed not in names:
                problems.append(f"{path.name}: missing {needed}")
        if f"{prefix}src/{PACKAGE}/__init__.py" not in names:
            problems.append(f"{path.name}: missing src/{PACKAGE}/")
        for member in members:
            if not member.name.startswith(prefix):
                problems.append(f"{path.name}: member outside {prefix}: {member.name}")
                continue
            rel = member.name[len(prefix) :]
            allowed = rel in SDIST_TOP_FILES or rel.startswith(f"src/{PACKAGE}/")
            if not allowed or _junk(rel) or rel.split("/")[-1].startswith(".env"):
                problems.append(f"{path.name}: must not contain {rel}")
                continue
            fh = tf.extractfile(member)
            if fh is not None:
                problems.extend(_leaks(rule, f"{path.name}!{rel}", rel, fh.read()))
    return problems


def check(dist: Path, root: Path = ROOT, rule: LeakRule | None = None) -> list[str]:
    version = read_version(root)
    rule = rule or load_leak_rule(ROOT / ".github" / "workflows" / "ci.yml")  # this repo's rule
    problems: list[str] = []
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    want_wheel = f"{PACKAGE}-{version}-py3-none-any.whl"
    want_sdist = f"{PACKAGE}-{version}.tar.gz"
    if [w.name for w in wheels] != [want_wheel]:
        problems.append(f"want exactly {want_wheel} in {dist}, found {[w.name for w in wheels]}")
    if [s.name for s in sdists] != [want_sdist]:
        problems.append(f"want exactly {want_sdist} in {dist}, found {[s.name for s in sdists]}")
    statics = static_files(root)
    for wheel in wheels:
        problems.extend(check_wheel(wheel, version, statics, rule))
    for sdist in sdists:
        problems.extend(check_sdist(sdist, version, rule))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the built wheel and sdist.")
    parser.add_argument("dist", type=Path, nargs="?", default=ROOT / "dist")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not args.dist.is_dir():
        print(f"check_dist: {args.dist} is not a directory (run `uv build` first)", file=sys.stderr)
        return 2
    problems = check(args.dist, args.root)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f"dist ok: {', '.join(sorted(p.name for p in args.dist.iterdir() if p.is_file()))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
