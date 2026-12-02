"""One circuit breaker per endpoint family (DESIGN.md section 5).

A breaker opens after ``upstream.breaker_failures`` consecutive failures (default 3)
and refuses requests for ``upstream.breaker_cooldown_s`` (default 120 s). After the
cool-down it is half-open: one trial request goes through, and its outcome closes or
re-opens the breaker. Open breakers are reported by ``rgis_ping`` and
``rgis://reference/endpoint-status``.

What counts as a failure:

* a network error or timeout, and HTTP 429 or any 5xx except 520, in every family;
* HTTP 520 only in the families that are not per dataset (search, folders,
  gazetteer). A 520 from a dataset's own service usually means that one dataset is
  broken (for example the missing LiDAR files behind WCS, RESEARCH.md E17), and must
  not take the service down for every other dataset.

A 4xx is the caller's problem (bad uuid, bad parameter) and resets the count, since
the service answered.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from rgis_mcp.errors import ToolError
from rgis_mcp.gstore.endpoints import Family

#: Families where a 520 is a service-wide failure, not one broken dataset.
SERVICE_WIDE_520: frozenset[str] = frozenset({"search", "folders", "gazetteer"})

BreakerState = Literal["closed", "open", "half-open"]


@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float | None = None
    trial_in_flight: bool = False
    last_error: str | None = None
    total_failures: int = 0


@dataclass(frozen=True)
class BreakerStatus:
    family: str
    state: BreakerState
    consecutive_failures: int
    total_failures: int
    retry_after_s: float | None
    last_error: str | None


def is_failure(family: Family, status: int) -> bool:
    """Does an HTTP status count against ``family``'s breaker? (``0`` = network error.)"""
    if status == 0 or status == 429:
        return True
    if status == 520:
        return family in SERVICE_WIDE_520
    return status >= 500


class Breakers:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_s: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self._clock = clock
        self._breakers: dict[str, _Breaker] = {}

    def _get(self, family: str) -> _Breaker:
        return self._breakers.setdefault(family, _Breaker())

    def _state(self, breaker: _Breaker, now: float) -> BreakerState:
        if breaker.opened_at is None:
            return "closed"
        if now - breaker.opened_at < self.cooldown_s:
            return "open"
        return "half-open"

    def before(self, family: Family) -> None:
        """Raise ``upstream_unavailable`` when ``family``'s breaker refuses a request."""
        breaker = self._get(family)
        now = self._clock()
        state = self._state(breaker, now)
        if state == "closed":
            return
        if state == "half-open" and not breaker.trial_in_flight:
            breaker.trial_in_flight = True
            return
        opened = breaker.opened_at or now
        retry = max(0.0, self.cooldown_s - (now - opened))
        raise ToolError(
            "upstream_unavailable",
            f"RGIS {family} requests are paused after {breaker.failures} consecutive "
            "failures upstream.",
            details={"family": family, "retryAfterSeconds": round(retry, 1)},
            hint="Retry after the pause; rgis://reference/endpoint-status shows breaker state.",
        )

    def record(self, family: Family, status: int, error: str | None = None) -> None:
        """Record the outcome of one request (``status`` 0 for a network error)."""
        breaker = self._get(family)
        breaker.trial_in_flight = False
        if is_failure(family, status):
            breaker.failures += 1
            breaker.total_failures += 1
            breaker.last_error = error or (f"HTTP {status}" if status else "network error")
            if breaker.failures >= self.threshold or breaker.opened_at is not None:
                breaker.opened_at = self._clock()
        else:
            breaker.failures = 0
            breaker.opened_at = None

    def release(self, family: Family) -> None:
        """A request that never reached upstream (refused or cancelled) ends a trial."""
        self._get(family).trial_in_flight = False

    def status(self) -> list[BreakerStatus]:
        now = self._clock()
        out: list[BreakerStatus] = []
        for family in sorted(self._breakers):
            breaker = self._breakers[family]
            state = self._state(breaker, now)
            retry = (
                round(max(0.0, self.cooldown_s - (now - breaker.opened_at)), 1)
                if state == "open" and breaker.opened_at is not None
                else None
            )
            out.append(
                BreakerStatus(
                    family=family,
                    state=state,
                    consecutive_failures=breaker.failures,
                    total_failures=breaker.total_failures,
                    retry_after_s=retry,
                    last_error=breaker.last_error,
                )
            )
        return out


__all__ = ["SERVICE_WIDE_520", "BreakerState", "BreakerStatus", "Breakers", "is_failure"]
