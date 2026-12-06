"""The release scripts: bump_version, check_release, check_dist, check_history, docker_smoke.

All hermetic: temp copies of the metadata files, synthetic archives, throwaway git
repositories and the in-process HTTP app (any upstream request fails the test).
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import subprocess
import tarfile
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp import __version__
from rgis_mcp.config import Config
from rgis_mcp.server import RgisServer
from scripts import bump_version, check_dist, check_history, check_release, docker_smoke
from tests.helpers.asgi import AppHarness

ROOT = Path(__file__).resolve().parents[1]
METADATA = ("src/rgis_mcp/__init__.py", "server.json", "CITATION.cff", "CHANGELOG.md")
# Leak strings are assembled at runtime so this file holds none verbatim.
LEAK_IP = ".".join(["129", "24", "7", "9"])
LEAK_PATH = "/" + "geodata" + "/secretdir/x.shp"


# ---------------------------------------------------------------------------
# bump_version + check_release
# ---------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the release metadata at version 0.0.9 with an Unreleased body."""
    for name in (*METADATA, "pyproject.toml", "README.md"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, target)
    init = tmp_path / METADATA[0]
    init.write_text('"""x"""\n\n__version__ = "0.0.9"\n', encoding="utf-8")
    server = json.loads((tmp_path / "server.json").read_text(encoding="utf-8"))
    server["version"] = "0.0.9"
    server["packages"][0]["version"] = "0.0.9"
    (tmp_path / "server.json").write_text(json.dumps(server, indent=2) + "\n", encoding="utf-8")
    citation = (tmp_path / "CITATION.cff").read_text(encoding="utf-8")
    lines = [ln for ln in citation.splitlines() if not ln.startswith("date-released:")]
    citation = "\n".join("version: 0.0.9" if ln.startswith("version:") else ln for ln in lines)
    (tmp_path / "CITATION.cff").write_text(citation + "\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\nIntro.\n\n## [Unreleased]\n\n### Added\n\n- A thing.\n\n"
        "## [0.0.8] - 2026-01-01\n\n- Old.\n",
        encoding="utf-8",
    )
    return tmp_path


def _bump(repo: Path, *args: str) -> int:
    return bump_version.main([*args, "--root", str(repo)])


def _snapshot(repo: Path) -> dict[str, str]:
    return {name: (repo / name).read_text(encoding="utf-8") for name in METADATA}


