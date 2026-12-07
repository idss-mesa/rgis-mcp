"""Structured error types for rgis-mcp.

Tool handlers raise :class:`ToolError` for every user-facing failure; the server
boundary turns it into an ``isError`` tool result whose ``structuredContent`` is
``{"error": {"code", "message", "details", "hint"}}``. Python tracebacks never
reach the wire.

:class:`RgisApiError` is what the GSToRE client raises for a failed upstream call;
:func:`map_api_error` translates it into a :class:`ToolError`. GSToRE is keyless,
so a 401/403 is never "missing credentials". Its HTTP 520 is **not** a CDN error:
MapServer and Elasticsearch failures come back as 520 HTML pages that leak internal
hosts and paths (RESEARCH.md E20), so upstream bodies are always passed through
:func:`rgis_mcp.sanitize.sanitize` before they reach a message (DESIGN.md D11).

Adapted from ``idss-mesa/ameriflux-mcp`` ``errors.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from rgis_mcp.sanitize import sanitize

ErrorCode = Literal[
    "invalid_argument",
    "not_found",
    "ambiguous_input",
    "upstream_forbidden",
    "rate_limited",
    "call_budget_exceeded",
    "upstream_error",
    "upstream_unavailable",
    "feature_unavailable",
    "not_available_in_http_mode",
    "result_too_large",
    "unknown_tool",
    "internal_error",
]

ISSUES_URL = "https://github.com/idss-mesa/rgis-mcp/issues"
#: HTTP statuses that mean the service is down (gateway, maintenance, overload), not that
#: the request failed: mapped to ``upstream_unavailable``.
OUTAGE_STATUSES: frozenset[int] = frozenset({502, 503, 504})


class ToolError(Exception):
    """A structured, user-facing failure raised from a tool handler."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message
        self.details: dict[str, Any] = dict(details) if details else {}
        self.hint = hint

    def to_payload(self) -> dict[str, Any]:
        """Return the ``{"error": {...}}`` structure sent as ``structuredContent``."""
        error: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }
        if self.hint:
            error["hint"] = self.hint
        return {"error": error}

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"ToolError(code={self.code!r}, message={self.message!r})"


class InputRequired(Exception):
    """Raised by a handler that needs one more round trip with the user (MRTR).

    Kept from the template for the protocol surface; no v0.1 rgis-mcp tool elicits.
    ``state`` travels to the client and back as ``requestState``, so it must never
    hold a secret, a filesystem path or an authorization decision.
    """

    def __init__(
        self,
        *,
        key: str,
        message: str,
        requested_schema: Mapping[str, Any],
        state: Mapping[str, Any],
    ) -> None:
        super().__init__(message)
        self.key = key
        self.message = message
        self.requested_schema: dict[str, Any] = dict(requested_schema)
        self.state: dict[str, Any] = dict(state)


class RgisApiError(Exception):
    """A failed upstream call (GSToRE REST or a per-dataset OGC service).

    ``kind``: an HTTP error status (``http``), a network failure or timeout
    (``transport``, ``status == 0``), an unparseable body (``decode``), a shape that
    no longer matches what rgis-mcp expects (``drift``), or an OGC
    ``ServiceExceptionReport``/``ExceptionReport`` returned with HTTP 200 (``ows``,
    RESEARCH.md E15).
    """

    def __init__(
        self,
        status: int,
        detail: str,
        path: str,
        *,
        retry_after_s: float | None = None,
        kind: Literal["http", "transport", "decode", "drift", "ows"] = "http",
        content_type: str | None = None,
        service: str = "RGIS (EDAC GSToRE)",
        missing: Iterable[str] = (),
    ) -> None:
        super().__init__(f"{status} {path}: {sanitize(detail)[:200]}")
        self.status = status
        self.detail = detail
        self.path = path
        self.retry_after_s = retry_after_s
        self.kind = kind
        self.content_type = content_type
        self.service = service
        self.missing: list[str] = list(missing)


