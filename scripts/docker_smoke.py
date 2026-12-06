#!/usr/bin/env python3
"""Smoke-test a running rgis-mcp HTTP server; made to run inside the container.

    docker exec -i rgis python - --expect-version 0.2.0 [--expect-host-guard] \\
        < scripts/docker_smoke.py

Stdlib only (``mcp.types`` is used for the protocol version when importable). It talks to
``--base-url`` (default ``http://127.0.0.1:8080``) and never to GSToRE: run the container
with ``--network none`` and ``RGIS_MCP_CATALOG__INDEX_REFRESH=false``. Prints a JSON
report; exit 0 when every check passes, else 1.

Checks: ``/healthz`` (status, version, transport, protocol), ``/readyz``, ``GET /mcp`` is
405, ``tools/list`` (the seven v0.1 tools, outputSchema, descriptions <= 600 characters
with "Next:", ``x-request-id``), ``tools/call rgis_ping``, two bundled resources, and with
``--expect-host-guard`` that a foreign ``Host`` is refused (403 or 421).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any


def _protocol_version() -> str:
    try:  # inside the image the server's venv is on PATH
        from mcp.types import LATEST_PROTOCOL_VERSION
    except ImportError:  # pragma: no cover - plain interpreter
        return "2026-07-28"
    return str(LATEST_PROTOCOL_VERSION)


PROTOCOL_VERSION = _protocol_version()

DEFAULT_BASE_URL = "http://127.0.0.1:8080"
V01_TOOLS = frozenset(
    {
        "rgis_ping",
        "rgis_resolve_place",
        "rgis_browse_themes",
        "rgis_search_datasets",
        "rgis_get_dataset",
        "rgis_render_map",
        "rgis_preview_features",
    }
)
RESOURCES = ("rgis://reference/counties", "rgis://guide/agent-workflow")
MAX_DESCRIPTION = 600

Fetch = Callable[[str, str, bytes | None, Mapping[str, str]], tuple[int, Mapping[str, str], bytes]]


def urllib_fetch(base_url: str, timeout: float = 10.0) -> Fetch:
    """A ``fetch`` over urllib; HTTP errors come back as (status, headers, body)."""

    def fetch(
        method: str, path: str, body: bytes | None, headers: Mapping[str, str]
    ) -> tuple[int, Mapping[str, str], bytes]:
        request = urllib.request.Request(
            base_url.rstrip("/") + path, data=body, method=method, headers=dict(headers)
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, _lower(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, _lower(exc.headers.items()), exc.read()

    return fetch


def _lower(items: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in items}


def _json(body: bytes) -> Any:
    """A JSON body, or the first SSE ``data:`` frame."""
    text = body.decode("utf-8", "replace")
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(text)


def _rpc(
    fetch: Fetch,
    method: str,
    params: dict[str, Any],
    *,
    name: str | None = None,
    host: str | None = None,
) -> tuple[int, Mapping[str, str], Any]:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {
            **params,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = name
    if host is not None:
        headers["Host"] = host
    status, response_headers, raw = fetch("POST", "/mcp", json.dumps(body).encode(), headers)
    try:
        parsed = _json(raw)
    except ValueError:
        parsed = None
    return status, response_headers, parsed


def run_checks(
    fetch: Fetch, expected_version: str, *, expect_host_guard: bool = False
) -> list[str]:
    """Run every check; returns the failures (empty when all pass)."""
    failures: list[str] = []

    def check(condition: bool, message: str) -> bool:
        if not condition:
            failures.append(message)
        return condition

    # 1. liveness
    status, _, raw = fetch("GET", "/healthz", None, {})
    if check(status == 200, f"/healthz status {status}"):
        health = json.loads(raw)
        check(health.get("status") == "ok", f"/healthz status field {health.get('status')!r}")
        check(
            health.get("version") == expected_version,
            f"/healthz version {health.get('version')!r} != {expected_version!r}",
        )
        check(health.get("transport") == "http", f"/healthz transport {health.get('transport')!r}")
        check(
            health.get("protocolVersion") == PROTOCOL_VERSION,
            f"/healthz protocolVersion {health.get('protocolVersion')!r} != {PROTOCOL_VERSION}",
        )

    # 2. readiness
    status, _, raw = fetch("GET", "/readyz", None, {})
    if check(status == 200, f"/readyz status {status}"):
        ready = json.loads(raw)
        check(
            ready == {"status": "ready", "degraded": False},
            f"/readyz body {ready!r}",
        )

    # 3. no standalone GET stream
    status, headers, _ = fetch("GET", "/mcp", None, {"Accept": "text/event-stream"})
    check(status == 405, f"GET /mcp status {status}, want 405")
    check(headers.get("allow") == "POST", f"GET /mcp Allow {headers.get('allow')!r}")

    # 4. tools/list
    status, headers, message = _rpc(fetch, "tools/list", {})
    tools: list[dict[str, Any]] = []
    if check(status == 200 and isinstance(message, dict), f"tools/list status {status}"):
        tools = (message.get("result") or {}).get("tools") or []
        check(bool(headers.get("x-request-id")), "tools/list response has no x-request-id")
    names = {tool.get("name") for tool in tools}
    missing = sorted(V01_TOOLS - names)
    check(not missing, f"tools/list lacks {missing}")
    for tool in tools:
        name = tool.get("name")
        description = tool.get("description") or ""
        check("outputSchema" in tool, f"{name}: no outputSchema")
        check(len(description) <= MAX_DESCRIPTION, f"{name}: description over 600 chars")
        check("Next:" in description, f"{name}: description lacks 'Next:'")

    # 5. tools/call rgis_ping (in-process; no upstream request)
    status, _, message = _rpc(
        fetch, "tools/call", {"name": "rgis_ping", "arguments": {}}, name="rgis_ping"
    )
    result = (message.get("result") or {}) if isinstance(message, dict) else {}
    if check(status == 200 and bool(result), f"rgis_ping status {status}"):
        check(result.get("isError") is False, "rgis_ping isError is not false")
        structured = result.get("structuredContent") or {}
        check(
            structured.get("version") == expected_version,
            f"rgis_ping version {structured.get('version')!r} != {expected_version!r}",
        )

    # 6. bundled resources are in the image
    for uri in RESOURCES:
        status, _, message = _rpc(fetch, "resources/read", {"uri": uri}, name=uri)
        contents = (
            ((message or {}).get("result") or {}).get("contents")
            if isinstance(message, dict)
            else None
        )
        ok = (
            status == 200
            and bool(contents)
            and bool((contents[0].get("text") or contents[0].get("blob")) if contents else None)
        )
        check(ok, f"resources/read {uri}: status {status}, empty or missing contents")

    # 7. DNS-rebinding guard
    if expect_host_guard:
        status, _, _ = _rpc(fetch, "tools/list", {}, host="evil.example")
        check(status in (403, 421), f"Host evil.example got {status}, want 403 or 421")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a running rgis-mcp HTTP server.")
    parser.add_argument("--expect-version", required=True)
    parser.add_argument("--expect-host-guard", action="store_true")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    args = parser.parse_args(argv)
    try:
        failures = run_checks(
            urllib_fetch(args.base_url),
            args.expect_version,
            expect_host_guard=args.expect_host_guard,
        )
    except (OSError, ValueError) as exc:
        failures = [f"could not reach {args.base_url}: {type(exc).__name__}: {exc}"]
    print(json.dumps({"ok": not failures, "failures": failures}, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
