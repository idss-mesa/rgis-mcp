#!/usr/bin/env python3
"""Set the release version everywhere at once (RELEASING.md).

    python3 scripts/bump_version.py X.Y.Z --date YYYY-MM-DD [--dry-run]
    python3 scripts/bump_version.py --date YYYY-MM-DD [--dry-run]   # re-date the current release

Stdlib only. A bump edits:

- ``src/rgis_mcp/__init__.py``: ``__version__``;
- ``server.json``: ``version`` and every ``packages[].version`` (rewritten with indent 2);
- ``CITATION.cff``: ``version`` and ``date-released`` (added when absent);
- ``CHANGELOG.md``: the ``## [Unreleased]`` body moves under ``## [X.Y.Z] - DATE`` and an
  empty ``## [Unreleased]`` stays above it.

Without a version it only re-dates the current release (CHANGELOG heading and CITATION
``date-released``), for when the tag date slips.

Exit 2, writing nothing, when: X.Y.Z is not newer than ``__version__``; ``## [X.Y.Z]``
already exists; the Unreleased body is empty; the date is not an ISO date. ``--dry-run``
prints a unified diff and writes nothing. ``scripts/check_release.py`` verifies the result.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = "src/rgis_mcp/__init__.py"
FILES = (INIT, "server.json", "CITATION.cff", "CHANGELOG.md")
_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_VERSION = re.compile(r'^__version__ = "([^"]+)"', re.M)
_UNRELEASED = re.compile(r"^## \[Unreleased\][^\n]*\n", re.M)
_NEXT_SECTION = re.compile(r"^(## |\[[^\]]+\]: )", re.M)


class Refused(ValueError):
    """The bump would be wrong; nothing is written."""


def _tuple(version: str) -> tuple[int, ...]:
    found = _SEMVER.match(version)
    if found is None:
        raise Refused(f"{version!r} is not X.Y.Z")
    return tuple(int(part) for part in found.groups())


def _iso(date: str) -> str:
    try:
        parsed = dt.date.fromisoformat(date)
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != date:
        raise Refused(f"--date {date!r} is not an ISO date (YYYY-MM-DD)")
    return date


def _set_citation(text: str, version: str | None, date: str) -> str:
    if version is not None:
        text, n = re.subn(r"^version:.*$", f"version: {version}", text, count=1, flags=re.M)
        if n == 0:
            text = text.rstrip("\n") + f"\nversion: {version}\n"
    line = f'date-released: "{date}"'
    text, n = re.subn(r"^date-released:.*$", line, text, count=1, flags=re.M)
    if n == 0:
        text, n = re.subn(r"^(version:.*)$", rf"\1\n{line}", text, count=1, flags=re.M)
    return text


def plan(root: Path, version: str | None, date: str) -> dict[str, tuple[str, str]]:
    """{relative path: (old text, new text)} for the files that change."""
    date = _iso(date)
    old = {name: (root / name).read_text(encoding="utf-8") for name in FILES}
    new = dict(old)
    found = _VERSION.search(old[INIT])
    if found is None:
        raise Refused(f"{INIT} has no __version__ line")
    current = found.group(1)
    changelog = old["CHANGELOG.md"]

    if version is None:  # re-date the current release
        heading = re.compile(rf"^## \[{re.escape(current)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", re.M)
        if not heading.search(changelog):
            raise Refused(f"CHANGELOG.md has no dated `## [{current}]` heading to re-date")
        new["CHANGELOG.md"] = heading.sub(f"## [{current}] - {date}", changelog, count=1)
        new["CITATION.cff"] = _set_citation(old["CITATION.cff"], None, date)
        return {k: (old[k], new[k]) for k in FILES if old[k] != new[k]}

    if _tuple(version) <= _tuple(current):
        raise Refused(f"{version} is not newer than the current version {current}")
    if re.search(rf"^## \[{re.escape(version)}\]", changelog, re.M):
        raise Refused(f"CHANGELOG.md already has a `## [{version}]` section")
    head = _UNRELEASED.search(changelog)
    if head is None:
        raise Refused("CHANGELOG.md has no `## [Unreleased]` heading")
    tail = _NEXT_SECTION.search(changelog, head.end())
    end = tail.start() if tail else len(changelog)
    body = changelog[head.end() : end].strip("\n")
    if not body.strip():
        raise Refused("the CHANGELOG.md Unreleased section is empty: nothing to release")
    rest = changelog[end:]
    new["CHANGELOG.md"] = (
        changelog[: head.start()]
        + f"## [Unreleased]\n\n## [{version}] - {date}\n\n{body}\n"
        + ("\n" + rest if rest else "")
    )

    new[INIT] = _VERSION.sub(f'__version__ = "{version}"', old[INIT], count=1)
    server = json.loads(old["server.json"])
    server["version"] = version
    for package in server.get("packages") or []:
        package["version"] = version
    new["server.json"] = json.dumps(server, indent=2, ensure_ascii=False) + "\n"
    new["CITATION.cff"] = _set_citation(old["CITATION.cff"], version, date)
    return {k: (old[k], new[k]) for k in FILES if old[k] != new[k]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set the release version everywhere.")
    parser.add_argument("version", nargs="?", default=None, help="X.Y.Z; omit to re-date.")
    parser.add_argument("--date", required=True, help="Release date, YYYY-MM-DD.")
    parser.add_argument("--dry-run", action="store_true", help="Print a diff; write nothing.")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        changes = plan(args.root, args.version, args.date)
    except (Refused, OSError, json.JSONDecodeError) as exc:
        print(f"bump_version: refused: {exc}", file=sys.stderr)
        return 2
    for name, (before, after) in changes.items():
        if args.dry_run:
            sys.stdout.writelines(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    f"a/{name}",
                    f"b/{name}",
                )
            )
        else:
            (args.root / name).write_text(after, encoding="utf-8")
    verb = "would change" if args.dry_run else "changed"
    print(f"bump_version: {verb} {', '.join(changes) or 'nothing'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
