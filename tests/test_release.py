"""Release metadata and publish gates: versions agree, server.json is valid, the image is
unprivileged, and nothing publishes or deploys while the repository is private."""

from __future__ import annotations

import json
import logging
import re
import tomllib
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

from rgis_mcp import __version__
from rgis_mcp.config import CacheConfig, load_config
from scripts import check_release

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
SERVER_JSON: dict[str, Any] = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
PYPROJECT: dict[str, Any] = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PROJECT: dict[str, Any] = PYPROJECT["project"]
README = (ROOT / "README.md").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
PUBLIC = "github.event.repository.visibility == 'public'"
PUBLISHERS = ("pypa/gh-action-pypi-publish", "gh release", "actions/deploy-pages")
OUTWARD = (
    "gh-action-pypi-publish",
    "mcp-publisher",
    "gh release",
    "docker push",
    "docker login",
    "ghcr.io/idss-mesa",
)


def _workflow(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    data["on"] = data.pop(True, data.get("on"))  # PyYAML reads the bare key `on` as True
    return data


def _uv_pin(text: str) -> str:
    found = re.search(r'UV_VERSION:\s*"(\d+\.\d+\.\d+)"', text)
    assert found, "no UV_VERSION pin"
    return found.group(1)


def test_readme_mcp_name_matches_server_json() -> None:
    """PyPI ownership verification for the MCP registry."""
    names = re.findall(r"<!-- mcp-name: (\S+) -->", README)
    assert names == [SERVER_JSON["name"]] == ["io.github.idss-mesa/rgis-mcp"]


def test_versions_agree() -> None:
    """__version__, server.json, CITATION.cff and a dated CHANGELOG heading agree.

    Fails until ``scripts/bump_version.py X.Y.Z --date ...`` has run for __version__.
    """
    assert PROJECT["dynamic"] == ["version"]
    assert check_release.check(ROOT) == []


def test_server_json_validates_against_the_registry_schema() -> None:
    schema = json.loads(
        (ROOT / "tests" / "data" / "server.schema.2025-12-11.json").read_text(encoding="utf-8")
    )
    assert SERVER_JSON["$schema"].endswith("/2025-12-11/server.schema.json")
    jsonschema.validate(SERVER_JSON, schema)
    assert len(SERVER_JSON["description"]) <= 100
    assert "remotes" not in SERVER_JSON  # no hosted deployment
    (package,) = SERVER_JSON["packages"]
    assert package["registryType"] == "pypi" and package["identifier"] == PROJECT["name"]
    assert package["transport"] == {"type": "stdio"}
    assert package["version"] == SERVER_JSON["version"] == __version__


def test_server_json_env_vars_are_real_settings(caplog: pytest.LogCaptureFixture) -> None:
    variables = SERVER_JSON["packages"][0]["environmentVariables"]
    names = [v["name"] for v in variables]
    assert all(name.startswith("RGIS_MCP_") for name in names)
    assert "RGIS_MCP_CATALOG__STAC_TOKEN" not in names
    assert not any(v.get("isSecret") for v in variables)
    sample = {"boolean": "false", "filepath": "/tmp/rgis-cache", "string": "x"}
    rounds = [{v["name"]: v.get("choices", [sample[v["format"]]])[0] for v in variables}]
    for v in variables:
        rounds.extend({v["name"]: choice} for choice in v.get("choices", []))
    for env in rounds:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="rgis_mcp.config"):
            load_config(env=env)
        assert not [r for r in caplog.records if "unknown key" in r.getMessage()], env
    config = load_config(env=rounds[0])
    assert config.catalog.index_refresh is False
    assert config.cache.disk_dir == Path("/tmp/rgis-cache").resolve()


def test_pyproject_ready_for_pypi() -> None:
    classifiers = PROJECT["classifiers"]
    assert "Development Status :: 3 - Alpha" in classifiers
    assert "Typing :: Typed" in classifiers
    assert not any(c.startswith("License ::") for c in classifiers)  # PEP 639 license = "MIT"
    assert PROJECT["license"] == "MIT" and PROJECT["readme"] == "README.md"
    assert (ROOT / "src" / "rgis_mcp" / "py.typed").exists()
    urls = PROJECT["urls"]
    assert len(urls) == 5
    for url in urls.values():
        assert url.startswith(
            ("https://github.com/idss-mesa/rgis-mcp", "https://idss-mesa.github.io/rgis-mcp/")
        ), url
    assert PROJECT["scripts"] == {"rgis-mcp": "rgis_mcp.__main__:main"}


