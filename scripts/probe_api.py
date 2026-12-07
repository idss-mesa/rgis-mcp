"""Probe the public EDAC GSToRE v3 routes rgis-mcp depends on (read-only, small).

Records status, content type, latency and a few shape facts for each route in
RESEARCH.md section 2, so drift is visible before client code depends on it. The
default run makes at most 12 requests, each with tiny limits (limit=1,
MAXFEATURES=1, 64 px maps); EDAC's server is shared university infrastructure.

Read-only by construction: ``http()`` sends GET and HEAD only, to an allow-list of
hosts and path prefixes, never with a request body, and refuses everything else
before any socket is opened. It never fetches download bodies (HEAD only).
Response text is passed through ``scrub()``, which removes internal hosts, server
paths and exception names that GSToRE error pages leak (RESEARCH.md E20).

Usage:
    python3 scripts/probe_api.py [--json probe.json] [--base URL]
    python3 scripts/probe_api.py --selftest   # offline checks of the guards

Stdlib only, so it runs before ``uv sync``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

UA = "rgis-mcp-probe/0.0 (+https://github.com/idss-mesa/rgis-mcp)"
TIMEOUT = 40
#: Default base: GSToRE's host since early December 2026 (RESEARCH.md E29).
BASE = "https://gstore.edacnm.org/apps/rgis/"
#: Every allow-listed base -> the other base of the same backend (probed once as "proxy").
#: The pre-move pair answers 503 since 2026-12-04; ``--base`` still accepts it.
PAIRED_BASES: dict[str, str] = {
    BASE: "https://rgis.unm.edu/gstoredev/",
    "https://rgis.unm.edu/gstoredev/": BASE,
    "https://gstore.unm.edu/apps/rgis/": "https://rgis.unm.edu/gstore/",
    "https://rgis.unm.edu/gstore/": "https://gstore.unm.edu/apps/rgis/",
}
#: Stable sample datasets (RESEARCH.md E4): NM911 address points (vector) and a 2024 NAIP tile.
VECTOR_UUID = "500d30ed-17c4-4350-aedb-0228f48a9f0d"
VECTOR_TYPENAME = "NM911_Address_202611"
IMAGE_UUID = "1019ba94-2978-4978-b584-668cde3f5f0d"
IMAGE_LAYER = "ortho_1-1_hm_s_nm003_2024_1"
MAX_REQUESTS = 12

ALLOWED_METHODS = frozenset({"GET", "HEAD"})
# host -> allowed path prefixes
ALLOWED_PATHS: dict[str, tuple[str, ...]] = {
    "gstore.edacnm.org": ("/apps/rgis/",),
    "gstore.unm.edu": ("/apps/rgis/",),
    "rgis.unm.edu": ("/gstore/", "/gstoredev/"),
}
_SCRUB = (
    (re.compile(r"<[^>]{1,200}>"), " "),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b"), "<host>"),
    (re.compile(r"(?<![\w:.])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])"), "<host>"),
    (
        re.compile(
            r"\b(?:localhost|(?:[A-Za-z0-9-]{1,63}\.){1,8}"
            r"(?:localdomain|local|lan|internal|intranet|corp|home\.arpa))\b(?::\d{2,5})?",
            re.I,
        ),
        "<host>",
    ),
    (re.compile(r"(?:/geodata|/var/www|/opt|/srv|/home|/usr/local)/[^\s\"'<>)]*"), "<path>"),
    (re.compile(r"\b[A-Za-z0-9_.]*(?:Exception|Error)(?:\[[^\]]*\])?"), "<upstream-exception>"),
)

_count = 0


class ProbeRefused(Exception):
    """A request the probe will not send."""


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """Every redirect hop is re-checked against the allow-list and counted in the budget."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        global _count
        check_request(req.get_method(), newurl)
        if _count >= MAX_REQUESTS:
            raise ProbeRefused(f"request budget of {MAX_REQUESTS} exhausted")
        _count += 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_GuardedRedirect())


def scrub(text: str) -> str:
    for pattern, repl in _SCRUB:
        text = pattern.sub(repl, text)
    return re.sub(r"\s+", " ", text).strip()


def check_request(method: str, url: str) -> None:
    """Refuse anything but GET/HEAD over https to an allow-listed host and path prefix."""
    if method.upper() not in ALLOWED_METHODS:
        raise ProbeRefused(f"method {method!r} is not allowed")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise ProbeRefused("https only")
    if parts.username is not None or parts.port not in (None, 443):
        raise ProbeRefused("credentials and non-default ports are not allowed")
    host = (parts.hostname or "").lower()
    if host not in ALLOWED_PATHS:
        raise ProbeRefused(f"host {host!r} is not allow-listed")
    path = urllib.parse.unquote(parts.path)
    if "\\" in path or "%" in path or ".." in path.split("/"):
        raise ProbeRefused("path traversal")
    if not any(path.startswith(prefix) for prefix in ALLOWED_PATHS[host]):
        raise ProbeRefused(f"path {parts.path!r} is outside the allow-list")