def redact(text: str, secrets: Iterable[str]) -> str:
    """Replace every occurrence of each non-empty secret in ``text`` with ``***``."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def map_api_error(
    exc: RgisApiError,
    *,
    entity: str | None = None,
    identifier: str | None = None,
    secrets: Iterable[str] = (),
) -> ToolError:
    """Translate an upstream failure into a :class:`ToolError`; bodies are sanitized."""
    detail = sanitize(redact(exc.detail or "", tuple(secrets)))[:300]
    endpoint = sanitize(exc.path)
    service = exc.service

    if exc.kind == "transport":
        return ToolError(
            "upstream_unavailable",
            f"{service} could not be reached (network error or timeout).",
            details={"reason": detail, "endpoint": endpoint},
            hint="Retry in a moment; rgis_ping(check_api=true) checks connectivity.",
        )
    if exc.kind == "decode":
        return ToolError(
            "upstream_error",
            f"{service} returned a response that could not be parsed.",
            details={"status": exc.status, "contentType": exc.content_type, "endpoint": endpoint},
        )
    if exc.kind == "drift":
        return ToolError(
            "upstream_error",
            f"{service} answered with a shape rgis-mcp does not recognize; the API may have "
            "changed.",
            details={"drift": {"endpoint": endpoint, "missing": exc.missing}},
            hint=f"Report it at {ISSUES_URL}.",
        )
    if exc.kind == "ows":
        return ToolError(
            "upstream_error",
            f"{service} map/feature service reported an exception: {detail}",
            details={"endpoint": endpoint},
        )

    status = exc.status
    if status in (401, 403):
        return ToolError(
            "upstream_forbidden",
            f"{service} refused the request (HTTP {status}).",
            details={"endpoint": endpoint, "status": status},
        )
    if status in (404, 410):
        details: dict[str, Any] = {"endpoint": endpoint}
        if entity:
            details["entity"] = entity
        if identifier:
            details["identifier"] = identifier
        what = f"{entity} {identifier!r}" if entity and identifier else "The requested item"
        return ToolError("not_found", f"{what} was not found in RGIS.", details=details)
    if status in (400, 422):
        return ToolError(
            "invalid_argument",
            f"{service} rejected the request.",
            details={"endpoint": endpoint, "status": status, "upstream": detail},
        )
    if status == 429:
        return ToolError(
            "rate_limited",
            f"{service} rate limit was exceeded; wait before retrying.",
            details={"retryAfterSeconds": exc.retry_after_s, "endpoint": endpoint},
        )
    if status == 520:
        # GSToRE's own failure page (MapServer/Elasticsearch/missing file), not a CDN error.
        return ToolError(
            "upstream_error",
            f"{service} failed on this request (HTTP 520); the dataset's service or backing "
            "file may be broken upstream.",
            details={"status": status, "endpoint": endpoint},
            hint="Try another dataset or service; this endpoint may be broken upstream.",
        )
    if status in OUTAGE_STATUSES:
        # A gateway, maintenance page or overload (the old hosts answer an Apache 503 since
        # 2026-12-04, RESEARCH.md E28): the service is down, not this request.
        return ToolError(
            "upstream_unavailable",
            f"{service} is unavailable (HTTP {status}); it may be down or moved.",
            details={"status": status, "endpoint": endpoint},
            hint="Retry later. Counties, tribal areas and quads (rgis_resolve_place), "
            "rgis_browse_themes and vector or file searches still answer from bundled data; "
            "rgis_ping(check_api=true) checks the API.",
        )
    if status >= 500:
        return ToolError(
            "upstream_error",
            f"{service} failed with HTTP {status}.",
            details={"status": status, "endpoint": endpoint},
        )
    return ToolError(
        "upstream_error",
        f"{service} answered HTTP {status}.",
        details={"status": status, "endpoint": endpoint},
    )