def test_sdist_ships_no_tests_until_the_licence_is_settled() -> None:
    sdist = PYPROJECT["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sorted(sdist["include"]) == sorted(
        ["/src/rgis_mcp", "/README.md", "/CHANGELOG.md", "/LICENSE", "/NOTICE", "/pyproject.toml"]
    )
    wheel = PYPROJECT["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel == {"packages": ["src/rgis_mcp"]}


def test_readme_has_no_repo_relative_links() -> None:
    """PyPI renders README.md frozen at upload: a repository-relative link is dead there."""
    for target in re.findall(r"\]\(([^)\s]+)\)", README):
        assert target.startswith(("https://", "http://", "#", "mailto:")), target


def test_dockerfile_is_pinned_and_unprivileged() -> None:
    text = DOCKERFILE
    assert re.search(r"FROM python:3\.13\.\d+-slim-\w+@sha256:[0-9a-f]{64} AS build", text)
    assert len(re.findall(r"^FROM python:3\.13\.\d+-slim-\w+@sha256:[0-9a-f]{64}", text, re.M)) == 2
    uv = re.search(r"ghcr\.io/astral-sh/uv:(\d+\.\d+\.\d+)(@sha256:[0-9a-f]{64})?\s", text)
    assert uv, "uv must be pinned to an exact version"  # a digest is added at the next bump
    assert "uv:latest" not in text
    assert uv.group(1) == _uv_pin((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    assert uv.group(1) == _uv_pin((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    assert "--uid 10001" in text and "\nUSER rgis" in text
    assert "--frozen --no-dev --no-editable" in text and "--extra" not in text
    for env in (
        "RGIS_MCP_SERVER__TRANSPORT=http",
        "RGIS_MCP_SERVER__BIND_ADDRESS=0.0.0.0",
        "RGIS_MCP_SERVER__ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080",  # fails closed
        "RGIS_MCP_CACHE__DISK_DIR=/var/cache/rgis-mcp",
    ):
        assert env in text, env
    assert "VOLUME /var/cache/rgis-mcp" in text
    assert "install -d -o rgis -g rgis -m 0700 /var/cache/rgis-mcp" in text
    healthcheck = text[text.index("HEALTHCHECK") :]
    assert "RGIS_MCP_SERVER__BIND_PORT" in healthcheck and "/healthz" in healthcheck
    assert 'CMD ["rgis-mcp"]' in text  # no flags: the environment controls transport and bind
    assert "STAC_TOKEN" not in text and "/home/" not in text


def test_image_allowed_hosts_parse_to_the_guarded_list() -> None:
    found = re.search(r"RGIS_MCP_SERVER__ALLOWED_HOSTS=(\S+)", DOCKERFILE)
    assert found
    config = load_config(env={"RGIS_MCP_SERVER__ALLOWED_HOSTS": found.group(1)})
    assert config.server.allowed_hosts == ["localhost:8080", "127.0.0.1:8080"]


def test_the_image_disk_cache_is_capped() -> None:
    """The image turns the disk cache on over http, so the cache must have a size cap."""
    assert "RGIS_MCP_CACHE__DISK_DIR=" in DOCKERFILE
    assert "disk_max_mb" in CacheConfig.model_fields


def test_dockerignore_keeps_secrets_and_research_out() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for entry in (".env", ".env.*", ".git", ".claude", "research", "tests", "scripts", "docs"):
        assert entry in ignored, entry


def test_compose_binds_loopback_and_is_read_only() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    (service,) = compose["services"].values()
    assert service["ports"] and all(p.startswith("127.0.0.1:") for p in service["ports"])
    assert service["read_only"] is True and "/tmp" in service["tmpfs"]
    assert any(v.endswith(":/var/cache/rgis-mcp") for v in service["volumes"])
    env = service["environment"]
    hosts = re.fullmatch(r"\$\{ALLOWED_HOSTS:-(.+)\}", env["RGIS_MCP_SERVER__ALLOWED_HOSTS"])
    assert hosts and hosts.group(1)
    assert "RGIS_MCP_CACHE__DISK_MAX_MB" in env
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "STAC_TOKEN" not in text and "replicas" not in text


def test_release_workflow_is_gated() -> None:
    wf = _workflow(WORKFLOWS / "release.yml")
    assert set(wf["on"]) == {"push", "workflow_dispatch"}
    assert wf["on"]["push"] == {"tags": ["v*"]}
    assert set(wf["on"]["workflow_dispatch"]["inputs"]) == {"tag", "confirm"}
    assert wf["permissions"] == {"contents": "read"}
    jobs: dict[str, Any] = wf["jobs"]
    verify = jobs["verify"]
    assert "environment" not in verify and "permissions" not in verify
    steps = json.dumps(verify["steps"])
    for needed in ("check_release.py --tag", "check_dist.py dist", "pytest", "merge-base"):
        assert needed in steps, needed
    publishing = [
        name for name, job in jobs.items() if any(p in json.dumps(job) for p in PUBLISHERS)
    ]
    assert sorted(publishing) == ["github-release", "publish-pypi"]
    for name in publishing:
        job = jobs[name]
        assert PUBLIC in job["if"] and "vars.PUBLISH_ENABLED == 'true'" in job["if"], name
        assert "needs.verify.outputs.publish == 'true'" in job["if"], name
        needs = job["needs"] if isinstance(job["needs"], list) else [job["needs"]]
        assert "verify" in needs, name
    assert jobs["publish-pypi"]["environment"] == "pypi"
    assert jobs["publish-pypi"]["permissions"] == {"id-token": "write"}
    assert "publish-pypi" in jobs["github-release"]["needs"]
    gate = next(s for s in verify["steps"] if s.get("id") == "gate")
    assert gate["env"]["VISIBILITY"] == "${{ github.event.repository.visibility }}"
    assert '"$CONFIRM" = "publish $TAG"' in gate["run"]
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "secrets." not in text  # trusted publishing only
    assert "private == false" not in text and "repository.private" not in text


def test_no_other_workflow_publishes() -> None:
    """Only release.yml publishes; docs.yml (if present) deploys only from a public repo."""
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        wf = _workflow(path)
        if path.name != "release.yml":
            for word in OUTWARD:
                assert word not in text, (path.name, word)
        if "id-token: write" in text or "id-token" in json.dumps(wf):
            assert path.name in ("release.yml", "docs.yml"), path.name
        for name, job in (wf.get("jobs") or {}).items():
            conditions = [str(job.get("if", ""))] + [
                str(step.get("if", "")) for step in job.get("steps") or []
            ]
            for condition in conditions:
                # `private == false` and `!...private` both pass when the field is null.
                assert "repository.private" not in condition, (path.name, name)
            if any(p in json.dumps(job) for p in PUBLISHERS):
                assert PUBLIC in str(job.get("if", "")), (path.name, name)
        if path.name == "docs.yml":
            deploying = [
                job
                for job in (wf.get("jobs") or {}).values()
                if "actions/deploy-pages" in json.dumps(job)
            ]
            assert deploying, "docs.yml has no deploy job"
            for job in deploying:
                condition = str(job.get("if", ""))
                assert "vars.RGIS_DOCS_DEPLOY == 'true'" in condition
                assert "refs/heads/main" in condition and "pull_request" in condition


def test_ci_runs_the_release_checks_and_an_offline_docker_smoke() -> None:
    wf = _workflow(WORKFLOWS / "ci.yml")
    jobs: dict[str, Any] = wf["jobs"]
    test_steps = json.dumps(jobs["test"]["steps"])
    for needed in ("check_release.py", "check_dist.py dist", "shellcheck scripts/install.sh"):
        assert needed in test_steps, needed
    docker = json.dumps(jobs["docker"]["steps"])
    assert "--network none" in docker and "--read-only" in docker
    assert "--expect-host-guard" in docker and "docker_smoke.py" in docker
    assert "RGIS_MCP_CATALOG__INDEX_REFRESH=false" in docker
    leak = json.dumps(jobs["leak-check"]["steps"])
    assert "git grep -nE" in leak  # the rule check_history.py and check_dist.py read