def http(method: str, url: str) -> dict[str, Any]:
    """One guarded request; returns status, type, bytes, ms and a scrubbed snippet."""
    global _count
    check_request(method, url)
    if _count >= MAX_REQUESTS:
        raise ProbeRefused(f"request budget of {MAX_REQUESTS} exhausted")
    _count += 1
    request = urllib.request.Request(url, method=method.upper(), headers={"User-Agent": UA})
    started = time.monotonic()
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as resp:
            body = resp.read(256 * 1024) if method.upper() == "GET" else b""
            status, ctype = resp.status, resp.headers.get("content-type", "")
            length = resp.headers.get("content-length")
    except urllib.error.HTTPError as exc:
        body = exc.read(4096)
        status, ctype, length = exc.code, exc.headers.get("content-type", ""), None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"url": url, "status": None, "error": scrub(str(exc))}
    return {
        "url": url,
        "status": status,
        "contentType": ctype,
        "contentLength": length,
        "bytes": len(body),
        "ms": round((time.monotonic() - started) * 1000),
        "body": body,
    }


def _json(result: dict[str, Any]) -> Any:
    try:
        return json.loads(result.get("body") or b"null")
    except ValueError:
        return None


def _count_nodes(node: Any) -> int:
    """Nodes in the jsTree folder tree (a root object with nested ``children``)."""
    if isinstance(node, list):
        return sum(_count_nodes(n) for n in node)
    if isinstance(node, dict):
        return int("id" in node) + _count_nodes(node.get("children") or [])
    return 0


def _summary(name: str, result: dict[str, Any], **facts: Any) -> dict[str, Any]:
    out = {k: v for k, v in result.items() if k != "body"}
    if result.get("status") not in (200, None):
        out["snippet"] = scrub((result.get("body") or b"").decode("utf-8", "replace"))[:160]
    out.update(name=name, **facts)
    return out


def run_probe(base: str = BASE) -> list[dict[str, Any]]:
    """The probe against ``base`` (any allow-listed GSToRE base), plus its paired proxy."""
    check_request("GET", base)
    q = urllib.parse.urlencode
    rows: list[dict[str, Any]] = []

    r = http(
        "GET", base + "search/datasets.json?" + q({"version": 3, "taxonomy": "vector", "limit": 1})
    )
    body = _json(r) or {}
    hit = (body.get("results") or [{}])[0] if isinstance(body, dict) else {}
    rows.append(_summary("search.vector", r, total=body.get("total"), keys=sorted(hit)[:20]))

    r = http(
        "GET",
        base
        + "search/datasets.json?"
        + q(
            {"version": 3, "taxonomy": "geoimage", "limit": 1, "sort": "lastupdate", "dir": "desc"}
        ),
    )
    body = _json(r) or {}
    hit = (body.get("results") or [{}])[0] if isinstance(body, dict) else {}
    rows.append(
        _summary("search.imagery.newest", r, total=body.get("total"), newest=hit.get("lastupdate"))
    )

    r = http("GET", base + "folders.json")
    rows.append(_summary("folders", r, nodes=_count_nodes(_json(r))))

    r = http("GET", base + "search/nm_counties.json?" + q({"query": "bernalillo", "limit": 1}))
    rows.append(_summary("gazetteer.counties", r, ok=_json(r) is not None))

    r = http("GET", base + f"datasets/{VECTOR_UUID}/services.json")
    rec = _json(r) or {}
    rows.append(
        _summary("record.services", r, keys=sorted(rec)[:20] if isinstance(rec, dict) else None)
    )

    r = http("GET", base + f"datasets/{VECTOR_UUID}/attributes.json")
    rows.append(_summary("record.attributes", r))

    r = http("GET", base + f"datasets/{VECTOR_UUID}/metadata/ISO-19115:2003.xml")
    rows.append(_summary("metadata.iso", r))

    r = http(
        "GET",
        base
        + f"datasets/{VECTOR_UUID}/services/ogc/wfs?"
        + q(
            {
                "SERVICE": "WFS",
                "VERSION": "1.0.0",
                "REQUEST": "GetFeature",
                "TYPENAME": VECTOR_TYPENAME,
                "MAXFEATURES": 1,
            }
        ),
    )
    rows.append(_summary("wfs.getfeature", r, gml=b"featureMember" in (r.get("body") or b"")))

    r = http(
        "GET",
        base
        + f"datasets/{IMAGE_UUID}/services/ogc/wms?"
        + q(
            {
                "SERVICE": "WMS",
                "VERSION": "1.1.1",
                "REQUEST": "GetMap",
                "LAYERS": IMAGE_LAYER,
                "STYLES": "",
                "SRS": "EPSG:4326",
                "BBOX": "-108.5,33.9,-108.4,34.0",
                "WIDTH": 64,
                "HEIGHT": 64,
                "FORMAT": "image/png",
            }
        ),
    )
    rows.append(_summary("wms.getmap", r, png=(r.get("body") or b"")[:4] == b"\x89PNG"))

    r = http(
        "GET",
        PAIRED_BASES[base]
        + "search/datasets.json?"
        + q({"version": 3, "taxonomy": "vector", "limit": 1}),
    )
    rows.append(_summary("proxy.search", r, total=(_json(r) or {}).get("total")))
    return rows


