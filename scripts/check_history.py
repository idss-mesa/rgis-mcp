#!/usr/bin/env python3
"""Offline leak scan of the whole git history (RELEASING.md, go-public step 1).

CI's ``leak-check`` job greps only the current tree. Making the repository public
publishes every commit, so before the visibility flip the owner runs:

    python3 scripts/check_history.py            # exit 0: clean; 1: findings; 2: usage error

It reads the leak regex and the exempt pathspecs from the ``leak-check`` step of
``.github/workflows/ci.yml`` (one source of truth, so this script holds no pattern of its
own), then scans, for every ref (``git rev-list --all``):

- every blob of every commit's tree, at every path it ever had (a blob counts as exempt only
  when all of its paths are exempt); ``*.gz`` blobs are also scanned decompressed;
- every commit object (author, committer and message) and every annotated tag object.

Stdlib only. No network: it reads the local object store with ``git cat-file --batch``.
Findings print as ``<kind> <sha> <path>:<line>: <match>``; matches are truncated to 80
characters.
"""

from __future__ import annotations

import argparse
import fnmatch
import gzip
import io
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = Path(".github") / "workflows" / "ci.yml"
MAX_BLOB_BYTES = 64 * 1024 * 1024
MAX_GUNZIP_BYTES = 256 * 1024 * 1024
_GREP = re.compile(r"git grep -nE '([^']+)'(.*?); then", re.S)
_EXCLUDE = re.compile(r"':!([^']+)'")


class RuleError(ValueError):
    """ci.yml has no parseable leak-check grep."""


@dataclass(frozen=True)
class LeakRule:
    """The ci.yml leak-check regex and its exempt pathspecs (git ``:!`` excludes)."""

    pattern: re.Pattern[str]
    exempt: tuple[str, ...]

    def is_exempt(self, path: str) -> bool:
        """Git pathspec semantics without magic: ``*`` also matches ``/``; plain = prefix."""
        for spec in self.exempt:
            if any(ch in spec for ch in "*?["):
                if fnmatch.fnmatchcase(path, spec):
                    return True
            elif path == spec or path.startswith(spec.rstrip("/") + "/"):
                return True
        return False

    def scan_text(self, text: str) -> Iterator[tuple[int, str]]:
        """(line number, match) pairs, line numbers from 1."""
        for number, line in enumerate(text.splitlines(), 1):
            for match in self.pattern.finditer(line):
                yield number, match.group(0)[:80]


def load_leak_rule(ci_path: Path | None = None) -> LeakRule:
    """Parse the ``git grep -nE '<regex>' -- ':!<path>' ...; then`` line of ci.yml."""
    path = ci_path or ROOT / CI_WORKFLOW
    text = path.read_text(encoding="utf-8")
    found = _GREP.search(text)
    if found is None:
        raise RuleError(f"{path}: no `git grep -nE '...' ...; then` leak-check step")
    try:
        pattern = re.compile(found.group(1))
    except re.error as exc:  # pragma: no cover - ci.yml is ERE that Python also reads
        raise RuleError(f"{path}: leak regex does not compile: {exc}") from None
    exempt = tuple(_EXCLUDE.findall(found.group(2)))
    if not exempt:
        raise RuleError(f"{path}: leak-check step has no ':!' exemptions")
    return LeakRule(pattern=pattern, exempt=exempt)


def decode_member(path: str, data: bytes) -> str:
    """Bytes to scannable text; ``.gz`` content is scanned decompressed as well."""
    text = data.decode("utf-8", "replace")
    if path.endswith(".gz"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as fh:
                raw = fh.read(MAX_GUNZIP_BYTES + 1)
        except (OSError, EOFError):
            return text
        text += "\n" + raw[:MAX_GUNZIP_BYTES].decode("utf-8", "replace")
    return text


# ---------------------------------------------------------------------------
# git plumbing
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=600
    ).stdout


