"""Hermetic stand-in for EDAC GSToRE.

Responses come from ``tests/fixtures/manifest.json``, written by
``scripts/record_fixtures.py`` from real GET/HEAD traffic and scrubbed of upstream
internals (DESIGN.md D11). The router fails the test (``AssertionError``, also recorded
in :attr:`FixtureRouter.unexpected`) on:

* a request it has no fixture or override for;
* any method other than GET or HEAD;
* a URL outside the allow-list (:func:`rgis_mcp.gstore.endpoints.check_url`).

Every request is recorded in :attr:`FixtureRouter.calls`.

All allow-listed GSToRE bases (:data:`rgis_mcp.gstore.endpoints.GSTORE_BASES`: the new
``gstore.edacnm.org`` and its ``rgis.unm.edu/gstoredev`` proxy, the pre-move
``gstore.unm.edu`` and ``rgis.unm.edu/gstore``) serve the same app, so a key names its
base in one canonical form (:data:`BASE`, the default ``upstream.base_url``): a request to
any base finds the recording, whichever host it was made on (each manifest entry keeps
that real host in ``host``). :attr:`Call.url` and :attr:`Call.host` keep the real host.

Adapted from ``idss-mesa/ameriflux-mcp`` ``tests/fixture_router.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx

from rgis_mcp.config import GSTORE_BASE_URL
from rgis_mcp.gstore.endpoints import ALLOWED_PATHS, EndpointRefused, check_url

FIXTURES = Path(__file__).parent / "fixtures"
MANIFEST = FIXTURES / "manifest.json"
#: The canonical base of every key (the default ``upstream.base_url``).
BASE = GSTORE_BASE_URL
_CANONICAL = BASE.removeprefix("https://")  # "host/prefix/"
#: Sample datasets (RESEARCH.md E4).
VECTOR_UUID = "500d30ed-17c4-4350-aedb-0228f48a9f0d"
VECTOR_TYPENAME = "NM911_Address_202611"
IMAGE_UUID = "1019ba94-2978-4978-b584-668cde3f5f0d"
IMAGE_LAYER = "ortho_1-1_hm_s_nm003_2024_1"
MISSING_UUID = "00000000-0000-4000-8000-000000000000"


def canonical_location(host: str, raw_path: str) -> str:
    """``host/raw-path`` with an allow-listed GSToRE base replaced by :data:`BASE`'s."""
    host = host.lower()
    for prefix in ALLOWED_PATHS.get(host, ()):
        if raw_path.startswith(prefix):
            return _CANONICAL + raw_path[len(prefix) :]
    return host + raw_path


def canonical_key(method: str, url: httpx.URL) -> str:
    """``METHOD host/raw-path?sorted-query``; shared by the recorder and the router.

    The base part is canonical (:func:`canonical_location`): the same route on any
    allow-listed GSToRE base has the same key.
    """
    raw = url.raw_path.decode("ascii")
    path, _, query = raw.partition("?")
    params = sorted(parse_qsl(query, keep_blank_values=True))
    key = f"{method.upper()} {canonical_location(url.host, path)}"
    return f"{key}?{urlencode(params)}" if params else key


def normalize_key(key: str) -> str:
    """A key written on any allow-listed base (``GET host/path?query``), made canonical.

    The base part is folded as in :func:`canonical_key`, and the query is sorted and
    re-encoded the same way (idempotent on a key :func:`canonical_key` made).
    """
    method, _, rest = key.partition(" ")
    location, _, query = rest.partition("?")
    host, slash, path = location.partition("/")
    if not slash:
        return key
    out = f"{method} {canonical_location(host, '/' + path)}"
    params = sorted(parse_qsl(query, keep_blank_values=True))
    return f"{out}?{urlencode(params)}" if params else out


def key_for(method: str, url: str, params: dict[str, Any] | None = None) -> str:
    """The canonical key of ``url`` plus ``params`` (as the client would send them)."""
    request = httpx.Request(method, url, params=params)
    return canonical_key(method, request.url)