def selftest() -> int:
    """Offline checks of the guards; no socket is opened."""
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
        try:
            check_request(method, BASE + "folders.json")
        except ProbeRefused:
            continue
        raise SystemExit(f"selftest: {method} was not refused")
    for url in (
        "http://gstore.unm.edu/apps/rgis/folders.json",
        "http://gstore.edacnm.org/apps/rgis/folders.json",
        "https://example.org/apps/rgis/folders.json",
        "https://gstore.unm.edu/apps/epscor/search/datasets.json",
        "https://gstore.edacnm.org/apps/epscor/search/datasets.json",
        "https://gstore.unm.edu/apps/rgis/../epscor/x",
        "https://gstore.edacnm.org/apps/rgis/../epscor/x",
        "https://rgis.unm.edu/wp-json/",
        "https://rgis.unm.edu/gstoredevx/folders.json",
        "https://gstore.unm.edu/apps/rgis/%2e%2e/epscor/x",
        "https://u:p@gstore.unm.edu/apps/rgis/folders.json",
        "https://gstore.unm.edu:8443/apps/rgis/folders.json",
        "https://gstore.edacnm.org:8443/apps/rgis/folders.json",
        "https://edacnm.org/apps/rgis/folders.json",
    ):
        try:
            check_request("GET", url)
        except ProbeRefused:
            continue
        raise SystemExit(f"selftest: {url} was not refused")
    try:
        _GuardedRedirect().redirect_request(
            urllib.request.Request(BASE + "folders.json"),
            None,
            302,
            "Found",
            {},
            "https://example.org/elsewhere",
        )
    except ProbeRefused:
        pass
    else:
        raise SystemExit("selftest: an off-list redirect was not refused")
    for base in PAIRED_BASES:  # every allow-listed base and its pair
        check_request("GET", base + "search/datasets.json?version=3")
        check_request("HEAD", PAIRED_BASES[base] + "folders.json")
    if set(PAIRED_BASES) != {f"https://{h}{p}" for h, ps in ALLOWED_PATHS.items() for p in ps}:
        raise SystemExit("selftest: PAIRED_BASES and ALLOWED_PATHS disagree")
    leaky = (
        "<pre>SearchPhaseExecutionException[x] at 10.0.0.1:9300 in /geodata/a/b.tif"
        " via 172.31.4.5 fd00::1 web01.internal:8000</pre>"
    )
    scrubbed = scrub(leaky)
    for marker in (
        "SearchPhaseExecution",
        "10.0.0.1",
        "172.31",
        "fd00",
        "web01",
        "/geodata/",
        "<pre>",
    ):
        if marker in scrubbed:
            raise SystemExit(f"selftest: scrub left {marker!r}")
    print("selftest ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--selftest", action="store_true", help="Offline guard checks only.")
    parser.add_argument("--json", metavar="PATH", help="Also write the results as JSON.")
    parser.add_argument(
        "--base",
        default=BASE,
        choices=sorted(PAIRED_BASES),
        help="GSToRE base to probe (default: the new host).",
    )
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    rows = run_probe(args.base)
    bad = 0
    for row in rows:
        ok = row.get("status") == 200
        bad += not ok
        facts = {k: v for k, v in row.items() if k not in ("url", "name", "status")}
        print(
            f"{'OK ' if ok else 'BAD'} {row['status']!s:>4} {row['name']:<24} {json.dumps(facts)[:160]}"
        )
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fp:
            json.dump(rows, fp, indent=1)
    print(f"{len(rows) - bad}/{len(rows)} routes answered 200 ({_count} requests)")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
