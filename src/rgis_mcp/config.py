"""Configuration model and loader for rgis-mcp.

Precedence (highest wins): CLI flag > environment variable > YAML file > default.

Environment variables use the ``RGIS_MCP_`` prefix and ``__`` to descend into
nested sections: ``RGIS_MCP_UPSTREAM__REQUESTS_PER_SECOND`` sets
``config.upstream.requests_per_second``. List fields accept a comma-separated
string; an empty value counts as unset. ``.env`` is not auto-loaded.

RGIS (EDAC GSToRE v3) is keyless, so v0.1 has no secrets (DESIGN.md D1). The one
reserved secret, ``catalog.stac_token``, is for a future rgis-stac API (D14).

The loader validates shape only; it never contacts RGIS.
Adapted from ``idss-mesa/ameriflux-mcp`` ``config.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

import logging
import os
import types as _pytypes
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

logger = logging.getLogger(__name__)

Transport = Literal["stdio", "http"]
LogLevel = Literal["debug", "info", "warning", "error", "critical"]
CatalogBackendName = Literal["gstore", "stac"]

ENV_PREFIX = "RGIS_MCP_"
ENV_DELIM = "__"

#: Default GSToRE v3 base for the RGIS app: EDAC's new host since early December 2026,
#: with the same app and corpus as the old one (RESEARCH.md E29).
GSTORE_BASE_URL = "https://gstore.edacnm.org/apps/rgis/"
#: The new host through the RGIS site's reverse proxy (what EDAC's viewer uses since
#: 2026-12-03). Not a resilience fallback: it reaches the same backend as the new host.
RGIS_PROXY_BASE_URL = "https://rgis.unm.edu/gstoredev/"
#: The pre-move host and its proxy (RESEARCH.md E1, E2): 503 since 2026-12-04 (E28), kept
#: allow-listed so that one setting switches back should EDAC restore them.
LEGACY_GSTORE_BASE_URL = "https://gstore.unm.edu/apps/rgis/"
LEGACY_RGIS_PROXY_BASE_URL = "https://rgis.unm.edu/gstore/"


class ConfigError(ValueError):
    """Invalid configuration. The message names fields and rules, never the values given."""


class _Section(BaseModel):
    # Unknown keys are warned about by the loader, not rejected.
    model_config = ConfigDict(extra="ignore", validate_assignment=True)


class UpstreamConfig(_Section):
    """EDAC GSToRE v3 and politeness settings (DESIGN.md D1, D9)."""

    base_url: str = Field(
        GSTORE_BASE_URL,
        description="GSToRE v3 base URL for the RGIS app. One of https://gstore.edacnm.org/"
        "apps/rgis/ (default), https://rgis.unm.edu/gstoredev/ (its proxy, same backend), or "
        "the pre-move https://gstore.unm.edu/apps/rgis/ and https://rgis.unm.edu/gstore/ "
        "(503 since 2026-12-04; kept as fallbacks).",
    )
    user_agent_suffix: str | None = Field(
        None, description="Text appended to the User-Agent header."
    )
    connect_timeout_s: float = Field(10.0, gt=0, description="TCP/TLS connect timeout.")
    search_timeout_s: float = Field(
        30.0, gt=0, description="Read timeout for search (unfiltered searches take 12-19 s)."
    )
    gazetteer_timeout_s: float = Field(20.0, gt=0, description="Read timeout for gazetteers.")
    folders_timeout_s: float = Field(
        20.0, gt=0, description="Read timeout for folders.json and search/categories.json."
    )
    record_timeout_s: float = Field(
        45.0,
        gt=0,
        description="Read timeout for services.json/attributes (28.8 s in one probe run, E12).",
    )
    metadata_timeout_s: float = Field(
        45.0,
        gt=0,
        description="Read timeout for FGDC/ISO metadata XML (16.6 s in one probe run, E13).",
    )
    ogc_timeout_s: float = Field(25.0, gt=0, description="Read timeout for WMS/WFS/WCS.")
    head_timeout_s: float = Field(
        10.0, gt=0, description="Timeout for download-size HEADs (a timeout reports 'unknown')."
    )
    requests_per_second: float = Field(
        1.0,
        gt=0,
        le=5,
        description="Shared rate limit towards EDAC (one bucket shared by every GSToRE base).",
    )
    burst: int = Field(3, ge=1, le=10, description="Token-bucket burst.")
    max_concurrency: int = Field(2, ge=1, le=8, description="Simultaneous upstream requests.")
    max_requests_per_call: int = Field(
        8, ge=1, le=32, description="Most upstream requests one tool call may make."
    )
    max_response_bytes: int = Field(
        8 * 1024 * 1024, ge=1024, description="Largest upstream body read into memory."
    )
    max_attempts: int = Field(
        2,
        ge=1,
        le=4,
        description="Tries per metadata request (search, folders, gazetteer, records, metadata) "
        "for network errors, 429 and 502-504; maps, features and HEADs are tried once.",
    )
    backoff_base_s: float = Field(1.0, ge=0, le=30, description="First retry delay (doubles).")
    max_wait_s: float = Field(
        30.0,
        gt=0,
        le=300,
        description="Longest a call waits for the rate limiter before failing rate_limited.",
    )
    max_redirects: int = Field(
        2, ge=0, le=5, description="Redirect hops followed; each is allow-list checked."
    )
    breaker_failures: int = Field(
        3, ge=1, le=20, description="Consecutive failures that open a family's circuit breaker."
    )
    breaker_cooldown_s: float = Field(
        120.0, gt=0, le=3600, description="How long an open breaker refuses requests."
    )
    wfs_propertyname: bool = Field(
        False,
        description="Send WFS PROPERTYNAME (field selection) upstream. Off by default: the "
        "relocated host gstore.edacnm.org answers every GetFeature carrying PROPERTYNAME with "
        "HTTP 520 (a UTF-8 decode error, RESEARCH.md E30), so full features are fetched and "
        "the fields picked locally. Turn it back on when EDAC fixes the bug.",
    )

    @field_validator("base_url", mode="after")
    @classmethod
    def _https_trailing_slash(cls, value: str) -> str:
        from urllib.parse import urlsplit

        from rgis_mcp.gstore.endpoints import EndpointRefused, check_url, split_base

        if not value.startswith("https://"):
            raise ValueError("base_url must use https")
        value = value if value.endswith("/") else value + "/"
        parts = urlsplit(value)
        if parts.query or parts.fragment:
            raise ValueError("base_url must not contain a query or fragment")
        try:
            check_url("GET", value)
        except EndpointRefused as exc:
            raise ValueError(f"base_url is outside the GSToRE allow-list ({exc})") from None
        split = split_base(value)
        if split is None or split[1]:
            raise ValueError("base_url must be one of the allow-listed GSToRE bases")
        # The canonical spelling (lower-case host, no default port).
        return split[0]


class CacheTTLs(_Section):
    """Time-to-live, in seconds, per cache family (DESIGN.md section 5)."""

    folders: int = Field(86400, ge=0, description="Theme folder tree and categories (24 h).")
    gazetteer: int = Field(604800, ge=0, description="County/quad/GNIS lookups (7 d).")
    search: int = Field(600, ge=0, description="Search result pages (10 min).")
    records: int = Field(21600, ge=0, description="services.json and attributes (6 h).")
    metadata: int = Field(86400, ge=0, description="Metadata summaries, capabilities (24 h).")
    features: int = Field(900, ge=0, description="WFS feature pages (15 min).")
    maps: int = Field(600, ge=0, description="Rendered PNGs (10 min, memory LRU).")
    downloads_head: int = Field(21600, ge=0, description="Download-size HEAD results (6 h).")
    index: int = Field(86400, ge=0, description="Local non-imagery index refresh (24 h, D13).")


class CacheConfig(_Section):
    """Response cache: in memory, plus a disk layer (stdio by default; http when disk_dir is set)."""

    enabled: bool = Field(
        True,
        description="Cache GSToRE responses. Off: no response is cached, but the D13 index "
        "copy still lives in the disk directory (so a restart does not re-crawl).",
    )
    max_entries: int = Field(1024, ge=1, description="Overall in-memory entry cap.")
    stale_if_error_s: int = Field(
        604800, ge=0, description="How long an expired entry may be served when a refresh fails."
    )
    disk_dir: Path | None = Field(
        None,
        description="On-disk cache. Unset: ~/.cache/rgis-mcp on stdio ($XDG_CACHE_HOME/rgis-mcp "
        "when that is set and ~/.cache/rgis-mcp does not exist yet), none over http. Set it to "
        "enable the disk cache over http.",
    )
    disk_max_mb: int = Field(
        256,
        ge=8,
        le=102_400,
        description="Soft cap on the disk cache size in MB; a sweep evicts the least recently "
        "used entries down to 90% of it (the D13 index copy is kept).",
    )
    disk_max_entry_kb: int = Field(
        4096,
        ge=64,
        le=65_536,
        description="Values larger than this (KB) stay in memory only (the D13 index is exempt).",
    )
    disk_prune_interval_s: int = Field(
        21_600,
        ge=0,
        description="Disk sweep interval in seconds (default 6 h; the first sweep runs shortly "
        "after start). 0 sweeps once, at start.",
    )
    ttl_s: CacheTTLs = Field(default_factory=CacheTTLs)

    @field_validator("disk_dir", mode="after")
    @classmethod
    def _expand(cls, value: Path | None) -> Path | None:
        return value.expanduser().resolve() if value is not None else None


def default_disk_cache() -> Path:
    """The stdio disk-cache directory when ``cache.disk_dir`` is unset.

    ``~/.cache/rgis-mcp`` when it exists (so an existing cache, and its D13 index copy,
    is not abandoned); else ``$XDG_CACHE_HOME/rgis-mcp`` when that variable is set to an
    absolute path; else ``~/.cache/rgis-mcp``.
    """
    legacy = Path("~/.cache/rgis-mcp").expanduser()
    if not legacy.exists():
        xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
        if xdg and Path(xdg).is_absolute():
            return (Path(xdg) / "rgis-mcp").resolve()
    return legacy.resolve()


class LimitsConfig(_Section):
    """Result-size and request-shape limits."""

    default_limit: int = Field(10, ge=1, description="Default search page size.")
    max_limit: int = Field(50, ge=1, description="Largest page size any tool accepts.")
    max_result_bytes: int = Field(
        50_000,
        ge=1000,
        description="Tool results are trimmed (with page.truncated) to fit this many bytes.",
    )
    hard_max_result_bytes: int = Field(
        200_000,
        ge=1000,
        description="A result still larger than this after trimming fails with result_too_large.",
    )
    max_features: int = Field(50, ge=1, le=500, description="Most WFS features one call returns.")
    max_feature_bytes: int = Field(64 * 1024, ge=1024, description="Byte cap on a GeoJSON preview.")
    max_map_pixels: int = Field(1024, ge=64, le=2048, description="Largest map width/height.")
    max_image_bytes: int = Field(
        3_000_000,
        ge=10_000,
        le=3_750_000,
        description="Largest map PNG a result carries, in raw bytes. Images are sent as "
        "base64 (a third larger) beside the JSON, which max_result_bytes and "
        "hard_max_result_bytes govern; the default keeps one image under the ~5 MB a "
        "common host accepts. A larger map fails with result_too_large (use a smaller width).",
    )
    max_bbox_degrees: float = Field(
        1.0, gt=0, description="Largest bbox span (degrees) for feature previews."
    )
    features_stream_fallback: bool = Field(
        True,
        description="When a vector dataset's WFS fails (5xx, 520 or an OGC exception), "
        "rgis_preview_features reads the first features of its dataset.geojson stream "
        "instead (one more request, never filtered to the area). Known vector datasets only.",
    )
    features_stream_max_bytes: int = Field(
        4_000_000,
        ge=65_536,
        le=8 * 1024 * 1024,
        description="Largest dataset.geojson page read for that fallback (at most 51 features).",
    )
    max_head_requests: int = Field(4, ge=0, description="Download-size HEADs per call.")
    tools_list_max_bytes: int = Field(
        60_000, ge=1000, description="Conformance bound on the serialized tools/list result."
    )


class RasterConfig(_Section):
    """WCS raster subsetting (v0.3; stdio only, off by default, DESIGN.md D12)."""

    enabled: bool = Field(False, description="Offer rgis_get_raster_subset (stdio only).")
    directory: Path = Field(
        Path("~/rgis-downloads"),
        validate_default=True,
        description="Directory raster subsets are written to.",
    )
    max_pixels: int = Field(1024, ge=64, le=4096, description="Largest subset width/height.")

    @field_validator("directory", mode="after")
    @classmethod
    def _expand(cls, value: Path) -> Path:
        return value.expanduser().resolve()


class CatalogConfig(_Section):
    """Which discovery backend answers search/get (DESIGN.md D14)."""

    backend: CatalogBackendName = Field(
        "gstore", description="gstore (EDAC GSToRE v3, default) or stac (a future rgis-stac API)."
    )
    stac_url: str | None = Field(None, description="rgis-stac STAC API root (backend=stac).")
    stac_token: SecretStr | None = Field(
        None, description="Optional bearer token for stac_url (env only; never logged)."
    )
    index_refresh: bool = Field(
        True,
        description="Refresh the local index of vector and file records in the background "
        "(about 20 requests every cache.ttl_s.index seconds, DESIGN.md D13). Off: the bundled "
        "snapshot or the disk copy is used as is.",
    )
    index_page_size: int = Field(
        100, ge=50, le=100, description="Records per request when refreshing the local index."
    )


class ServerConfig(_Section):
    """Transport and HTTP binding."""

    transport: Transport = Field(
        "stdio", description="stdio (local clients) or http (stateless Streamable HTTP at /mcp)."
    )
    bind_address: str = Field("127.0.0.1", description="HTTP bind address.")
    bind_port: int = Field(8080, ge=1, le=65535, description="HTTP bind port.")
    public_base_url: str | None = Field(
        None,
        description="Public URL of a hosted deployment; its host/origin join the allow-lists.",
    )
    allowed_hosts: list[str] = Field(
        default_factory=list, description="Host header allow-list (DNS-rebinding protection)."
    )
    allowed_origins: list[str] = Field(
        default_factory=list, description="Origin header allow-list (DNS-rebinding protection)."
    )
    dns_rebinding_protection: bool | None = Field(
        None,
        description="Force DNS-rebinding protection on/off. Unset: on for loopback binds "
        "or when allow-lists are set; a non-loopback bind with no allowed_hosts, "
        "allowed_origins or public_base_url fails closed (every Host gets 421). "
        "false turns it off.",
    )
    json_response: bool = Field(
        False, description="Answer POST /mcp with application/json instead of a single SSE frame."
    )
    max_request_body_size: int = Field(
        1024 * 1024, ge=1024, description="Largest accepted request body in bytes."
    )
    tools_list_ttl_ms: int = Field(300_000, ge=0, description="ttlMs advertised on tools/list.")
    log_level: LogLevel = Field("info", description="Log verbosity.")
    instructions_extra: str | None = Field(
        None, description="Text appended to the server instructions."
    )


class Config(BaseModel):
    """Root configuration object."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    upstream: UpstreamConfig = Field(default_factory=UpstreamConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    raster: RasterConfig = Field(default_factory=RasterConfig)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)

    def model_dump_redacted(self) -> dict[str, Any]:
        """JSON-safe dump with secrets replaced by ``***`` (for --print-config)."""
        data = self.model_dump(mode="json")
        data["catalog"]["stac_token"] = "***" if self.catalog.stac_token is not None else None
        return data

    def effective_raster_enabled(self, transport: str) -> bool:
        """Raster subsetting exists only on stdio, and only when enabled (DESIGN.md D12)."""
        return transport == "stdio" and self.raster.enabled

    def effective_disk_cache(self, transport: str) -> Path | None:
        """The disk cache directory: configured, else the default on stdio, else none.

        Kept when ``cache.enabled`` is false: the D13 index copy still uses it (responses
        are not cached), so a restart does not cost a ~21-request re-crawl.
        """
        if self.cache.disk_dir is not None:
            return self.cache.disk_dir
        if transport == "stdio":
            return default_disk_cache()
        return None


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def _coerce_env_value(raw: str) -> Any:
    """Env values stay strings (pydantic coerces them); ``null`` / ``none`` become ``None``."""
    if raw.strip().lower() in {"null", "none"}:
        return None
    return raw


