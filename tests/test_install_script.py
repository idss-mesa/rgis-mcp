"""scripts/install.sh: agent config edits in a sandboxed HOME (ported from ameriflux-mcp).

The script runs with an empty HOME, a PATH holding only basic tools (no agent CLIs, so
every agent goes through its config file) and ``--command`` pointing at a stub server that
answers ``--version``. It needs no network and no package install, and it never touches the
developer's real agent configs. rgis-mcp is keyless: no identity, no secrets.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "install.sh"
TOOLS = ("bash", "uname", "dirname", "sed", "grep", "head", "tr", "cat")
AGENTS = ("claude", "claude-desktop", "codex", "gemini", "goose", "opencode")

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs a POSIX bash"
)


def stub_server(path: Path, exit_code: int = 0, banner: str = "rgis-mcp 0.1.0") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "{banner}"\nexit {exit_code}\n')
    path.chmod(0o755)
    return path


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    stub_server(tmp_path / "server" / "rgis-mcp")
    return tmp_path


def server(sandbox: Path) -> str:
    return str(sandbox / "server" / "rgis-mcp")


def run(
    sandbox: Path,
    *args: str,
    extra: dict[str, str] | None = None,
    command: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        "HOME": str(sandbox / "home"),
        "PATH": str(sandbox / "bin"),
        "RGIS_INSTALL_PYTHON": sys.executable,
        **(extra or {}),
    }
    cmd = command or server(sandbox)
    return subprocess.run(
        [shutil.which("bash") or "bash", str(SCRIPT), "--command", cmd, "--no-sync", *args],
        env=env,
        cwd=sandbox,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def paths(sandbox: Path) -> dict[str, Path]:
    home = sandbox / "home"
    desktop = (
        home / "Library/Application Support/Claude/claude_desktop_config.json"
        if sys.platform == "darwin"
        else home / ".config/Claude/claude_desktop_config.json"
    )
    return {
        "claude-desktop": desktop,
        "codex": home / ".codex/config.toml",
        "gemini": home / ".gemini/settings.json",
        "goose": home / ".config/goose/config.yaml",
        "opencode": home / ".config/opencode/opencode.json",
    }


def seed(sandbox: Path) -> dict[str, Path]:
    """Pre-existing configs, each with an unrelated entry that must survive."""
    p = paths(sandbox)
    for path in p.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    p["claude-desktop"].write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    p["gemini"].write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}))
    p["codex"].write_text('model = "o4"\n\n[mcp_servers.other]\ncommand = "x"\n')
    p["goose"].write_text(
        "GOOSE_PROVIDER: openai\nextensions:\n  developer:\n    enabled: true\n    type: builtin\n"
    )
    p["opencode"].write_text(json.dumps({"mcp": {"servers": {"other": {"type": "local"}}}}))
    return p


def entries(p: dict[str, Path]) -> dict[str, dict[str, object]]:
    goose = yaml.safe_load(p["goose"].read_text())
    return {
        "claude-desktop": json.loads(p["claude-desktop"].read_text())["mcpServers"],
        "gemini": json.loads(p["gemini"].read_text())["mcpServers"],
        "codex": tomllib.loads(p["codex"].read_text())["mcp_servers"],
        "goose": goose["extensions"],
        "opencode": json.loads(p["opencode"].read_text())["mcp"]["servers"],
    }


def test_install_writes_every_config_without_env(sandbox: Path) -> None:
    p = seed(sandbox)
    srv = server(sandbox)
    result = run(sandbox, "--agents", "all")
    assert result.returncode == 0, result.stderr
    assert "rgis-mcp 0.1.0" in result.stdout
    assert "No account or key needed" in result.stdout
    found = entries(p)
    for agent, servers in found.items():
        assert "other" in servers or "developer" in servers, agent
    assert found["claude-desktop"]["rgis"] == {"command": srv, "args": []}
    assert found["gemini"]["rgis"] == {"command": srv, "args": []}
    assert found["codex"]["rgis"] == {"command": srv, "args": []}
    goose = found["goose"]["rgis"]
    assert isinstance(goose, dict)
    assert goose["cmd"] == srv and goose["envs"] == {} and goose["type"] == "stdio"
    assert "RGIS" in goose["description"]
    assert found["opencode"]["rgis"] == {"type": "local", "command": [srv]}
    assert json.loads(p["gemini"].read_text())["theme"] == "dark"
    assert tomllib.loads(p["codex"].read_text())["model"] == "o4"
    for path in p.values():
        assert Path(f"{path}.bak").exists()


def test_env_setting_lands_in_every_config(sandbox: Path) -> None:
    p = paths(sandbox)
    env = {"RGIS_MCP_CACHE__DISK_DIR": "/x", "RGIS_MCP_CATALOG__INDEX_REFRESH": "false"}
    args = [a for k, v in env.items() for a in ("--env", f"{k}={v}")]
    result = run(sandbox, "--agents", "all", *args)
    assert result.returncode == 0, result.stderr
    found = entries(p)
    assert found["claude-desktop"]["rgis"]["env"] == env  # type: ignore[index]
    assert found["gemini"]["rgis"]["env"] == env  # type: ignore[index]
    assert found["codex"]["rgis"]["env"] == env  # type: ignore[index]
    assert found["goose"]["rgis"]["envs"] == env  # type: ignore[index]
    assert found["opencode"]["rgis"]["environment"] == env  # type: ignore[index]


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ("RGIS_MCP_CATALOG__STAC_TOKEN=abc", "secrets are not stored by the installer"),
        ("FOO=bar", "RGIS_MCP_<SECTION>__<FIELD>"),
        ("RGIS_MCP_server__log_level=debug", "RGIS_MCP_<SECTION>__<FIELD>"),
        ("AMERIFLUX_USER_ID=x", "RGIS_MCP_<SECTION>__<FIELD>"),
        ("RGIS_MCP_CACHE__DISK_DIR", "KEY=VALUE"),
    ],
)
def test_env_refuses_secrets_and_foreign_keys(sandbox: Path, setting: str, message: str) -> None:
    result = run(sandbox, "--agents", "codex", "--env", setting)
    assert result.returncode == 2
    assert message in result.stderr
    assert "abc" not in result.stderr  # the refused value is not echoed
    assert not paths(sandbox)["codex"].exists()


def test_rerun_is_idempotent_and_uninstall_removes_only_rgis(sandbox: Path) -> None:
    p = seed(sandbox)
    assert run(sandbox, "--agents", "all").returncode == 0
    again = run(sandbox, "--agents", "all")
    assert again.returncode == 0, again.stderr
    assert again.stdout.count("already up to date") == len(p)
    removed = run(sandbox, "--agents", "all", "--uninstall")
    assert removed.returncode == 0, removed.stderr
    for agent, servers in entries(p).items():
        assert "rgis" not in servers, agent
        assert servers, agent  # the unrelated entry is still there


def test_dry_run_writes_nothing(sandbox: Path) -> None:
    result = run(sandbox, "--agents", "all", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "dry run: nothing will be written" in result.stdout
    assert '"rgis"' in result.stdout
    assert not any(path.exists() for path in paths(sandbox).values())


def test_custom_name(sandbox: Path) -> None:
    result = run(sandbox, "--agents", "codex", "--name", "nm-rgis")
    assert result.returncode == 0, result.stderr
    assert "nm-rgis" in tomllib.loads(paths(sandbox)["codex"].read_text())["mcp_servers"]
    bad = run(sandbox, "--agents", "codex", "--name", "a b")
    assert bad.returncode == 2


def test_a_server_that_does_not_start_is_not_registered(sandbox: Path) -> None:
    broken = str(stub_server(sandbox / "broken" / "rgis-mcp", exit_code=1))
    result = run(sandbox, "--agents", "claude-desktop,codex", command=broken)
    assert result.returncode == 1
    assert "nothing was registered" in result.stderr
    assert not any(path.exists() for path in paths(sandbox).values())

    preview = run(sandbox, "--agents", "codex", "--dry-run", command=broken)
    assert preview.returncode == 0, preview.stderr
    assert "a real install would stop here" in preview.stderr

    forced = run(sandbox, "--agents", "codex", "--no-verify", command=broken)
    assert forced.returncode == 0, forced.stderr
    assert paths(sandbox)["codex"].exists()


def test_a_command_that_is_not_rgis_mcp_is_not_registered(sandbox: Path) -> None:
    other = str(stub_server(sandbox / "other" / "rgis-mcp", banner="ameriflux-mcp 0.1.0"))
    result = run(sandbox, "--agents", "codex", command=other)
    assert result.returncode == 1
    assert not paths(sandbox)["codex"].exists()


def test_missing_command_is_not_registered(sandbox: Path) -> None:
    result = run(sandbox, "--agents", "codex", command=str(sandbox / "nope" / "rgis-mcp"))
    assert result.returncode == 1
    assert not paths(sandbox)["codex"].exists()


def test_unknown_agent_is_a_usage_error_before_any_write(sandbox: Path) -> None:
    result = run(sandbox, "--agents", "codex,nope")
    assert result.returncode == 2
    assert "unknown agent 'nope'" in result.stderr
    assert not paths(sandbox)["codex"].exists()


def test_no_agent_detected(sandbox: Path) -> None:
    result = run(sandbox)
    assert result.returncode == 1
    assert "No supported agents detected" in result.stderr


def test_detects_agents_from_their_config_files(sandbox: Path) -> None:
    p = seed(sandbox)
    result = run(sandbox)
    assert result.returncode == 0, result.stderr
    assert "Detected agents: claude-desktop codex gemini goose opencode" in result.stdout
    assert all("rgis" in servers for servers in entries(p).values())


def test_project_scope_writes_project_files(sandbox: Path) -> None:
    result = run(sandbox, "--agents", "codex,gemini,opencode", "--scope", "project")
    assert result.returncode == 0, result.stderr
    assert (sandbox / ".codex" / "config.toml").exists()
    assert (sandbox / ".gemini" / "settings.json").exists()
    assert (sandbox / "opencode.json").exists()
    assert not any(path.exists() for path in paths(sandbox).values())
    assert run(sandbox, "--scope", "galaxy", "--agents", "codex").returncode == 2


def test_help_lists_every_agent_and_option(sandbox: Path) -> None:
    result = run(sandbox, "--help")
    assert result.returncode == 0
    for word in AGENTS:
        assert word in result.stdout
    for option in (
        "--agents",
        "--scope",
        "--name",
        "--command",
        "--env",
        "--prefer-files",
        "--uninstall",
        "--dry-run",
        "--no-sync",
        "--no-verify",
        "-h, --help",
    ):
        assert option in result.stdout, option
    assert "claude mcp add" in result.stdout
    assert "no account, key or secret" in result.stdout
    assert "set -euo" not in result.stdout  # the help stops at the header
    assert os.access(SCRIPT, os.X_OK)


def test_script_is_keyless_and_has_no_literal_home_path() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "/home/" not in text and "AMERIFLUX" not in text.upper()
    for word in ("--with-identity", "SECRET_KEYS", "mask("):
        assert word not in text


STUB = """#!/bin/sh
printf '%s\\n' "$0 $*" >> "$STUB_LOG"
if [ "$2" = get ]; then exit "${STUB_GET_EXIT:-1}"; fi
echo "stored: $*"
"""


@pytest.mark.parametrize("registered", [False, True])
def test_agent_clis_receive_mcp_add(sandbox: Path, registered: bool) -> None:
    log = sandbox / "argv.log"
    for cli in ("claude", "codex", "gemini"):
        stub = sandbox / "bin" / cli
        stub.write_text(STUB)
        stub.chmod(0o755)
    extra = {"STUB_LOG": str(log), "STUB_GET_EXIT": "0" if registered else "1"}
    result = run(
        sandbox,
        "--agents",
        "claude,codex,gemini",
        "--env",
        "RGIS_MCP_SERVER__LOG_LEVEL=debug",
        extra=extra,
    )
    assert result.returncode == 0, result.stderr
    assert "stored:" in result.stdout
    calls = [line.split(" ", 1)[1] for line in log.read_text().splitlines()]
    adds = [c for c in calls if " add " in f" {c} "]
    srv = server(sandbox)
    env = "RGIS_MCP_SERVER__LOG_LEVEL=debug"
    assert f"mcp add --scope user rgis -e {env} -- {srv}" in adds
    assert f"mcp add rgis --env {env} -- {srv}" in adds
    assert f"mcp add --scope user --transport stdio -e {env} rgis {srv}" in adds
    removes = [c for c in calls if c.startswith("mcp remove")]
    assert removes == (["mcp remove --scope user rgis", "mcp remove rgis"] if registered else [])
    assert not any(path.exists() for path in paths(sandbox).values())  # CLIs, not files


def test_agent_cli_uninstall(sandbox: Path) -> None:
    log = sandbox / "argv.log"
    for cli in ("claude", "codex", "gemini"):
        stub = sandbox / "bin" / cli
        stub.write_text(STUB)
        stub.chmod(0o755)
    result = run(
        sandbox, "--agents", "claude,codex,gemini", "--uninstall", extra={"STUB_LOG": str(log)}
    )
    assert result.returncode == 0, result.stderr
    calls = [line.split(" ", 1)[1] for line in log.read_text().splitlines()]
    assert calls == [
        "mcp remove --scope user rgis",
        "mcp remove rgis",
        "mcp remove --scope user rgis",
    ]
