"""Regression tests for the confirmed v0.2 review findings (numbered as in the review, 0-based).

#0 the sdist include list is anchored; #1 the go-public order puts the publish gates
first; #2 the image keeps its Host guard when ALLOWED_HOSTS is emptied; #3 the stream
parser survives huge JSON integers; #4 corrupt disk-cache times are a miss; #5 the plain
WFS route always needs MAXFEATURES; #6/#8-#12 the docs describe what is built; #13 the
MESA draft registers ``uvx rgis-mcp``. Plus the rgis_ping disk-cache report, the README
status and the agent-workflow banner. All offline; synthetic upstream bodies only.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tarfile
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rgis_mcp.access.geojson import parse_feature_page
from rgis_mcp.access.gml import GmlError
from rgis_mcp.config import Config, load_config
from rgis_mcp.context import UpstreamStats
from rgis_mcp.errors import RgisApiError
from rgis_mcp.gstore import endpoints as ep
from rgis_mcp.gstore.cache import DiskCache
from rgis_mcp.gstore.client import GstoreClient
from rgis_mcp.server import RgisServer
from rgis_mcp.transport.streamable_http import transport_security
from tests.fixture_router import BASE, VECTOR_TYPENAME, VECTOR_UUID, FixtureRouter, Reply, key_for
from tests.helpers import call_ok
from tests.helpers.asgi import AppHarness, rpc

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
HUGE = "1" + "0" * 400  # 401 digits: a Python int, too large for a float
WFS_URL = BASE + f"datasets/{VECTOR_UUID}/services/ogc/wfs"
ABQ = [-106.70, 35.05, -106.60, 35.12]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _flat(path: Path) -> str:
    return " ".join(_text(path).split())


# ------------------------------------------------------------------ #0 sdist include


def test_sdist_include_entries_are_anchored_at_the_root() -> None:
    pyproject = tomllib.loads(_text(ROOT / "pyproject.toml"))
    include = pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    # Unanchored entries are gitignore-style: "README.md" would also ship featuring/README.md.
    assert include and all(entry.startswith("/") for entry in include), include


def test_built_sdist_ships_no_nested_readme(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    done = subprocess.run(
        [uv, "build", "--offline", "--sdist", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if done.returncode != 0:
        pytest.skip(f"offline sdist build unavailable: {done.stderr.strip()[-200:]}")
    (sdist,) = tmp_path.glob("*.tar.gz")
    with tarfile.open(sdist) as tar:
        names = [m.name.split("/", 1)[1] for m in tar.getmembers() if "/" in m.name]
    outside = sorted(n for n in names if not n.startswith("src/rgis_mcp/"))
    assert outside == sorted(
        [
            ".gitignore",
            "CHANGELOG.md",
            "LICENSE",
            "NOTICE",
            "PKG-INFO",
            "README.md",
            "pyproject.toml",
        ]
    ), outside


# ------------------------------------------------------------------ #1 go-public order


def test_go_public_sets_publish_enabled_only_after_the_gates() -> None:
    text = _text(ROOT / "RELEASING.md")
    switches = text[text.index("6. **Switches, in this order") : text.index("## Docker")]
    environment = switches.index(
        "create the\n      `pypi` environment with the owner as required reviewer"
    )
    ruleset = switches.index("tag ruleset protecting `v*`")
    publisher = switches.index("pending trusted publisher")
    enable = switches.index("`PUBLISH_ENABLED=true`")
    assert environment < publisher < enable and ruleset < enable
    assert "run no manual Release dispatch" in switches


# ------------------------------------------------------------------ #2 image Host guard


def _image_server_env() -> dict[str, str]:
    dockerfile = _text(ROOT / "Dockerfile")
    return dict(re.findall(r"(RGIS_MCP_SERVER__[A-Z_]+)=(\S+)", dockerfile))


def test_image_env_keeps_the_guard_on_with_an_empty_allow_list() -> None:
    env = _image_server_env()
    assert env["RGIS_MCP_SERVER__DNS_REBINDING_PROTECTION"] == "true"
    config = load_config(env={**env, "RGIS_MCP_SERVER__ALLOWED_HOSTS": ""})
    assert config.server.bind_address == "0.0.0.0"  # noqa: S104  (the image's own bind)
    assert config.server.allowed_hosts == []
    settings = transport_security(config.server)
    assert settings is not None and settings.enable_dns_rebinding_protection is True
    assert settings.allowed_hosts == []


@pytest.mark.parametrize(
    ("override", "host", "status"),
    [
        (None, "localhost:8080", 200),
        (None, "evil.example", 421),
        ("", "evil.example", 421),  # an emptied ALLOWED_HOSTS fails closed
        ("", "localhost:8080", 421),
    ],
)
async def test_image_host_guard_over_http(
    make_server: Callable[..., RgisServer],
    config: Config,
    override: str | None,
    host: str,
    status: int,
) -> None:
    env = _image_server_env()
    if override is not None:
        env["RGIS_MCP_SERVER__ALLOWED_HOSTS"] = override
    cfg = config.model_copy(deep=True)
    cfg.server = load_config(env=env).server
    server = make_server(transport="http", config=cfg)
    async with AppHarness(server, base_url=f"http://{host}") as client:
        response, _ = await rpc(client, "tools/list")
    assert response.status_code == status


def test_compose_also_forces_the_guard_on() -> None:
    compose = _text(ROOT / "docker-compose.yml")
    assert 'RGIS_MCP_SERVER__DNS_REBINDING_PROTECTION: "true"' in compose


# ------------------------------------------------------------------ #3 stream integers


def test_stream_parser_keeps_a_huge_integer_property_as_text() -> None:
    page = json.loads('{"features":[{"properties":{"PARCEL":' + HUGE + ',"N":7}}]}')
    result = parse_feature_page(page, max_value_chars=500)
    props = result.features[0]["properties"]
    assert props["PARCEL"] == HUGE and props["N"] == "7"


def test_stream_parser_treats_a_huge_coordinate_as_malformed() -> None:
    body = '{"features":[{"geometry":{"type":"Point","coordinates":[' + HUGE + ",1]}}]}"
    result = parse_feature_page(json.loads(body))
    assert result.features[0]["geometry"] is None
    assert any("malformed geometry" in w for w in result.warnings)


def test_stream_parser_backstop_raises_gml_error() -> None:
    # Over Python's 4300-digit int-to-str limit: only reachable from a non-JSON payload.
    page: dict[str, Any] = {"features": [{"properties": {"P": 10**5000}}]}
    with pytest.raises(GmlError):
        parse_feature_page(page)


async def test_preview_falls_back_to_a_stream_page_with_huge_numbers(
    srv: RgisServer, router: FixtureRouter
) -> None:
    caps = key_for(
        "GET", WFS_URL, {"SERVICE": "WFS", "VERSION": "1.0.0", "REQUEST": "GetCapabilities"}
    )
    router.add(caps, Reply(520, b"Server Error", "text/plain"))
    stream = key_for("GET", BASE + f"datasets/{VECTOR_UUID}/dataset.geojson", {"limit": "3"})
    body = (
        '{"type":"FeatureCollection","features":[{"type":"Feature","properties":{"PARCEL":'
        + HUGE
        + '},"geometry":{"type":"Point","coordinates":['
        + HUGE
        + ",35.1]}}]}"
    )
    router.add(stream, Reply(200, body.encode(), "application/json"))
    out = await call_ok(
        srv, "rgis_preview_features", {"uuid": VECTOR_UUID, "bbox": ABQ, "limit": 2}
    )
    assert out["via"] == "stream" and out["areaApplied"] is False
    feature = out["features"][0]
    assert feature["properties"]["PARCEL"] == HUGE and feature.get("geometry") is None


# ------------------------------------------------------------------ #4 disk cache times


@pytest.mark.parametrize("family", ["index", "records"])
@pytest.mark.parametrize(
    ("field", "raw"),
    [
        ("expiresAt", HUGE),  # OverflowError before the fix
        ("expiresAt", "1e999"),  # inf: served forever before the fix
        ("expiresAt", "-1e999"),
        ("expiresAt", "true"),
        ("expiresAt", "99999999999999"),  # far beyond any TTL
        ("storedAt", HUGE),
        ("storedAt", "1e999"),
        ("storedAt", "null"),
    ],
)
def test_corrupt_record_times_are_a_miss_and_deleted(
    tmp_path: Path, family: str, field: str, raw: str
) -> None:
    disk = DiskCache(tmp_path, wall_clock=lambda: 1_800_000_000.0)
    disk.write(family, "k", {"a": 1}, 100)
    path = disk._path(family, "k")
    record = json.loads(path.read_text())
    record[field] = "@@"
    path.write_text(json.dumps(record).replace('"@@"', raw))
    assert disk.read(family, "k") is None
    assert not path.exists()


def test_a_sound_record_still_reads(tmp_path: Path) -> None:
    disk = DiskCache(tmp_path, wall_clock=lambda: 1_800_000_000.0)
    disk.write("index", "k", {"a": 1}, 100)
    value, expires_at, stored_at = disk.read("index", "k") or (None, 0.0, 0.0)
    assert value == {"a": 1} and expires_at == 1_800_000_100.0 and stored_at == 1_800_000_000.0
    # A record without storedAt (older writer) still reads, stamped with the wall clock.
    path = disk._path("index", "k")
    record = json.loads(path.read_text())
    del record["storedAt"]
    path.write_text(json.dumps(record))
    assert disk.read("index", "k") == ({"a": 1}, 1_800_000_100.0, 1_800_000_000.0)


# ------------------------------------------------------------------ #5 WFS MAXFEATURES

HITS_WITHOUT_MAXFEATURES = [
    ("SERVICE", "WFS"),
    ("REQUEST", "GetFeature"),
    ("TYPENAME", VECTOR_TYPENAME),
    ("RESULTTYPE", "hits"),
]


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_plain_wfs_route_refuses_a_hits_request(version: str) -> None:
    params = [("VERSION", version), *HITS_WITHOUT_MAXFEATURES]
    with pytest.raises(ep.EndpointRefused):
        ep.check_params("wfs", params)
    with pytest.raises(ep.EndpointRefused, match="not allowed"):
        ep.check_params("wfs", [*params, ("MAXFEATURES", "5")])
    if version == "1.1.0":
        ep.check_params("wfs-hits", params)  # counts have their own, pinned route
    else:
        with pytest.raises(ep.EndpointRefused):
            ep.check_params("wfs-hits", params)


async def test_a_redirect_to_an_uncapped_hits_request_is_refused(
    make_client: Callable[..., GstoreClient], router: FixtureRouter
) -> None:
    hop = (
        f"/apps/rgis/datasets/{VECTOR_UUID}/services/ogc/wfs?SERVICE=WFS&VERSION=1.0.0"
        f"&REQUEST=GetFeature&TYPENAME={VECTOR_TYPENAME}&RESULTTYPE=hits"
    )
    router.inject(Reply(302, b"", "", {"location": hop}))
    params = [
        ("SERVICE", "WFS"),
        ("VERSION", "1.0.0"),
        ("REQUEST", "GetFeature"),
        ("TYPENAME", VECTOR_TYPENAME),
        ("MAXFEATURES", "5"),
    ]
    with pytest.raises(RgisApiError) as info:
        await make_client().request(
            "GET", WFS_URL, family="wfs", stats=UpstreamStats(max_requests=8), params=params
        )
    assert "outside the allow-list" in info.value.detail
    assert len(router.calls) == 1


# ------------------------------------------------------------------ rgis_ping disk report


async def test_ping_reports_the_disk_cache_without_its_path(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    disk_dir = tmp_path / "disk-cache"
    cfg = Config.model_validate(
        {"cache": {"disk_dir": str(disk_dir)}, "catalog": {"index_refresh": False}}
    )
    server = make_server(config=cfg)
    payload = await call_ok(server, "rgis_ping")
    cache = payload["health"]["cache"]
    assert cache["disk"] is True and cache["diskHits"] == 0
    assert cache["diskMaxBytes"] == cfg.cache.disk_max_mb * 1024 * 1024
    # No sweep has run yet in this process: the sweep fields are absent (null).
    assert cache.get("diskFiles") is None and cache.get("diskPruned") is None
    text = json.dumps(payload)
    assert str(tmp_path) not in text and str(disk_dir) not in text
    assert not any("Early build" in note for note in payload["notes"])


async def test_ping_formats_the_last_sweep_as_iso(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    cfg = Config.model_validate(
        {"cache": {"disk_dir": str(tmp_path / "c")}, "catalog": {"index_refresh": False}}
    )
    server = make_server(config=cfg)
    report = await server.gstore.cache.maintain()
    assert report is not None
    cache = (await call_ok(server, "rgis_ping"))["health"]["cache"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", cache["diskPruned"])
    assert isinstance(cache["diskFiles"], int) and isinstance(cache["diskBytes"], int)


# ------------------------------------------------------------------ README and guide banner


def test_readme_status_and_prompts_are_current() -> None:
    readme = _flat(ROOT / "README.md")
    assert "Status: M5" not in readme and "Status: v0.2" in readme and "public" in readme
    # Removed when the repository went public (RELEASING.md item 5); release.yml refuses it.
    assert "prerelease-banner" not in readme
    assert "https://idss-mesa.github.io/rgis-mcp/" in readme
    for prompt in (
        "rgis_find_data_for_place",
        "rgis_sample_vector_data",
        "rgis_imagery_for_area",
        "rgis_cite_datasets",
    ):
        assert f"`{prompt}`" in readme, prompt
    assert "Prompts (four)" in readme


def test_agent_workflow_guide_banner_and_prompts() -> None:
    guide = _flat(ROOT / "src" / "rgis_mcp" / "resources_static" / "agent-workflow.md")
    assert "Early build" not in guide
    prompts_line = guide[guide.index("**Prompts.**") :]
    for prompt in (
        "rgis_find_data_for_place",
        "rgis_sample_vector_data",
        "rgis_imagery_for_area",
        "rgis_cite_datasets",
    ):
        assert prompt in prompts_line, prompt


# ------------------------------------------------------------------ docs (#6, #8-#13)


def test_nothing_is_still_planned_for_v02() -> None:
    """PLSS landed (BLM CadNSDI township snapshot, 2026-12-06): no page says "planned"."""
    offenders = []
    for page in sorted(DOCS.rglob("*.md")):
        rel = page.relative_to(DOCS).as_posix()
        if rel == "log.md":
            continue
        text = _text(page).lower()
        for marker in ("planned for v0.2", "coming with v0.2", "when the dockerfile lands"):
            if marker in text:
                offenders.append(f"{rel}: {marker}")
    assert not offenders, offenders
    roadmap = _text(DOCS / "tools" / "roadmap.md")
    plss_rows = [line for line in roadmap.splitlines() if "PLSS" in line and line.startswith("|")]
    assert plss_rows and all("planned" not in row.lower() for row in plss_rows)


def test_features_page_describes_the_built_behaviour() -> None:
    features = _flat(DOCS / "tools" / "features.md")
    assert "Only `BBOX`, `MAXFEATURES` and `PROPERTYNAME` are sent" not in features
    for term in (
        "`with_count`",
        "`cursor`",
        "`countStatus`",
        "`notRequested`",
        "`areaApplied` is **`false`**",
        "`nextCursor`",
        "`nextBoxes`",
        "`RESULTTYPE=hits`",
        "`STARTINDEX`",
    ):
        assert term in features, term
    datasets = _flat(DOCS / "tools" / "datasets.md")
    assert "with_count=true" in datasets and "planned" not in datasets.lower()


def test_quickstart_costs_include_count_and_fallback() -> None:
    quickstart = _text(DOCS / "getting-started" / "quickstart.md")
    (row,) = [
        line for line in quickstart.splitlines() if line.startswith("| `rgis_preview_features`")
    ]
    assert "1 to 4" in row and "with_count" in row and "dataset.geojson" in row


def test_install_page_clears_the_cache_before_uninstalling() -> None:
    install = _text(DOCS / "getting-started" / "install.md")
    block = install[install.index("## Upgrade and uninstall") :]
    assert block.index("rgis-mcp --clear-cache") < block.index("uv tool uninstall rgis-mcp")
    assert "keeps the local index copy" in block and "XDG_CACHE_HOME" in block
    assert "## Docker\n" in install and "## Install script\n" in install
    assert "docker compose up -d" in install and "scripts/install.sh --dry-run" in install


def test_prompts_page_documents_all_four_prompts() -> None:
    page = _text(DOCS / "tools" / "resources-and-prompts.md")
    hand_written = page[: page.index("<!-- BEGIN GENERATED")]
    for call in (
        "rgis_find_data_for_place(place, topic?)",
        "rgis_sample_vector_data(dataset, place?, fields?)",
        "rgis_imagery_for_area(place, year?, product?)",
        "rgis_cite_datasets(uuids, style?)",
    ):
        assert call in hand_written, call


def test_mesa_draft_registers_uvx_not_a_bare_command_after_uvx() -> None:
    draft = _text(ROOT / "featuring" / "mesa-docs" / "servers-rgis-mcp.md")
    assert "claude mcp add rgis -- uvx rgis-mcp" in draft
    lines = [line.strip() for line in draft.splitlines()]
    for i, line in enumerate(lines):
        if line == "claude mcp add rgis -- rgis-mcp":
            assert "uv tool install" in lines[i - 1], "a bare rgis-mcp needs uv tool install"