def load_manifest(path: Path = MANIFEST) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    entries = json.loads(path.read_text(encoding="utf-8"))
    return {normalize_key(e["key"]): e for e in entries}


@dataclass
class Reply:
    status: int = 200
    content: bytes = b""
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, payload: Any, status: int = 200) -> Reply:
        return cls(status, json.dumps(payload).encode("utf-8"))


@dataclass
class Call:
    method: str
    url: str
    host: str
    path: str
    key: str
    headers: dict[str, str]


Responder = Reply | Callable[[Call], Reply] | type[Exception]


class FixtureRouter:
    def __init__(self, manifest: dict[str, dict[str, Any]] | None = None) -> None:
        self.manifest = load_manifest() if manifest is None else manifest
        self.calls: list[Call] = []
        self.unexpected: list[str] = []
        self.extra: dict[str, Responder] = {}
        self._queued: list[Responder] = []

    # ---------------------------------------------------------------- configuration

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def add(self, key: str, responder: Responder) -> None:
        """Serve ``responder`` for ``key`` on any base (takes priority over fixtures)."""
        self.extra[normalize_key(key)] = responder

    def inject(self, responder: Responder, times: int = 1) -> None:
        """Serve ``responder`` to the next ``times`` requests."""
        self._queued.extend([responder] * times)

    # ---------------------------------------------------------------- inspection

    def keys(self) -> list[str]:
        return [c.key for c in self.calls]

    def calls_to(self, path_fragment: str) -> list[Call]:
        return [c for c in self.calls if path_fragment in c.path]

    # ---------------------------------------------------------------- handling

    def _fail(self, message: str) -> AssertionError:
        self.unexpected.append(message)
        return AssertionError(message)

    def handle(self, request: httpx.Request) -> httpx.Response:
        call = Call(
            method=request.method,
            url=str(request.url),
            host=request.url.host,
            path=request.url.path,
            key=canonical_key(request.method, request.url),
            headers={k.lower(): v for k, v in request.headers.items()},
        )
        self.calls.append(call)
        try:
            check_url(call.method, call.url)
        except EndpointRefused as exc:
            raise self._fail(f"request outside the allow-list ({exc}): {call.key}") from None
        if request.content:
            raise self._fail(f"request with a body: {call.key}")
        if self._queued:
            return self._respond(self._queued.pop(0), call, request)
        if call.key in self.extra:
            return self._respond(self.extra[call.key], call, request)
        entry = self.manifest.get(call.key)
        if entry is None:
            raise self._fail(f"unexpected upstream call: {call.key}")
        return self._finish(self._from_entry(entry))

    @staticmethod
    def _from_entry(entry: dict[str, Any]) -> Reply:
        content = (FIXTURES / entry["file"]).read_bytes() if entry.get("file") else b""
        return Reply(
            entry["status"],
            content,
            entry.get("contentType") or "",
            dict(entry.get("headers") or {}),
        )

    def _respond(self, responder: Responder, call: Call, request: httpx.Request) -> httpx.Response:
        if isinstance(responder, type) and issubclass(responder, Exception):
            raise responder("injected failure", request=request)  # type: ignore[call-arg]
        reply = responder(call) if callable(responder) else responder
        return self._finish(reply)

    @staticmethod
    def _finish(reply: Reply) -> httpx.Response:
        headers = {"content-type": reply.content_type} if reply.content_type else {}
        headers.update(reply.headers)
        return httpx.Response(reply.status, content=reply.content, headers=headers)


__all__ = [
    "BASE",
    "FIXTURES",
    "IMAGE_LAYER",
    "IMAGE_UUID",
    "MISSING_UUID",
    "VECTOR_TYPENAME",
    "VECTOR_UUID",
    "Call",
    "FixtureRouter",
    "Reply",
    "canonical_key",
    "canonical_location",
    "key_for",
    "load_manifest",
    "normalize_key",
]