def _cat_batch(repo: Path, shas: Iterable[str]) -> Iterator[tuple[str, str, bytes]]:
    """(sha, type, content) for each object, through one ``git cat-file --batch``."""
    wanted = list(shas)
    if not wanted:
        return
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=("\n".join(wanted) + "\n").encode("ascii"),
        check=True,
        capture_output=True,
        timeout=600,
    )
    out = proc.stdout
    pos = 0
    while pos < len(out):
        nl = out.index(b"\n", pos)
        header = out[pos:nl].decode("ascii").split()
        pos = nl + 1
        if len(header) < 3 or header[1] == "missing":  # pragma: no cover - corrupt store
            continue
        size = int(header[2])
        yield header[0], header[1], out[pos : pos + size]
        pos += size + 1  # content is followed by a newline


@dataclass(frozen=True)
class Finding:
    kind: str  # blob | commit | tag
    sha: str
    path: str
    line: int
    match: str

    def __str__(self) -> str:
        return f"{self.kind} {self.sha[:12]} {self.path}:{self.line}: {self.match}"


@dataclass
class Report:
    findings: list[Finding]
    commits: int
    blobs: int
    tags: int


def scan_history(repo: Path, rule: LeakRule) -> Report:
    commits = [c for c in _git(repo, "rev-list", "--all").decode("ascii").split() if c]
    paths_of: dict[str, set[str]] = {}
    for commit in commits:
        listing = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit)
        for entry in listing.split(b"\0"):
            if not entry:
                continue
            meta, _, raw_path = entry.partition(b"\t")
            parts = meta.decode("ascii").split()
            if len(parts) != 3 or parts[1] != "blob":
                continue  # submodule commits
            paths_of.setdefault(parts[2], set()).add(raw_path.decode("utf-8", "replace"))

    findings: list[Finding] = []
    scannable = {
        sha: sorted(p for p in paths if not rule.is_exempt(p)) for sha, paths in paths_of.items()
    }
    scannable = {sha: paths for sha, paths in scannable.items() if paths}
    for sha, _kind, data in _cat_batch(repo, scannable):
        if len(data) > MAX_BLOB_BYTES:
            data = data[:MAX_BLOB_BYTES]
        path = scannable[sha][0]
        for number, match in rule.scan_text(decode_member(path, data)):
            findings.append(Finding("blob", sha, path, number, match))

    tag_refs = _git(repo, "for-each-ref", "--format=%(objecttype) %(objectname)", "refs/tags")
    tags = [
        line.split()[1] for line in tag_refs.decode("ascii").splitlines() if line.startswith("tag ")
    ]
    for sha, kind, data in _cat_batch(repo, [*commits, *tags]):
        label = "message" if kind == "commit" else "annotation"
        for number, match in rule.scan_text(data.decode("utf-8", "replace")):
            findings.append(Finding(kind, sha, label, number, match))
    return Report(findings=findings, commits=len(commits), blobs=len(scannable), tags=len(tags))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--repo", type=Path, default=ROOT, help="Repository to scan.")
    parser.add_argument(
        "--ci", type=Path, default=None, help="Workflow holding the leak-check (default ci.yml)."
    )
    args = parser.parse_args(argv)
    try:
        rule = load_leak_rule(args.ci or args.repo / CI_WORKFLOW)
    except (OSError, RuleError) as exc:
        print(f"check_history: {exc}", file=sys.stderr)
        return 2
    try:
        report = scan_history(args.repo, rule)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"check_history: git failed: {exc}", file=sys.stderr)
        return 2
    for finding in report.findings:
        print(finding)
    summary = (
        f"{report.commits} commits, {report.blobs} non-exempt blobs, {report.tags} annotated tags"
    )
    if report.findings:
        print(f"LEAKS: {len(report.findings)} finding(s) in {summary}", file=sys.stderr)
        return 1
    print(f"history clean: {summary} scanned (exempt: {', '.join(rule.exempt)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