def test_bump_then_check_release_passes(repo: Path) -> None:
    assert _bump(repo, "0.1.0", "--date", "2026-12-10") == 0
    assert check_release.check(repo) == []
    assert check_release.check(repo, "v0.1.0") == []
    assert check_release.main(["--root", str(repo), "--tag", "v0.1.0"]) == 0
    changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.index("## [Unreleased]") < changelog.index("## [0.1.0] - 2026-12-10")
    assert changelog.index("- A thing.") > changelog.index("## [0.1.0]")
    assert changelog.index("- A thing.") < changelog.index("## [0.0.8]")
    section = changelog.split("## [Unreleased]")[1].split("## [0.1.0]")[0]
    assert section.strip() == ""
    citation = (repo / "CITATION.cff").read_text(encoding="utf-8")
    assert "version: 0.1.0" in citation and 'date-released: "2026-12-10"' in citation
    server = json.loads((repo / "server.json").read_text(encoding="utf-8"))
    assert server["version"] == server["packages"][0]["version"] == "0.1.0"

    # An empty Unreleased section refuses the next bump; re-dating works.
    assert _bump(repo, "0.2.0", "--date", "2026-12-11") == 2
    assert _bump(repo, "--date", "2026-12-12") == 0
    assert check_release.check(repo) == []
    assert "## [0.1.0] - 2026-12-12" in (repo / "CHANGELOG.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (("0.0.9", "--date", "2026-12-10"), "not newer"),
        (("0.0.1", "--date", "2026-12-10"), "not newer"),
        (("0.0.8", "--date", "2026-12-10"), "not newer"),
        (("1.0", "--date", "2026-12-10"), "not X.Y.Z"),
        (("0.1.0", "--date", "10/12/2026"), "not an ISO date"),
        (("0.1.0", "--date", "2026-02-30"), "not an ISO date"),
        (("--date", "2026-12-10"), "no dated"),
    ],
)
def test_bump_refusals_write_nothing(
    repo: Path, args: tuple[str, ...], reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _snapshot(repo)
    assert _bump(repo, *args) == 2
    assert reason in capsys.readouterr().err
    assert _snapshot(repo) == before


def test_bump_refuses_an_existing_section_and_an_empty_unreleased(repo: Path) -> None:
    changelog = repo / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8")
    changelog.write_text(text.replace("## [0.0.8]", "## [0.1.0]"), encoding="utf-8")
    assert _bump(repo, "0.1.0", "--date", "2026-12-10") == 2
    changelog.write_text(text.replace("### Added\n\n- A thing.\n\n", ""), encoding="utf-8")
    before = _snapshot(repo)
    assert _bump(repo, "0.1.0", "--date", "2026-12-10") == 2
    assert _snapshot(repo) == before


def test_bump_dry_run_prints_a_diff_and_writes_nothing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _snapshot(repo)
    assert _bump(repo, "0.1.0", "--date", "2026-12-10", "--dry-run") == 0
    out = capsys.readouterr().out
    assert '+__version__ = "0.1.0"' in out and "+## [0.1.0] - 2026-12-10" in out
    assert _snapshot(repo) == before


def _edit(repo: Path, name: str, old: str, new: str) -> None:
    path = repo / name
    text = path.read_text(encoding="utf-8")
    assert old in text, (name, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "old", "new", "problem"),
    [
        (
            "server.json",
            '"version": "0.1.0",\n  "packages"',
            '"version": "0.1.1",\n  "packages"',
            "server.json version",
        ),
        (
            "server.json",
            '"version": "0.1.0",\n      "runtimeHint"',
            '"version": "0.0.9",\n      "runtimeHint"',
            "packages[0].version",
        ),
        ("server.json", '"identifier": "rgis-mcp"', '"identifier": "rgis"', "identifier"),
        ("CITATION.cff", "version: 0.1.0", "version: 0.0.9", "CITATION.cff version"),
        ("CITATION.cff", '"2026-12-10"', '"2026-12-09"', "date-released"),
        ("CHANGELOG.md", "## [0.1.0] - 2026-12-10", "## [0.1.0]", "no `## [0.1.0]"),
        ("README.md", "<!-- mcp-name: io.github.idss-mesa/rgis-mcp -->", "", "mcp-name"),
        (
            "README.md",
            "# rgis-mcp\n",
            "# rgis-mcp\n<!-- mcp-name: io.github.idss-mesa/rgis-mcp -->\n",
            "mcp-name",
        ),
    ],
)
def test_check_release_reports_each_mismatch(
    repo: Path, name: str, old: str, new: str, problem: str
) -> None:
    assert _bump(repo, "0.1.0", "--date", "2026-12-10") == 0
    _edit(repo, name, old, new)
    problems = check_release.check(repo)
    assert len(problems) == 1 and problem in problems[0], problems
    assert check_release.main(["--root", str(repo)]) == 1


def test_check_release_checks_the_tag(repo: Path) -> None:
    assert _bump(repo, "0.1.0", "--date", "2026-12-10") == 0
    assert check_release.check(repo, "v0.1.1") == ["tag 'v0.1.1' != v0.1.0"]
    assert check_release.check(repo, "0.1.0") == ["tag '0.1.0' != v0.1.0"]


# ---------------------------------------------------------------------------
# check_dist
# ---------------------------------------------------------------------------

STATICS = ["a.json", "b/c.md"]
CI_RULE = check_history.load_leak_rule(ROOT / ".github" / "workflows" / "ci.yml")


