"""The one upstream HTTP client (DESIGN.md D1, D2, D9, D11 and section 5).

Every request to EDAC GSToRE goes through :class:`GstoreClient`:

* **Allow-list on every hop.** URLs are built only from the route templates in
  :mod:`rgis_mcp.gstore.endpoints` and checked with :func:`check_url` before any
  socket opens. Redirects are followed by hand, at most ``upstream.max_redirects``
  hops, and each hop is checked again and counted as a request.
* **Parameter rules on every hop.** :func:`check_params` applies the family's allowed
  query parameters (D5 on the WFS; a small ``limit`` on the feature stream) to the first
  request and to the query of every redirect target. Feature-stream redirects are
  refused outright. With ``upstream.wfs_propertyname`` off (the default, RESEARCH.md
  E30) a WFS query carrying ``PROPERTYNAME`` is refused too, on every hop.
* **GET and HEAD only**, never a body.
* **Politeness.** One shared token bucket and semaphore
  (:class:`~rgis_mcp.gstore.ratelimit.RateLimiter`); at most
  ``upstream.max_requests_per_call`` requests per tool call (``call_budget_exceeded``);
  one retry, for metadata GETs only (D9), on network errors (also mid-body), 429
  (honouring ``Retry-After``) and 502-504. A 520 is GSToRE's own failure page and is
  never retried; nor is a map, a feature page or a HEAD.
* **Circuit breakers** per endpoint family (:mod:`rgis_mcp.gstore.health`).
* **Caching** per family (:mod:`rgis_mcp.gstore.cache`), with single-flight and
  stale-if-error.
* **Sanitizing.** Error detail is passed through :func:`~rgis_mcp.sanitize.sanitize`
  before it is stored on an exception or logged, and endpoint labels never carry a
  query string (DESIGN.md D11).
* **OGC exceptions.** A ``ServiceExceptionReport`` or ``ExceptionReport`` returned with
  HTTP 200 (RESEARCH.md E15) raises ``RgisApiError(kind="ows")``.

Adapted from ``idss-mesa/ameriflux-mcp`` ``ameriflux/client.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

import asyncio
import codecs
import json
import random
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urljoin, urlsplit

import httpx
import structlog

from rgis_mcp import __version__
from rgis_mcp.config import CacheConfig
from rgis_mcp.errors import RgisApiError, ToolError
from rgis_mcp.gstore.cache import CacheFamily, CacheStats, TTLCache, cache_key
from rgis_mcp.gstore.endpoints import (
    EndpointRefused,
    Family,
    Route,
    check_params,
    check_redirect,
    check_url,
    follows_redirects,
)
from rgis_mcp.gstore.health import Breakers, BreakerStatus
from rgis_mcp.gstore.ratelimit import RateLimiter
from rgis_mcp.sanitize import sanitize

if TYPE_CHECKING:
    from rgis_mcp.config import UpstreamConfig
    from rgis_mcp.context import BackendName, UpstreamStats

REPO_URL = "https://github.com/idss-mesa/rgis-mcp"
SERVICE = "RGIS (EDAC GSToRE)"
log = structlog.get_logger("rgis_mcp.http")

#: Endpoint family -> cache family (``None``: never cached).
CACHE_FAMILY: dict[str, CacheFamily | None] = {
    "search": "search",
    "folders": "folders",
    "gazetteer": "gazetteer",
    "records": "records",
    "metadata": "metadata",
    "wms": "maps",
    "wfs": "features",
    "wfs-hits": "features",
    "wcs": None,
    "downloads-head": "downloads_head",
    "stream": "features",
}
OGC_FAMILIES: frozenset[str] = frozenset({"wms", "wfs", "wfs-hits", "wcs"})
#: Statuses retried (besides network errors). 500 and 520 are deterministic upstream.
RETRY_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})
#: D9: retry only idempotent metadata GETs; never a map, a feature page, WCS or a HEAD.
RETRY_FAMILIES: frozenset[str] = frozenset(
    {"search", "folders", "gazetteer", "records", "metadata"}
)
REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_ERROR_BODY_BYTES = 64 * 1024
_OWS_ROOT = re.compile(
    rb"^\s*(?:<\?xml[^>]{0,400}\?>\s*)?(?:<!--(?:[^-]|-(?!->)){0,4000}-->\s*|<!DOCTYPE[^>]{0,400}>\s*){0,20}"
    rb"<(?:[A-Za-z0-9_]+:)?(?:ServiceExceptionReport|ExceptionReport)\b",
    re.S,
)
_OWS_TEXT = re.compile(
    rb"<(?:[A-Za-z0-9_]+:)?(?:ServiceException|ExceptionText)\b[^>]*>(.*?)</", re.S
)


def user_agent(suffix: str | None = None) -> str:
    """``rgis-mcp/<version> (+repo)`` plus an optional single-line suffix."""
    agent = f"rgis-mcp/{__version__} (+{REPO_URL})"
    if suffix:
        clean = " ".join(suffix.split())
        return f"{agent} {clean}" if clean else agent
    return agent


def endpoint_label(method: str, url: str) -> str:
    """``GET host/path``: what ``source.endpoints`` shows (no scheme, query or fragment)."""
    parts = urlsplit(url)
    return f"{method.upper()} {(parts.hostname or '').lower()}{parts.path}"


def _safe_label(method: str, url: str) -> str:
    """:func:`endpoint_label` passed through sanitize(): after a redirect hop the path
    was chosen upstream (D11)."""
    return sanitize(endpoint_label(method, url))


def ows_exception(body: bytes) -> str | None:
    """The text of an OGC exception report, or ``None`` when ``body`` is not one."""
    head = body[:8192]
    if not _OWS_ROOT.match(head):
        return None
    texts = [m.group(1).decode("utf-8", "replace").strip() for m in _OWS_TEXT.finditer(head)]
    return sanitize(" ".join(t for t in texts if t)) or "OGC exception report"


@dataclass
class Fetched:
    """One upstream response body."""

    body: bytes
    status: int
    content_type: str | None
    endpoint: str
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        """The body decoded by its charset header, else its XML declaration, else UTF-8.

        MapServer declares ``encoding="ISO-8859-1"`` on WMS and WFS XML; decoding that as
        UTF-8 would garble names such as "Doña Ana".
        """
        header = self.headers.get("content-type") or self.content_type
        try:
            text = self.body.decode(_charset(header, self.body), "replace")
        except (LookupError, UnicodeError):  # defence in depth: _charset allow-lists
            text = self.body.decode("utf-8", "replace")
        # No lone surrogates: they would break JSON serialization of any output.
        return text.encode("utf-8", "replace").decode("utf-8")


_CHARSET = re.compile(r"charset\s*=\s*\"?([A-Za-z0-9_.:-]+)", re.I)
_XML_ENCODING = re.compile(rb"^\s*<\?xml[^>]*encoding\s*=\s*[\"']([A-Za-z0-9_.:-]+)[\"']")


#: Text codecs a body may declare (normalised :func:`codecs.lookup` names). Anything
#: else (bytes-to-bytes codecs such as base64 or zlib, idna, utf-7, unicode_escape)
#: either fails to decode or yields lone surrogates, so it falls back to UTF-8.
_CHARSETS: frozenset[str] = frozenset(
    {"utf-8", "utf-8-sig", "iso8859-1", "cp1252", "ascii", "utf-16", "utf-16-le", "utf-16-be"}
)


def _charset(content_type: str | None, body: bytes) -> str:
    """A codec name for ``body``: the header charset, the XML declaration, or UTF-8.

    Only names in :data:`_CHARSETS` are honoured.
    """
    candidates: list[str] = []
    if content_type and (m := _CHARSET.search(content_type)):
        candidates.append(m.group(1))
    if m2 := _XML_ENCODING.match(body[:200]):
        candidates.append(m2.group(1).decode("ascii"))
    for name in candidates:
        try:
            codec = codecs.lookup(name).name
        except LookupError:
            continue
        if codec in _CHARSETS:
            return codec
    return "utf-8"


class GstoreClient:
    """Async client for EDAC GSToRE v3 and its per-dataset OGC services."""

    def __init__(
        self,
        upstream: UpstreamConfig,
        cache_config: CacheConfig | None = None,
        *,
        disk_dir: Path | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.config = upstream
        self.base_url = upstream.base_url
        check_url("GET", self.base_url)
        self._clock = clock
        self._sleep = sleep
        self.cache = TTLCache(
            cache_config or CacheConfig(),
            disk_dir=disk_dir,
            clock=clock,
            wall_clock=wall_clock,
            sleep=sleep,
        )
        self.limiter = RateLimiter(
            requests_per_second=upstream.requests_per_second,
            burst=upstream.burst,
            max_concurrency=upstream.max_concurrency,
            max_wait_s=upstream.max_wait_s,
            clock=clock,
            sleep=sleep,
        )
        self.breakers = Breakers(
            failure_threshold=upstream.breaker_failures,
            cooldown_s=upstream.breaker_cooldown_s,
            clock=clock,
        )
        self._http = httpx.AsyncClient(
            transport=http_transport,
            timeout=httpx.Timeout(upstream.search_timeout_s, connect=upstream.connect_timeout_s),
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            headers={
                "User-Agent": user_agent(upstream.user_agent_suffix),
                "Accept-Encoding": "gzip",
            },
            follow_redirects=False,
        )

    # ------------------------------------------------------------------ rules

    def url(self, route: Route, **parts: str) -> str:
        """Absolute URL of ``route`` with validated, quoted ``parts`` (no query)."""
        return self.base_url + route.path(**parts)

    def timeout_for(self, family: Family) -> float:
        cfg = self.config
        return {
            "search": cfg.search_timeout_s,
            "folders": cfg.folders_timeout_s,
            "gazetteer": cfg.gazetteer_timeout_s,
            "records": cfg.record_timeout_s,
            "metadata": cfg.metadata_timeout_s,
            "wms": cfg.ogc_timeout_s,
            "wfs": cfg.ogc_timeout_s,
            "wfs-hits": cfg.ogc_timeout_s,
            "wcs": cfg.ogc_timeout_s,
            "downloads-head": cfg.head_timeout_s,
            "stream": cfg.ogc_timeout_s,
        }[family]

    @staticmethod
    def _charge(stats: UpstreamStats) -> None:
        """Count one request against the call's budget (DESIGN.md D9)."""
        if stats.max_requests is not None and stats.requests >= stats.max_requests:
            raise ToolError(
                "call_budget_exceeded",
                f"This call reached its limit of {stats.max_requests} upstream requests.",
                details={"maxRequestsPerCall": stats.max_requests},
                hint="Narrow the request (smaller limit, fewer includes) or split it into "
                "several calls.",
            )
        stats.requests += 1

    def _error(
        self, status: int, detail: str, url: str, *, method: str = "GET", **kw: Any
    ) -> RgisApiError:
        clean = sanitize(detail)[:300] or "no detail"
        return RgisApiError(status, clean, _safe_label(method, url), service=SERVICE, **kw)

    def _retry_after(self, headers: Mapping[str, str]) -> float:
        value = headers.get("retry-after")
        if value is not None:
            try:
                return min(max(float(value), 0.0), 300.0)
            except ValueError:
                pass
        return 5.0

    async def _backoff(self, attempt: int) -> None:
        delay = min(self.config.backoff_base_s * (2 ** (attempt - 1)), 30.0)
        await self._sleep(delay + random.uniform(0, 0.25))  # noqa: S311 - jitter, not crypto

    # ------------------------------------------------------------------ sending

    async def _read(
        self, response: httpx.Response, url: str, max_bytes: int, *, truncate: bool = False
    ) -> bytes:
        """Read and close ``response``; past ``max_bytes`` raise a decode error, or stop."""
        chunks: list[bytes] = []
        total = 0
        try:
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    if truncate:
                        chunks.append(chunk[: max(0, max_bytes - (total - len(chunk)))])
                        break
                    raise self._error(
                        response.status_code,
                        f"response larger than the {max_bytes}-byte cap",
                        url,
                        kind="decode",
                        content_type=_content_type(response),
                    )
                chunks.append(chunk)
        finally:
            await response.aclose()
        return b"".join(chunks)

    async def request(
        self,
        method: str,
        url: str,
        *,
        family: Family,
        stats: UpstreamStats,
        params: Sequence[tuple[str, str]] | None = None,
        accept: str | None = None,
        max_bytes: int | None = None,
    ) -> Fetched:
        """GET or HEAD ``url`` (uncached); raises :class:`RgisApiError` unless 2xx.

        Each attempt holds one concurrency slot from send until its body has been read
        (D9: at most ``max_concurrency`` transfers in flight). Network errors while
        sending *or* while reading the body count against the family's breaker and are
        retried only for families in :data:`RETRY_FAMILIES`. Every attempt and every
        redirect hop is charged to the call budget and re-checked against the allow-list
        and the family's parameter rules.
        """
        check_url(method, url)
        check_params(family, _query_of(url) + list(params or ()))
        self._check_propertyname(family, _query_of(url) + list(params or ()))
        label = endpoint_label(method, url)
        stats.record_endpoint(label)
        headers = {"Accept": accept} if accept else None
        timeout = httpx.Timeout(self.timeout_for(family), connect=self.config.connect_timeout_s)
        attempts = self.config.max_attempts if family in RETRY_FAMILIES else 1
        cap = max_bytes or self.config.max_response_bytes
        attempt = 0
        hops = 0
        current = url
        query: Sequence[tuple[str, str]] | None = params
        while True:
            attempt += 1
            self.breakers.before(family)
            started = self._clock()
            failure: str | None = None
            redirect: str | None = None
            retry_after: float | None = None
            try:
                self._charge(stats)
                async with self.limiter.slot():
                    request = self._http.build_request(
                        method,
                        current,
                        params=httpx.QueryParams(list(query)) if query else None,
                        headers=headers,
                        timeout=timeout,
                    )
                    try:
                        response = await self._http.send(request, stream=True)
                        status = response.status_code
                        content_type = _content_type(response)
                        resp_headers = {k.lower(): v for k, v in response.headers.items()}
                        body = b""
                        if status in REDIRECT_STATUSES and "location" in resp_headers:
                            await response.aclose()
                            redirect = resp_headers["location"]
                        elif status in RETRY_STATUSES and attempt < attempts:
                            await response.aclose()
                        elif status >= 300:
                            body = await self._read(
                                response, current, _ERROR_BODY_BYTES, truncate=True
                            )
                        elif method.upper() == "HEAD":
                            await response.aclose()
                        else:
                            body = await self._read(response, current, cap)
                    except httpx.HTTPError as exc:
                        failure = type(exc).__name__
            except BaseException:
                self.breakers.release(family)
                raise
            log.debug(
                "upstream.http",
                endpoint=_safe_label(method, current),
                status=0 if failure else status,
                ms=round((self._clock() - started) * 1000, 1),
                attempt=attempt,
            )
            if failure is not None:
                self.breakers.record(family, 0, failure)
                if attempt < attempts:
                    await self._backoff(attempt)
                    continue
                raise self._error(0, failure, current, method=method, kind="transport")
            self.breakers.record(family, status)
            if redirect is not None:
                hops += 1
                if not follows_redirects(family):
                    # A hop could drop the feature stream's limit (D4): never follow one.
                    raise self._error(
                        status, "redirect refused for this route", current, method=method
                    )
                if hops > self.config.max_redirects:
                    raise self._error(status, "too many redirects", current, method=method)
                target = urljoin(current, redirect)
                try:
                    # Same host rules as any hop, the same route family (D2, D4), and the
                    # family's parameter rules on the target's own query (D5).
                    check_redirect(method, family, target)
                    check_params(family, _query_of(target))
                    self._check_propertyname(family, _query_of(target))
                except EndpointRefused:
                    # Never echo the Location value: it may name an internal host or path.
                    raise self._error(
                        status,
                        "redirect to a location outside the allow-list",
                        current,
                        method=method,
                    ) from None
                current, query, attempt = target, None, 0
                continue
            if status in RETRY_STATUSES and attempt < attempts:
                if status == 429:
                    retry_after = self._retry_after(resp_headers)
                    self.limiter.penalize(retry_after)
                else:
                    await self._backoff(attempt)
                continue
            if status >= 300:
                if status == 429:
                    self.limiter.penalize(self._retry_after(resp_headers))
                raise self._error(
                    status,
                    body.decode("utf-8", "replace") or "redirect not followed",
                    current,
                    method=method,
                    content_type=content_type,
                    retry_after_s=self._retry_after(resp_headers) if status == 429 else None,
                )
            _note_backend(stats, "ogc" if family in OGC_FAMILIES else "gstore")
            if family in OGC_FAMILIES and body:
                report = ows_exception(body)
                if report is not None:
                    raise self._error(
                        status, report, current, kind="ows", content_type=content_type
                    )
            return Fetched(body, status, content_type, label, resp_headers)

    # ------------------------------------------------------------------ cached reads

    def _params(
        self, route: Route, params: Mapping[str, str | int | None] | None
    ) -> list[tuple[str, str]]:
        """The route's fixed parameters first (``version=3``, D3), then the caller's.

        Checked against the route's parameter rules here too, so a refused query fails
        the same way whether or not its answer is cached.
        """
        fixed = list(route.fixed_params)
        fixed_keys = {k for k, _ in fixed}
        extra = [
            (k, str(v)) for k, v in (params or {}).items() if v is not None and k not in fixed_keys
        ]
        query = fixed + extra
        check_params(route.family, query)
        self._check_propertyname(route.family, query)
        return query

    def _check_propertyname(self, family: Family, query: Sequence[tuple[str, str]]) -> None:
        """Refuse WFS ``PROPERTYNAME`` unless ``upstream.wfs_propertyname`` is on.

        The relocated host answers every GetFeature that carries it with HTTP 520
        (RESEARCH.md E30); the tools pick fields locally instead.
        """
        if self.config.wfs_propertyname or family != "wfs":
            return
        if any(name.strip().upper() == "PROPERTYNAME" for name, _ in query):
            raise EndpointRefused(
                "parameter PROPERTYNAME is not sent while upstream.wfs_propertyname is off"
            )

    async def _cached(
        self,
        url: str,
        query: list[tuple[str, str]],
        *,
        family: Family,
        cache_family: CacheFamily | None,
        stats: UpstreamStats,
        load: Callable[[], Awaitable[Any]],
        use_cache: bool,
        method: str = "GET",
        accept: Callable[[Any], bool] | None = None,
    ) -> Any:
        """``load()`` through the cache; ``accept`` re-checks a value read from disk."""
        if not use_cache or cache_family is None:
            return await load()
        stats.record_endpoint(endpoint_label(method, url))
        value, hit = await self.cache.get_or_fetch(
            cache_family, cache_key(method, url, dict(query)), load, accept=accept
        )
        if hit in ("hit", "stale", "disk"):
            stats.cache_hits += 1
            _note_backend(stats, "ogc" if family in OGC_FAMILIES else "gstore")
        if hit == "stale":
            stats.stale_served += 1
        return value

    async def get_json(
        self,
        route: Route,
        *,
        stats: UpstreamStats,
        parts: Mapping[str, str] | None = None,
        params: Mapping[str, str | int | None] | None = None,
        expect: type = dict,
        required: Iterable[str] = (),
        use_cache: bool = True,
        cache_family: CacheFamily | None = None,
        max_bytes: int | None = None,
        strict_numbers: bool = False,
    ) -> Any:
        """GET a JSON route, check its top-level shape (drift) and cache the result.

        ``max_bytes`` caps the body (default ``upstream.max_response_bytes``);
        ``strict_numbers`` refuses ``NaN`` and ``Infinity``, which Python's parser
        otherwise accepts.
        """
        url = self.url(route, **(parts or {}))
        query = self._params(route, params)
        needed = tuple(required)

        async def load() -> Any:
            fetched = await self.request(
                "GET",
                url,
                family=route.family,
                stats=stats,
                params=query,
                accept="application/json",
                max_bytes=max_bytes,
            )
            try:
                if strict_numbers:
                    payload = json.loads(fetched.body, parse_constant=_refuse_constant)
                else:
                    payload = json.loads(fetched.body)
            except (ValueError, RecursionError):
                raise self._error(
                    fetched.status,
                    "not JSON",
                    url,
                    kind="decode",
                    content_type=fetched.content_type,
                ) from None
            if not isinstance(payload, expect):
                raise self._error(200, "unexpected shape", url, kind="drift", missing=["<root>"])
            if needed and isinstance(payload, dict):
                missing = [k for k in needed if k not in payload]
                if missing:
                    raise self._error(200, "missing keys", url, kind="drift", missing=missing)
            return payload

        def accept(value: Any) -> bool:
            """The same drift check for a value read back from disk."""
            if not isinstance(value, expect):
                return False
            return not needed or not isinstance(value, dict) or all(k in value for k in needed)

        return await self._cached(
            url,
            query,
            family=route.family,
            cache_family=cache_family or CACHE_FAMILY[route.family],
            stats=stats,
            load=load,
            use_cache=use_cache,
            accept=accept,
        )

    async def get_text(
        self,
        route: Route,
        *,
        stats: UpstreamStats,
        parts: Mapping[str, str] | None = None,
        params: Mapping[str, str | int | None] | None = None,
        accept: str | None = None,
        use_cache: bool = True,
        cache_family: CacheFamily | None = None,
        max_bytes: int | None = None,
    ) -> str:
        """GET a text route (metadata XML, capabilities, GML) and cache the decoded text."""
        url = self.url(route, **(parts or {}))
        query = self._params(route, params)

        async def load() -> str:
            fetched = await self.request(
                "GET",
                url,
                family=route.family,
                stats=stats,
                params=query,
                accept=accept,
                max_bytes=max_bytes,
            )
            return fetched.text

        value: str = await self._cached(
            url,
            query,
            family=route.family,
            cache_family=cache_family or CACHE_FAMILY[route.family],
            stats=stats,
            load=load,
            use_cache=use_cache,
            accept=_is_str,
        )
        return value

    async def get_bytes(
        self,
        route: Route,
        *,
        stats: UpstreamStats,
        parts: Mapping[str, str] | None = None,
        params: Mapping[str, str | int | None] | None = None,
        accept: str | None = None,
        use_cache: bool = True,
        max_bytes: int | None = None,
    ) -> Fetched:
        """GET a binary route (a WMS PNG); cached in memory only."""
        url = self.url(route, **(parts or {}))
        query = self._params(route, params)

        async def load() -> Fetched:
            return await self.request(
                "GET",
                url,
                family=route.family,
                stats=stats,
                params=query,
                accept=accept,
                max_bytes=max_bytes,
            )

        value: Fetched = await self._cached(
            url,
            query,
            family=route.family,
            cache_family=CACHE_FAMILY[route.family],
            stats=stats,
            load=load,
            use_cache=use_cache,
        )
        return value

    async def head(
        self,
        route: Route,
        *,
        stats: UpstreamStats,
        parts: Mapping[str, str] | None = None,
        use_cache: bool = True,
    ) -> dict[str, str | None]:
        """HEAD a download route; returns its size, type and date, never the body (D4)."""
        url = self.url(route, **(parts or {}))

        async def load() -> dict[str, str | None]:
            fetched = await self.request("HEAD", url, family=route.family, stats=stats)
            return {
                "contentLength": _head_value(
                    "content-length", fetched.headers.get("content-length")
                ),
                "contentType": fetched.content_type,
                "lastModified": _head_value("last-modified", fetched.headers.get("last-modified")),
            }

        value: dict[str, str | None] = await self._cached(
            url,
            [],
            family=route.family,
            cache_family=CACHE_FAMILY[route.family],
            stats=stats,
            load=load,
            use_cache=use_cache,
            method="HEAD",
            accept=_is_head_record,
        )
        return value

    # ------------------------------------------------------------------ status

    def cache_stats(self) -> CacheStats:
        return self.cache.stats()

    def breaker_status(self) -> list[BreakerStatus]:
        return self.breakers.status()

    async def aclose(self) -> None:
        await self._http.aclose()