def _deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, value in overlay.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fp:
        try:
            data = yaml.safe_load(fp) or {}
        except UnicodeDecodeError as exc:
            raise ConfigError(
                f"Config file {path} is not valid UTF-8 ({exc.reason} at byte {exc.start})."
            ) from None
        except yaml.YAMLError as exc:
            raise ConfigError(f"Config file {path} is not valid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path} must contain a YAML mapping at the top level.")
    return data


def _load_env(env: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, raw in env.items():
        if not key.startswith(ENV_PREFIX):
            continue
        if not raw.strip():
            continue  # VAR= (as docker compose passes an unset ${VAR:-}) means "not set"
        parts = [p.lower() for p in key[len(ENV_PREFIX) :].split(ENV_DELIM) if p]
        if not parts:
            continue
        cursor: dict[str, Any] = out
        conflict = False
        for part in parts[:-1]:
            nxt = cursor.setdefault(part, {})
            if not isinstance(nxt, dict):
                conflict = True
                break
            cursor = nxt
        if not conflict:
            cursor[parts[-1]] = _coerce_env_value(raw)
    return out


def _unwrap_optional(annotation: Any) -> list[Any]:
    origin = get_origin(annotation)
    if origin in (Union, _pytypes.UnionType):
        return [a for a in get_args(annotation) if a is not type(None)]
    return [annotation]


def _is_list(annotation: Any) -> bool:
    return any(get_origin(a) is list for a in _unwrap_optional(annotation))


def _submodel(annotation: Any) -> type[BaseModel] | None:
    for a in _unwrap_optional(annotation):
        if isinstance(a, type) and issubclass(a, BaseModel):
            return a
    return None


def _dict_values_model(annotation: Any) -> type[BaseModel] | None:
    """The value model of a ``dict[str, Model]`` field."""
    for a in _unwrap_optional(annotation):
        if get_origin(a) is dict:
            args = get_args(a)
            if len(args) == 2 and isinstance(args[1], type) and issubclass(args[1], BaseModel):
                return args[1]
    return None


def _drop_empty_sections(data: dict[str, Any], model: type[BaseModel]) -> None:
    """A YAML section left with only comments (``cache:``) loads as null: treat it as absent."""
    for name, field in model.model_fields.items():
        if name not in data:
            continue
        sub = _submodel(field.annotation)
        if sub is None:
            continue
        if data[name] is None:
            del data[name]
        elif isinstance(data[name], dict):
            _drop_empty_sections(data[name], sub)


def _normalize_lists(data: dict[str, Any], model: type[BaseModel]) -> None:
    """Split comma-separated strings destined for list fields (env convenience)."""
    for name, field in model.model_fields.items():
        if name not in data:
            continue
        value = data[name]
        if isinstance(value, str) and _is_list(field.annotation):
            data[name] = [p.strip() for p in value.split(",") if p.strip()]
        elif isinstance(value, dict):
            sub = _submodel(field.annotation)
            if sub is not None:
                _normalize_lists(value, sub)


def _warn_unknown_keys(
    layer: Mapping[str, Any], model: type[BaseModel] = Config, *, source: str, prefix: str = ""
) -> list[str]:
    """Log (and return) dotted keys no model field consumes."""
    unknown: list[str] = []
    for key, value in layer.items():
        dotted = f"{prefix}{key}"
        field = model.model_fields.get(key)
        if field is None:
            unknown.append(dotted)
            logger.warning(
                "config: unknown key %r from %s ignored (check spelling)", dotted, source
            )
            continue
        sub = _submodel(field.annotation)
        if sub is not None and isinstance(value, dict):
            unknown.extend(_warn_unknown_keys(value, sub, source=source, prefix=f"{dotted}."))
            continue
        values_model = _dict_values_model(field.annotation)
        if values_model is not None and isinstance(value, dict):
            for entry, sub_value in value.items():
                if isinstance(sub_value, dict):
                    unknown.extend(
                        _warn_unknown_keys(
                            sub_value, values_model, source=source, prefix=f"{dotted}.{entry}."
                        )
                    )
    return unknown


_FLAG_PATHS: dict[str, tuple[str, str]] = {
    "transport": ("server", "transport"),
    "bind_address": ("server", "bind_address"),
    "bind_port": ("server", "bind_port"),
    "log_level": ("server", "log_level"),
    "raster_enabled": ("raster", "enabled"),
}


def _flags_to_layer(flag_overrides: Mapping[str, Any] | None) -> dict[str, Any]:
    layer: dict[str, Any] = {}
    for key, value in (flag_overrides or {}).items():
        if value is None:
            continue
        if key not in _FLAG_PATHS:
            raise KeyError(f"unknown flag override {key!r}")
        section, field = _FLAG_PATHS[key]
        layer.setdefault(section, {})[field] = value
    return layer


def load_config(
    path: Path | None = None,
    *,
    flag_overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Load configuration with precedence flag > env > YAML > defaults."""
    source_env = os.environ if env is None else env
    yaml_layer = _load_yaml(path) if path is not None else {}
    env_layer = _load_env(source_env)
    flag_layer = _flags_to_layer(flag_overrides)

    _warn_unknown_keys(yaml_layer, source="config file")
    _warn_unknown_keys(env_layer, source="environment")
    # RGIS_MCP_SERVER=none names a section, not a setting: never let it wipe a lower layer.
    for name, field in Config.model_fields.items():
        if (
            _submodel(field.annotation) is not None
            and name in env_layer
            and not isinstance(env_layer[name], dict)
        ):
            logger.warning(
                "config: %s%s names a section, not a setting; ignored", ENV_PREFIX, name.upper()
            )
            del env_layer[name]

    merged = _deep_merge(_deep_merge(yaml_layer, env_layer), flag_layer)
    _drop_empty_sections(merged, Config)
    _normalize_lists(merged, Config)
    try:
        return Config.model_validate(merged)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(p) for p in err.get('loc', ())) or 'config'}: {err.get('msg')}"
            for err in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        raise ConfigError("invalid configuration:\n  " + "\n  ".join(problems)) from None


# ---------------------------------------------------------------------------
# Process-wide active config
# ---------------------------------------------------------------------------

_active_config: Config | None = None


def set_active_config(config: Config | None) -> None:
    """Record (or clear) the resolved config; called by the CLI entry point."""
    global _active_config
    _active_config = config


def get_active_config() -> Config:
    """The config set by the entry point, or env + defaults when none was set."""
    return _active_config if _active_config is not None else load_config()
