"""``rgis-mcp`` command line.

Flags > environment (``RGIS_MCP_*``) > YAML (``--config``) > defaults.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rgis_mcp import __version__

if TYPE_CHECKING:
    from rgis_mcp.config import Config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rgis-mcp",
        description="MCP (2026-07-28) server for New Mexico RGIS (EDAC GSToRE v3). "
        "Bare `rgis-mcp` serves stdio.",
    )
    parser.add_argument("--config", type=Path, default=None, help="YAML config file.")
    parser.add_argument(
        "--transport", choices=("stdio", "http"), default=None, help="Transport (default stdio)."
    )
    parser.add_argument(
        "--bind-address", default=None, help="HTTP bind address (default 127.0.0.1)."
    )
    parser.add_argument(
        "--bind-port", type=int, default=None, help="HTTP bind port (default 8080)."
    )
    parser.add_argument(
        "--log-level", choices=("debug", "info", "warning", "error", "critical"), default=None
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print the effective config (secrets redacted) and exit.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Load config, call rgis_ping in-process (no network), print a JSON report, exit 0/1.",
    )
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help="Delete this server's disk-cache files (the D13 index copy is kept) and exit.",
    )
    parser.add_argument("--version", action="version", version=f"rgis-mcp {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from rgis_mcp.config import ConfigError, load_config, set_active_config
    from rgis_mcp.logging import setup_logging

    overrides = {
        "transport": args.transport,
        "bind_address": args.bind_address,
        "bind_port": args.bind_port,
        "log_level": args.log_level,
    }
    try:
        config = load_config(args.config, flag_overrides=overrides)
    except (ConfigError, OSError) as exc:
        print(f"rgis-mcp: {exc}", file=sys.stderr)
        return 2
    set_active_config(config)

    if args.print_config:
        import yaml

        yaml.safe_dump(config.model_dump_redacted(), sys.stdout, sort_keys=False)
        return 0

    if args.clear_cache:
        return _clear_cache(config)

    setup_logging(config.server.log_level, transport=config.server.transport)
    if args.check:
        import asyncio

        return asyncio.run(_check(config))

    from rgis_mcp.server import run

    run(config, transport=config.server.transport)
    return 0


def _clear_cache(config: Config) -> int:
    """Remove only the files this cache wrote (never the D13 index copy); no network."""
    import json

    from rgis_mcp.gstore.cache import KEEP_FAMILIES, DiskCache

    directory = config.effective_disk_cache(config.server.transport)
    if directory is None:
        print(json.dumps({"ok": True, "disk": False, "removed": 0}))
        return 0
    removed = DiskCache(directory).clear(keep=KEEP_FAMILIES)
    # Local CLI output only: the path is never part of any tool or resource result.
    print(json.dumps({"ok": True, "disk": True, "dir": str(directory), "removed": removed}))
    return 0


async def _check(config: Config) -> int:
    import json

    from rgis_mcp.server import create_server

    server = create_server(config, transport=config.server.transport)
    try:
        outcome = await server.call("rgis_ping", {})
    finally:
        await server.aclose()
    payload = outcome.payload
    report: dict[str, Any] = {
        "ok": not outcome.is_error,
        "version": __version__,
        "protocolVersion": payload.get("protocolVersion"),
        "transport": payload.get("transport"),
        "tools": payload.get("tools"),
        "gstore": (payload.get("endpoints") or {}).get("gstore"),
    }
    if outcome.is_error:
        report["problem"] = (payload.get("error") or {}).get("message")
    print(json.dumps(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