def _dist_root(tmp_path: Path, version: str = "1.2.3") -> Path:
    root = tmp_path / "root"
    pkg = root / "src" / "rgis_mcp"
    (pkg / "resources_static" / "b").mkdir(parents=True)
    (pkg / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    for rel in STATICS:
        (pkg / "resources_static" / rel).write_text("{}", encoding="utf-8")
    return root


def _wheel(
    dist: Path, version: str = "1.2.3", *, drop: str = "", add: dict[str, str] | None = None
) -> None:
    info = f"rgis_mcp-{version}.dist-info"
    meta = (
        f"Metadata-Version: 2.4\nName: rgis-mcp\nVersion: {version}\n"
        + "".join(f"Project-URL: U{i}, https://example.org/{i}\n" for i in range(5))
        + "Description-Content-Type: text/markdown\n\n# rgis-mcp\n"
    )
    members = {
        "rgis_mcp/__init__.py": f'__version__ = "{version}"\n',
        "rgis_mcp/py.typed": "",
        "rgis_mcp/sanitize.py": f"MARKER = '{LEAK_IP}'\n",  # exempt, as in ci.yml
        **{f"rgis_mcp/resources_static/{rel}": "{}" for rel in STATICS},
        f"{info}/METADATA": meta,
        f"{info}/entry_points.txt": "[console_scripts]\nrgis-mcp = rgis_mcp.__main__:main\n",
        f"{info}/licenses/LICENSE": "MIT",
        f"{info}/licenses/NOTICE": "notice",
        **(add or {}),
    }
    with zipfile.ZipFile(dist / f"rgis_mcp-{version}-py3-none-any.whl", "w") as zf:
        for name, text in members.items():
            if name != drop:
                zf.writestr(name, text)


def _sdist(dist: Path, version: str = "1.2.3", *, add: dict[str, str] | None = None) -> None:
    prefix = f"rgis_mcp-{version}/"
    members = {
        "pyproject.toml": "[project]\n",
        "README.md": "# rgis-mcp\n",
        "LICENSE": "MIT",
        "NOTICE": "notice",
        "CHANGELOG.md": "# Changelog\n",
        "PKG-INFO": "Name: rgis-mcp\n",
        ".gitignore": "*\n",
        "src/rgis_mcp/__init__.py": "",
        **(add or {}),
    }
    with tarfile.open(dist / f"rgis_mcp-{version}.tar.gz", "w:gz") as tf:
        for name, text in members.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(prefix + name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    out = tmp_path / "dist"
    out.mkdir()
    return out


def _check_dist(dist: Path, root: Path) -> list[str]:
    return check_dist.check(dist, root, CI_RULE)


def test_check_dist_passes_a_correct_pair(tmp_path: Path, dist: Path) -> None:
    root = _dist_root(tmp_path)
    _wheel(dist)
    _sdist(dist)
    (dist / ".gitignore").write_text("*\n", encoding="utf-8")
    assert _check_dist(dist, root) == []


@pytest.mark.parametrize(
    ("wheel_kwargs", "sdist_kwargs", "problem"),
    [
        (
            {"drop": "rgis_mcp/resources_static/b/c.md"},
            {},
            "missing rgis_mcp/resources_static/b/c.md",
        ),
        ({"drop": "rgis_mcp/py.typed"}, {}, "missing rgis_mcp/py.typed"),
        ({"drop": "rgis_mcp-1.2.3.dist-info/licenses/NOTICE"}, {}, "licenses/NOTICE"),
        ({"add": {"tests/test_x.py": ""}}, {}, "must not contain tests/test_x.py"),
        ({"add": {"rgis_mcp/__pycache__/x.cpython-313.pyc": ""}}, {}, "__pycache__"),
        ({"add": {"rgis_mcp/data.json": f'"{LEAK_PATH}"'}}, {}, "leak-check pattern matched"),
        ({}, {"add": {"research/dossier.md": ""}}, "must not contain research/dossier.md"),
        ({}, {"add": {"tests/fixtures/x.json": ""}}, "must not contain tests/fixtures/x.json"),
        ({}, {"add": {"scripts/probe_api.py": ""}}, "must not contain scripts/probe_api.py"),
        ({}, {"add": {".env": "X=1"}}, "must not contain .env"),
        ({}, {"add": {"src/rgis_mcp/x.py": f"IP = '{LEAK_IP}'"}}, "leak-check pattern matched"),
    ],
)
def test_check_dist_rules_fire(
    tmp_path: Path,
    dist: Path,
    wheel_kwargs: dict[str, Any],
    sdist_kwargs: dict[str, Any],
    problem: str,
) -> None:
    root = _dist_root(tmp_path)
    _wheel(dist, **wheel_kwargs)
    _sdist(dist, **sdist_kwargs)
    problems = _check_dist(dist, root)
    assert any(problem in p for p in problems), problems


def test_check_dist_wants_exactly_one_pair_at_the_package_version(
    tmp_path: Path, dist: Path
) -> None:
    root = _dist_root(tmp_path, version="1.2.4")
    _wheel(dist)
    _sdist(dist)
    problems = _check_dist(dist, root)
    assert any("want exactly rgis_mcp-1.2.4-py3-none-any.whl" in p for p in problems)
    assert any("want exactly rgis_mcp-1.2.4.tar.gz" in p for p in problems)


def test_check_dist_metadata_rules(tmp_path: Path, dist: Path) -> None:
    root = _dist_root(tmp_path)
    _sdist(dist)
    info = "rgis_mcp-1.2.3.dist-info"
    _wheel(
        dist,
        add={
            f"{info}/METADATA": "Name: rgis-mcp\nVersion: 9.9.9\n\nbody\n",
            f"{info}/entry_points.txt": "[console_scripts]\n",
        },
    )
    problems = "\n".join(_check_dist(dist, root))
    assert "METADATA Version 9.9.9" in problems
    assert "not text/markdown" in problems
    assert "0 Project-URLs" in problems
    assert "entry_points.txt lacks" in problems


def test_check_dist_leak_exemptions_mirror_ci(tmp_path: Path, dist: Path) -> None:
    """A leak string is allowed in an exempt path (tests/test_*.py) and nowhere else."""
    root = _dist_root(tmp_path)
    _wheel(dist)
    leak = {"tests/test_x.py": f"IP = '{LEAK_IP}'"}
    assert CI_RULE.is_exempt("tests/test_x.py")
    assert not CI_RULE.is_exempt("tests/conftest.py")
    _sdist(dist, add=leak)
    problems = _check_dist(dist, root)
    assert problems and not any("leak-check" in p for p in problems), (
        problems
    )  # only "must not contain"


def test_check_dist_cli(tmp_path: Path, dist: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_dist.main([str(tmp_path / "nope")]) == 2
    assert check_dist.main([str(dist), "--root", str(_dist_root(tmp_path))]) == 1
    assert "want exactly" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# check_history (and the shared ci.yml leak rule)
# ---------------------------------------------------------------------------


def test_leak_rule_is_read_from_ci_yml() -> None:
    assert CI_RULE.pattern.search(f"host {LEAK_IP} said")
    assert CI_RULE.pattern.search(LEAK_PATH)
    assert CI_RULE.pattern.search("Elastic" + "SearchParse" + "Exception")
    assert not CI_RULE.pattern.search("the /geodata/ prose mention")
    for exempt in ("src/rgis_mcp/sanitize.py", "scripts/probe_api.py", ".github/workflows/ci.yml"):
        assert CI_RULE.is_exempt(exempt)
    assert CI_RULE.is_exempt("tests/gstore/test_client.py")
    assert not CI_RULE.is_exempt("scripts/check_history.py")
    assert not CI_RULE.is_exempt("src/rgis_mcp/sanitize.py.bak")


def test_leak_rule_parse_errors(tmp_path: Path) -> None:
    bad = tmp_path / "ci.yml"
    bad.write_text("jobs: {}\n", encoding="utf-8")
    with pytest.raises(check_history.RuleError):
        check_history.load_leak_rule(bad)
    bad.write_text("run: if git grep -nE 'x' -- ; then\n", encoding="utf-8")
    with pytest.raises(check_history.RuleError):
        check_history.load_leak_rule(bad)


def _git(repo: Path, *args: str) -> None:
    git = shutil.which("git")
    assert git is not None
    subprocess.run(
        [git, "-c", "user.name=t", "-c", "user.email=t@example.org", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.fixture
def history(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    repo = tmp_path / "hist"
    (repo / ".github" / "workflows").mkdir(parents=True)
    shutil.copy(ROOT / ".github" / "workflows" / "ci.yml", repo / ".github" / "workflows")
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("clean\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    return repo


def test_check_history_clean(history: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_history.main(["--repo", str(history)]) == 0
    assert "history clean: 1 commits" in capsys.readouterr().out


def test_check_history_finds_leaks_removed_later_and_in_messages(
    history: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import gzip

    (history / "notes.md").write_text(f"server at {LEAK_IP}\n", encoding="utf-8")
    (history / "tests").mkdir()
    (history / "tests" / "test_ok.py").write_text(f"IP = '{LEAK_IP}'\n", encoding="utf-8")
    (history / "snap.json.gz").write_bytes(gzip.compress(f'"{LEAK_PATH}"'.encode()))
    _git(history, "add", "-A")
    _git(history, "commit", "-q", "-m", "add notes")
    (history / "notes.md").unlink()
    (history / "snap.json.gz").unlink()
    _git(history, "add", "-A")
    _git(history, "commit", "-q", "-m", f"scrub {LEAK_PATH}")
    _git(history, "tag", "-a", "v0.0.1", "-m", "release")
    assert check_history.main(["--repo", str(history)]) == 1
    out = capsys.readouterr().out
    assert "notes.md:1:" in out
    assert "snap.json.gz" in out
    assert "commit " in out and "message" in out
    assert "test_ok.py" not in out  # exempt, as in ci.yml


def test_check_history_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_history.main(["--repo", str(tmp_path)]) == 2  # no ci.yml
    (tmp_path / "ci.yml").write_text(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert check_history.main(["--repo", str(tmp_path), "--ci", str(tmp_path / "ci.yml")]) == 2
    assert "git failed" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# docker_smoke (against the real in-process HTTP app)
# ---------------------------------------------------------------------------


def _sync_fetch(
    client: Any, loop: asyncio.AbstractEventLoop
) -> Callable[[str, str, bytes | None, Mapping[str, str]], tuple[int, Mapping[str, str], bytes]]:
    def fetch(
        method: str, path: str, body: bytes | None, headers: Mapping[str, str]
    ) -> tuple[int, Mapping[str, str], bytes]:
        future = asyncio.run_coroutine_threadsafe(
            client.request(method, path, content=body, headers=dict(headers)), loop
        )
        response = future.result(timeout=30)
        return (
            response.status_code,
            {k.lower(): v for k, v in response.headers.items()},
            response.content,
        )

    return fetch


async def _smoke(server: RgisServer, version: str, *, guard: bool) -> list[str]:
    async with AppHarness(server) as client:
        fetch = _sync_fetch(client, asyncio.get_running_loop())
        return await asyncio.to_thread(
            docker_smoke.run_checks, fetch, version, expect_host_guard=guard
        )


def _http_config(tmp_path: Path, **server: Any) -> Config:
    return Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "cache")},
            "catalog": {"index_refresh": False},
            "server": {"transport": "http", **server},
        }
    )


async def test_docker_smoke_passes_against_the_http_app(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    config = _http_config(tmp_path, allowed_hosts=["127.0.0.1:8080"])
    server = make_server(transport="http", config=config)
    assert await _smoke(server, __version__, guard=True) == []


async def test_docker_smoke_reports_a_wrong_version(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    server = make_server(transport="http", config=_http_config(tmp_path))
    failures = await _smoke(server, "9.9.9", guard=False)
    assert any("/healthz version" in f for f in failures)
    assert any("rgis_ping version" in f for f in failures)


async def test_docker_smoke_reports_a_missing_host_guard(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    """A non-loopback bind with the guard explicitly off answers any Host: reported."""
    config = _http_config(
        tmp_path,
        bind_address="0.0.0.0",  # noqa: S104 - not bound; in-process app
        dns_rebinding_protection=False,
    )
    server = make_server(transport="http", config=config)
    failures = await _smoke(server, __version__, guard=True)
    assert failures == ["Host evil.example got 200, want 403 or 421"]


def test_docker_smoke_flags_a_broken_server() -> None:
    def fetch(
        method: str, path: str, body: bytes | None, headers: Mapping[str, str]
    ) -> tuple[int, Mapping[str, str], bytes]:
        return 500, {}, b"oops"

    failures = docker_smoke.run_checks(fetch, "0.1.0", expect_host_guard=True)
    for needle in (
        "/healthz status 500",
        "/readyz status 500",
        "GET /mcp status 500",
        "tools/list status 500",
        "tools/list lacks",
        "rgis_ping status 500",
        "resources/read rgis://reference/counties",
        "Host evil.example got 500",
    ):
        assert any(needle in f for f in failures), needle


def test_docker_smoke_parses_json_and_sse() -> None:
    assert docker_smoke._json(b'{"a": 1}') == {"a": 1}
    assert docker_smoke._json(b'event: message\ndata: {"b": 2}\n\n') == {"b": 2}


def test_docker_smoke_cli_unreachable(capsys: pytest.CaptureFixture[str]) -> None:
    code = docker_smoke.main(
        ["--expect-version", "0.1.0", "--base-url", "http://127.0.0.1:9"]  # discard port
    )
    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and "could not reach" in report["failures"][0]
