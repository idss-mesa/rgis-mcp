"""Config precedence, validation and the CLI's offline modes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rgis_mcp.__main__ import main
from rgis_mcp.config import GSTORE_BASE_URL, ConfigError, load_config


def test_defaults_are_polite_and_keyless() -> None:
    cfg = load_config(env={})
    assert cfg.upstream.base_url == GSTORE_BASE_URL == "https://gstore.edacnm.org/apps/rgis/"
    assert cfg.upstream.requests_per_second == 1.0 and cfg.upstream.max_requests_per_call == 8
    assert cfg.raster.enabled is False and cfg.catalog.backend == "gstore"
    assert cfg.catalog.stac_token is None


def test_precedence_flag_over_env_over_yaml(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("server:\n  bind_port: 9000\n  log_level: debug\n", encoding="utf-8")
    env = {"RGIS_MCP_SERVER__BIND_PORT": "9100"}
    cfg = load_config(path, env=env, flag_overrides={"bind_port": 9200})
    assert cfg.server.bind_port == 9200 and cfg.server.log_level == "debug"
    assert load_config(path, env=env).server.bind_port == 9100


def test_base_url_must_be_https_and_gets_trailing_slash() -> None:
    cfg = load_config(env={"RGIS_MCP_UPSTREAM__BASE_URL": "https://rgis.unm.edu/gstore"})
    assert cfg.upstream.base_url == "https://rgis.unm.edu/gstore/"
    with pytest.raises(ConfigError):
        load_config(env={"RGIS_MCP_UPSTREAM__BASE_URL": "http://gstore.unm.edu/apps/rgis/"})


def test_raster_is_stdio_only() -> None:
    cfg = load_config(env={"RGIS_MCP_RASTER__ENABLED": "true"})
    assert cfg.effective_raster_enabled("stdio") and not cfg.effective_raster_enabled("http")


def test_stac_token_is_redacted() -> None:
    cfg = load_config(env={"RGIS_MCP_CATALOG__STAC_TOKEN": "s3cr3t-token"})
    dumped = json.dumps(cfg.model_dump_redacted())
    assert "s3cr3t-token" not in dumped and '"stac_token": "***"' in dumped


def test_unknown_keys_warn(caplog: pytest.LogCaptureFixture) -> None:
    load_config(env={"RGIS_MCP_UPSTREAM__NOPE": "1"})
    assert "upstream.nope" in caplog.text


def test_cli_check_is_offline(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--check"]) == 0
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert report["ok"] is True and report["tools"] == [
        "rgis_browse_themes",
        "rgis_get_dataset",
        "rgis_ping",
        "rgis_preview_features",
        "rgis_render_map",
        "rgis_resolve_place",
        "rgis_search_datasets",
    ]


def test_cli_print_config(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--print-config"]) == 0
    assert "https://gstore.edacnm.org/apps/rgis/" in capsys.readouterr().out


@pytest.mark.parametrize("text", ["- not a mapping\n", "server: [unclosed\n"])
def test_cli_bad_config_exits_2(tmp_path: Path, text: str) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")
    assert main(["--config", str(path)]) == 2


def test_cli_missing_config_exits_2(tmp_path: Path) -> None:
    assert main(["--config", str(tmp_path / "absent.yaml")]) == 2


@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        ("https://gstore.edacnm.org/apps/rgis/", "https://gstore.edacnm.org/apps/rgis/"),
        ("https://GSTORE.EDACNM.ORG/apps/rgis", "https://gstore.edacnm.org/apps/rgis/"),
        ("https://gstore.edacnm.org:443/apps/rgis/", "https://gstore.edacnm.org/apps/rgis/"),
        ("https://rgis.unm.edu/gstoredev/", "https://rgis.unm.edu/gstoredev/"),
        ("https://gstore.unm.edu/apps/rgis/", "https://gstore.unm.edu/apps/rgis/"),
        ("https://rgis.unm.edu/gstore/", "https://rgis.unm.edu/gstore/"),
    ],
)
def test_every_gstore_base_is_a_valid_choice(url: str, canonical: str) -> None:
    """The new host is the default; its proxy and the pre-move bases stay one-line fallbacks."""
    cfg = load_config(env={"RGIS_MCP_UPSTREAM__BASE_URL": url})
    assert cfg.upstream.base_url == canonical


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/",
        "https://gstore.unm.edu/apps/epscor/",
        "https://u:p@gstore.unm.edu/apps/rgis/",
        "https://gstore.unm.edu/apps/rgis/?x=1",
        "https://gstore.edacnm.org/apps/epscor/",
        "https://gstore.edacnm.org/apps/rgis/datasets/",
        "https://rgis.unm.edu/gstorex/",
        "https://edacnm.org/apps/rgis/",
    ],
)
def test_base_url_must_be_allow_listed(url: str) -> None:
    with pytest.raises(ConfigError):
        load_config(env={"RGIS_MCP_UPSTREAM__BASE_URL": url})


def test_non_utf8_config_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_bytes(b"server:\n  log_level: \xff\n")
    assert main(["--config", str(path)]) == 2


def test_env_none_on_a_section_does_not_wipe_yaml(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("server:\n  bind_port: 9000\n", encoding="utf-8")
    cfg = load_config(path, env={"RGIS_MCP_SERVER": "none"})
    assert cfg.server.bind_port == 9000