def _note_backend(stats: UpstreamStats, backend: BackendName) -> None:
    """Record which backend served a call; two different ones make it ``mixed``."""
    if stats.backend is None or stats.backend == backend:
        stats.backend = backend
    else:
        stats.backend = "mixed"


def _query_of(url: str) -> list[tuple[str, str]]:
    """The query parameters already in ``url`` (a redirect target carries its own)."""
    return parse_qsl(urlsplit(url).query, keep_blank_values=True)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name}")


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


_HEAD_KEYS = frozenset({"contentLength", "contentType", "lastModified"})


def _is_head_record(value: Any) -> bool:
    """A cached :meth:`GstoreClient.head` result: exactly its three keys, str or None."""
    return (
        isinstance(value, dict)
        and set(value) == _HEAD_KEYS
        and all(v is None or isinstance(v, str) for v in value.values())
    )


_MEDIA_TYPE = re.compile(r"^[A-Za-z0-9.+-]{1,40}/[A-Za-z0-9.+-]{1,80}$")
_HTTP_DATE = re.compile(r"^[A-Za-z]{3}, \d{2} [A-Za-z]{3} \d{4} \d{2}:\d{2}:\d{2} GMT$")


def _content_type(response: httpx.Response) -> str | None:
    """The bare media type (``type/subtype``), or None: the header is never echoed raw (D11)."""
    value = (response.headers.get("content-type") or "").split(";")[0].strip()
    return value if _MEDIA_TYPE.fullmatch(value) else None


def _head_value(name: str, value: str | None) -> str | None:
    """A HEAD header fit for output: digits for a length, an HTTP date, else None."""
    text = (value or "").strip()
    if name == "content-length":
        return text if text.isascii() and text.isdigit() and len(text) <= 15 else None
    return text if _HTTP_DATE.fullmatch(text) else None


__all__ = [
    "CACHE_FAMILY",
    "OGC_FAMILIES",
    "REPO_URL",
    "RETRY_FAMILIES",
    "RETRY_STATUSES",
    "Fetched",
    "GstoreClient",
    "endpoint_label",
    "ows_exception",
    "user_agent",
]
