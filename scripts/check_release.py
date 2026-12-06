#!/usr/bin/env python3
"""Release metadata agrees with itself (RELEASING.md).

    python3 scripts/check_release.py [--tag vX.Y.Z]     # exit 0: ok; 1: problems

Stdlib only; one line per problem. Checked:

- ``__version__``, ``server.json`` ``version``, every ``packages[].version`` and the
  CITATION.cff ``version`` are equal;
- ``packages[0].identifier`` is the pyproject ``name``;
- CHANGELOG.md has ``## [<version>] - YYYY-MM-DD`` and that date is CITATION.cff's
  ``date-released``;
- README.md holds exactly one ``<!-- mcp-name: ... -->`` marker, equal to ``server.json``
  ``name``;
- with ``--tag``, the tag is ``v<__version__>``.

``scripts/bump_version.py`` writes all of these in one step.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_NAME = "io.github.idss-mesa/rgis-mcp"
_VERSION = re.compile(r'^__version__ = "([^"]+)"', re.M)
_CFF_VERSION = re.compile(r"""^version:\s*["']?([^"'\s#]+)["']?\s*(?:#.*)?$""", re.M)
_CFF_DATE = re.compile(r"""^date-released:\s*["']?(\d{4}-\d{2}-\d{2})["']?\s*(?:#.*)?$""", re.M)
_MCP_NAME = re.compile(r"<!-- mcp-name: (\S+) -->")


def _read(root: Path, name: str) -> str:
    return (root / name).read_text(encoding="utf-8")


def package_version(root: Path) -> str | None:
    found = _VERSION.search(_read(root, "src/rgis_mcp/__init__.py"))
    return found.group(1) if found else None


def changelog_date(changelog: str, version: str) -> str | None:
    found = re.search(
        rf"^## \[{re.escape(version)}\] - (\d{{4}}-\d{{2}}-\d{{2}})$", changelog, re.M
    )
    return found.group(1) if found else None


def check(root: Path = ROOT, tag: str | None = None) -> list[str]:
    problems: list[str] = []
    version = package_version(root)
    if version is None:
        return ['src/rgis_mcp/__init__.py: no `__version__ = "..."` line']

    server = json.loads(_read(root, "server.json"))
    if server.get("version") != version:
        problems.append(f"server.json version {server.get('version')!r} != __version__ {version}")
    packages = server.get("packages") or []
    if not packages:
        problems.append("server.json has no packages")
    for i, package in enumerate(packages):
        if package.get("version") != version:
            problems.append(
                f"server.json packages[{i}].version {package.get('version')!r} != {version}"
            )
    project = tomllib.loads(_read(root, "pyproject.toml"))["project"]
    if packages and packages[0].get("identifier") != project.get("name"):
        problems.append(
            f"server.json packages[0].identifier {packages[0].get('identifier')!r} "
            f"!= pyproject name {project.get('name')!r}"
        )
    if server.get("name") != SERVER_NAME:
        problems.append(f"server.json name {server.get('name')!r} != {SERVER_NAME}")

    citation = _read(root, "CITATION.cff")
    cff_version = _CFF_VERSION.search(citation)
    if cff_version is None or cff_version.group(1) != version:
        got = cff_version.group(1) if cff_version else None
        problems.append(f"CITATION.cff version {got!r} != {version}")
    cff_date = _CFF_DATE.search(citation)

    dated = changelog_date(_read(root, "CHANGELOG.md"), version)
    if dated is None:
        problems.append(f"CHANGELOG.md has no `## [{version}] - YYYY-MM-DD` heading")
    elif cff_date is None or cff_date.group(1) != dated:
        got = cff_date.group(1) if cff_date else None
        problems.append(f"CITATION.cff date-released {got!r} != CHANGELOG date {dated}")

    names = _MCP_NAME.findall(_read(root, "README.md"))
    if names != [server.get("name")]:
        problems.append(
            f"README.md mcp-name markers {names} != [server.json name {server.get('name')!r}]"
        )

    if tag is not None and tag != f"v{version}":
        problems.append(f"tag {tag!r} != v{version}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check release metadata agrees.")
    parser.add_argument("--tag", default=None, help="The tag being released, e.g. v0.2.0.")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    problems = check(args.root, args.tag)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f"release metadata ok: {package_version(args.root)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
