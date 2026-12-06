"""Response cache: in-memory TTL with single-flight and stale-if-error, plus a disk layer.

Families and TTLs follow ``cache.ttl_s`` (DESIGN.md section 5):

* Concurrent misses on one key perform a single fetch.
* An expired entry is served (reported as ``stale``) for up to
  ``cache.stale_if_error_s`` when its refresh fails, including when the family's
  circuit breaker is open.
* A disk layer (on stdio by default, ``~/.cache/rgis-mcp``; over http only when
  ``cache.disk_dir`` is set) keeps JSON values across restarts, so a restarted server
  does not refetch the folder tree or a 28-second ``services.json``. Rendered maps
  (bytes) stay in memory only, and so does any value over ``cache.disk_max_entry_kb``.
  A periodic sweep removes crash leftovers and entries too old to serve even stale,
  then evicts the least recently used down to 90% of ``cache.disk_max_mb``. The D13
  index copy is exempt from both limits.

GSToRE sends no useful cache validators, so freshness is TTL-only.

Adapted from ``idss-mesa/ameriflux-mcp`` ``ameriflux/cache.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import os
import re
import tempfile
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import urlencode

import structlog

from rgis_mcp.config import CacheConfig

T = TypeVar("T")

CacheFamily = Literal[
    "folders",
    "gazetteer",
    "search",
    "records",
    "metadata",
    "features",
    "maps",
    "downloads_head",
    "index",
]
CacheHit = Literal["hit", "miss", "stale", "disk", "bypass"]

FAMILY_CAPS: dict[str, int] = {
    "folders": 8,
    "gazetteer": 256,
    "search": 256,
    "records": 256,
    "metadata": 128,
    "features": 64,
    "maps": 32,
    "downloads_head": 256,
    "index": 4,
}
#: Families never written to disk (rendered PNG bytes are not JSON).
MEMORY_ONLY: frozenset[str] = frozenset({"maps"})
#: Version of the disk record envelope. Bumping it drops every family, the D13 index
#: included (a ~21-request re-crawl): bump :data:`FAMILY_SCHEMA` instead when only one
#: family's stored value changes shape.
DISK_FORMAT = 1
#: Per-family version of the stored value (a record without ``schema`` counts as 1,
#: which keeps v0.1 caches valid).
FAMILY_SCHEMA: dict[str, int] = dict.fromkeys(FAMILY_CAPS, 1)
#: Never pruned for age or size, and exempt from the per-entry size limit (D13 index).
KEEP_FAMILIES: frozenset[str] = frozenset({"index"})
#: Temp files older than this are leftovers of a crash.
TMP_MAX_AGE_S = 3600.0
#: Past the size cap, evict down to this fraction of it.
PRUNE_LOW_WATER = 0.9
DEFAULT_MAX_ENTRY_BYTES = 4096 * 1024
_FILE_RE = re.compile(r"^[0-9a-f]{32}\.json$")
_TMP_RE = re.compile(r"^\.tmp-[A-Za-z0-9_]{1,64}\.json$")
#: Every record this cache writes starts with these bytes (``format`` is the first key).
_RECORD_HEAD = b'{"format":'

log = structlog.get_logger("rgis_mcp.cache")


@dataclass
class _Entry:
    value: Any
    expires_at: float
    stored_at: float


@dataclass
class CacheStats:
    entries: int
    hits: int
    misses: int
    stale_served: int
    disk_hits: int
    #: The response disk layer (``None`` when off, or when only the D13 index uses the
    #: directory because the response cache is disabled). Never shown to clients.
    disk_dir: str | None
    families: dict[str, int] = field(default_factory=dict)
    #: Age in seconds of the oldest in-memory entry per family.
    oldest_age_s: dict[str, float] = field(default_factory=dict)
    #: Files and bytes on disk at the last sweep (``None`` before one).
    disk_files: int | None = None
    disk_bytes: int | None = None
    #: The disk size cap (``None`` without a disk layer).
    disk_max_bytes: int | None = None
    #: Wall time (epoch seconds) of the last sweep.
    disk_pruned_at: float | None = None


@dataclass
class DiskUsage:
    files: int
    bytes: int


@dataclass
class PruneReport:
    expired: int
    tmp: int
    evicted: int
    #: What is left after the sweep.
    files: int
    bytes: int


def cache_key(method: str, url: str, params: Mapping[str, Any] | None = None) -> str:
    """Canonical key: method, URL without query, sorted params."""
    items = sorted((k, str(v)) for k, v in (params or {}).items() if v is not None)
    return f"{method.upper()} {url}?{urlencode(items)}"


class DiskCache:
    """JSON files under ``<dir>/<family>/<sha256[:32]>.json`` with wall-clock expiry.

    * Only directories named in :data:`FAMILY_CAPS` are ever read, swept or cleared,
      and only files whose name and first bytes are this cache's own (:meth:`_ours`):
      ``disk_dir`` may point at a directory holding other files.
    * A file's mtime means "last used" (set on write and on every read hit, from the
      injected wall clock), which gives :meth:`prune` its least-recently-used order.
    * Values larger than ``max_entry_bytes`` are never written (they stay in memory);
      the D13 index (:data:`KEEP_FAMILIES`) is exempt from that limit and from pruning.
    * A corrupt record (truncated, too deeply nested, wrong shape, older format) is a
      miss and is deleted; a record from a *newer* format or family schema is a miss
      but is left alone, so processes of two versions can share one directory.
    """

    def __init__(
        self,
        directory: Path,
        *,
        wall_clock: Callable[[], float] = time.time,
        max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
    ) -> None:
        self.directory = directory
        self._wall = wall_clock
        self.max_entry_bytes = max_entry_bytes

    def _path(self, family: str, key: str) -> Path:
        return self.directory / family / f"{_digest(key)}.json"

    def _ensure_dir(self, family: str) -> Path:
        """Create the root and the family directory private (0700); never chmod existing ones."""
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        target = self.directory / family
        target.mkdir(mode=0o700, exist_ok=True)
        return target

    def _touch(self, path: Path) -> None:
        now = self._wall()
        with contextlib.suppress(OSError):
            os.utime(path, (now, now))

    def read(
        self, family: str, key: str, *, accept: Callable[[Any], bool] | None = None
    ) -> tuple[Any, float, float] | None:
        """``(value, expires_at, stored_at)`` or ``None`` (missing, unreadable, other key).

        ``accept`` re-checks the value's shape (the drift check a fresh fetch gets); a
        value it rejects is deleted.
        """
        path = self._path(family, key)
        try:
            size = path.stat().st_size
        except OSError:
            return None
        if size > self.max_entry_bytes and family not in KEEP_FAMILIES:
            return None
        try:
            record = json.loads(path.read_bytes())
        except OSError:
            return None
        except (ValueError, RecursionError):
            # Truncated, not UTF-8, or nested deeper than the parser's stack.
            _unlink(path)
            return None
        if not isinstance(record, dict):
            _unlink(path)
            return None
        fmt = record.get("format")
        schema = record.get("schema", 1)
        current = FAMILY_SCHEMA.get(family, 1)
        if not isinstance(fmt, int) or not isinstance(schema, int):
            _unlink(path)
            return None
        if fmt > DISK_FORMAT or schema > current:
            return None  # written by a newer rgis-mcp: leave it for that process
        wall = self._wall()
        expires_at = _epoch(record.get("expiresAt"), wall)
        stored_at = wall if "storedAt" not in record else _epoch(record["storedAt"], wall)
        if (
            fmt != DISK_FORMAT
            or schema != current
            or expires_at is None
            or stored_at is None
            or "value" not in record
        ):
            # A 400-digit integer or 1e999 (inf) would raise OverflowError or be served
            # forever: a corrupt time is a miss, and the file goes.
            _unlink(path)
            return None
        if record.get("key") != key:
            return None
        value = record["value"]
        if accept is not None and not accept(value):
            _unlink(path)
            return None
        self._touch(path)
        return value, expires_at, stored_at

    def write(self, family: str, key: str, value: Any, ttl_s: float) -> None:
        if family in MEMORY_ONLY:
            return
        path = self._path(family, key)
        now = self._wall()
        record = {
            "format": DISK_FORMAT,
            "schema": FAMILY_SCHEMA.get(family, 1),
            "key": key,
            "storedAt": now,
            "expiresAt": now + ttl_s,
            "value": value,
        }
        tmp: str | None = None
        try:
            data = json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if len(data) > self.max_entry_bytes and family not in KEEP_FAMILIES:
                log.debug("cache.disk_skip_large", family=family, size=len(data))
                # An older copy must not come back after a restart.
                _unlink(path)
                return
            folder = self._ensure_dir(family)
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".json")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
            tmp = None
            self._touch(path)
        except (OSError, TypeError, ValueError, RecursionError) as exc:
            # A read-only or full disk, or a value that is not JSON, never fails a tool call.
            log.warning("cache.disk_write_failed", family=family, error=type(exc).__name__)
            if tmp is not None:
                _unlink(Path(tmp))

    # ------------------------------------------------------------------ housekeeping

    def _files(self, families: Iterable[str]) -> Iterator[tuple[str, Path, os.stat_result]]:
        """This cache's own files (and temp files) in the named family directories."""
        for family in families:
            if family not in FAMILY_CAPS:
                continue
            folder = self.directory / family
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                path = Path(entry.path)
                if _ours(path, info.st_size):
                    yield family, path, info

    def clear(self, family: str | None = None, *, keep: frozenset[str] = frozenset()) -> int:
        """Delete this cache's files (all families, or one); families in ``keep`` stay."""
        families = [family] if family else list(FAMILY_CAPS)
        removed = 0
        for _, path, _info in self._files(f for f in families if f not in keep):
            if _unlink(path):
                removed += 1
        return removed

    def usage(self) -> DiskUsage:
        files = 0
        total = 0
        for _, _path, info in self._files(FAMILY_CAPS):
            files += 1
            total += info.st_size
        return DiskUsage(files=files, bytes=total)

    def prune(
        self,
        *,
        max_bytes: int,
        stale_window_s: float,
        ttl_for: Callable[[str], float],
        index_keys: Iterable[str] | None = None,
    ) -> PruneReport:
        """Sweep: orphaned temp files, entries too old even to serve stale, then the cap.

        ``index_keys``, when given, are the cache keys of the current D13 index copy;
        any other ``index`` file is a leftover and is removed. Index files are never
        removed for age or size. Synchronous: callers run it in a thread.
        """
        now = self._wall()
        keep_index = {_digest(k) for k in index_keys} if index_keys is not None else None
        expired = tmp = evicted = 0
        live: list[tuple[float, int, Path]] = []
        kept_bytes = 0
        kept_files = 0
        for family, path, info in self._files(FAMILY_CAPS):
            age = now - info.st_mtime
            if _TMP_RE.match(path.name):
                if age > TMP_MAX_AGE_S and _unlink(path):
                    tmp += 1
                    continue
            elif family in KEEP_FAMILIES:
                if keep_index is not None and path.stem not in keep_index and _unlink(path):
                    expired += 1
                    continue
            elif age > ttl_for(family) + stale_window_s:
                if _unlink(path):
                    expired += 1
                    continue
            else:
                live.append((info.st_mtime, info.st_size, path))
            kept_files += 1
            kept_bytes += info.st_size
        if kept_bytes > max_bytes:
            target = PRUNE_LOW_WATER * max_bytes
            for _mtime, size, path in sorted(live, key=lambda item: item[0]):
                if kept_bytes <= target:
                    break
                if _unlink(path):
                    evicted += 1
                    kept_files -= 1
                    kept_bytes -= size
        return PruneReport(
            expired=expired, tmp=tmp, evicted=evicted, files=kept_files, bytes=kept_bytes
        )


#: Latest believable record time: ten years past the wall clock (no TTL is that long).
_MAX_AHEAD_S = 10 * 365.25 * 86400


def _epoch(raw: Any, wall: float) -> float | None:
    """A record's ``storedAt``/``expiresAt`` as epoch seconds, or ``None`` if implausible.

    Rejects non-numbers (``bool`` included), integers too large for a float, non-finite
    values and anything outside ``0 .. wall + 10 years``.
    """
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    try:
        value = float(raw)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(value) or not 0 <= value <= wall + _MAX_AHEAD_S:
        return None
    return value


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _unlink(path: Path) -> bool:
    """Remove ``path``; False when it was already gone or cannot be removed."""
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _ours(path: Path, size: int) -> bool:
    """True for a file this cache wrote: a digest or temp name and a record's first bytes.

    A temp file may be empty or partly written (a crash before ``os.replace``).
    """
    name = path.name
    is_tmp = bool(_TMP_RE.match(name))
    if not is_tmp and not _FILE_RE.match(name):
        return False
    if is_tmp and size == 0:
        return True
    try:
        with path.open("rb") as fh:
            head = fh.read(len(_RECORD_HEAD))
    except OSError:
        return False
    return head == _RECORD_HEAD[: len(head)] if is_tmp else head == _RECORD_HEAD


class TTLCache:
    def __init__(
        self,
        cfg: CacheConfig,
        *,
        disk_dir: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._cfg = cfg
        self._clock = clock
        self._wall = wall_clock
        self._sleep = sleep
        #: The disk layer. With the response cache disabled it still exists when a
        #: directory is known, for the D13 index copy only (``get_or_fetch`` and ``put``
        #: never touch it then).
        self.disk = (
            DiskCache(disk_dir, wall_clock=wall_clock, max_entry_bytes=cfg.disk_max_entry_kb * 1024)
            if disk_dir
            else None
        )
        self._data: dict[str, OrderedDict[str, _Entry]] = {f: OrderedDict() for f in FAMILY_CAPS}
        #: Single-flight locks and how many callers hold or await each one. An entry is
        #: dropped only when no caller uses it (``Lock.locked()`` is False while a woken
        #: waiter has not run yet, so it cannot tell).
        self._locks: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}
        self.hits = 0
        self.misses = 0
        self.stale_served = 0
        self.disk_hits = 0
        #: Last sweep's result (files and bytes left) and its wall time.
        self.disk_usage: DiskUsage | None = None
        self.last_prune: float | None = None
        self._maint: asyncio.Task[None] | None = None

    def ttl_for(self, family: CacheFamily) -> float:
        return float(getattr(self._cfg.ttl_s, family))

    def _from_disk(
        self, family: CacheFamily, key: str, accept: Callable[[Any], bool] | None = None
    ) -> tuple[Any, float, float] | None:
        """A disk value, its remaining lifetime in seconds (negative when expired) and age."""
        if self.disk is None or family in MEMORY_ONLY:
            return None
        found = self.disk.read(family, key, accept=accept)
        if found is None:
            return None
        value, expires_at, stored_at = found
        now = self._wall()
        return value, expires_at - now, max(0.0, now - stored_at)

    async def get_or_fetch(
        self,
        family: CacheFamily,
        key: str,
        fetch: Callable[[], Awaitable[T]],
        *,
        ttl_s: float | None = None,
        accept: Callable[[Any], bool] | None = None,
    ) -> tuple[T, CacheHit]:
        """The cached value for ``key``, else ``fetch()``'s (single-flight).

        ``accept`` re-checks a value read from disk (fresh or stale) before it is used;
        memory entries were checked when they were fetched.
        """
        ttl = self.ttl_for(family) if ttl_s is None else float(ttl_s)
        if not self._cfg.enabled or ttl <= 0:
            return await fetch(), "bypass"

        entry = self._data[family].get(key)
        if entry is not None and self._clock() < entry.expires_at:
            self.hits += 1
            self._data[family].move_to_end(key)
            return entry.value, "hit"

        slot = (family, key)
        lock, users = self._locks.get(slot) or (asyncio.Lock(), 0)
        self._locks[slot] = (lock, users + 1)
        try:
            async with lock:
                entry = self._data[family].get(key)
                now = self._clock()
                if entry is not None and now < entry.expires_at:
                    self.hits += 1
                    return entry.value, "hit"
                disk = self._from_disk(family, key, accept)
                if disk is not None and disk[1] > 0:
                    self.disk_hits += 1
                    self._remember(family, key, disk[0], disk[1], age_s=disk[2])
                    return disk[0], "disk"
                self.misses += 1
                try:
                    value = await fetch()
                except Exception:
                    stale = self._stale(family, entry, disk, now)
                    if stale is not None:
                        return stale, "stale"
                    raise
                self.put(family, key, value, ttl_s=ttl)
                return value, "miss"
        finally:
            lock, users = self._locks[slot]
            if users <= 1:
                del self._locks[slot]
            else:
                self._locks[slot] = (lock, users - 1)

    def _stale(
        self,
        family: CacheFamily,
        entry: _Entry | None,
        disk: tuple[Any, float, float] | None,
        now: float,
    ) -> Any:
        window = self._cfg.stale_if_error_s
        if entry is not None and now - entry.expires_at <= window:
            age = now - entry.expires_at
            value = entry.value
        elif disk is not None and -disk[1] <= window:
            age = -disk[1]
            value = disk[0]
        else:
            return None
        self.stale_served += 1
        log.warning("cache.stale_served", family=family, expired_s=round(age, 1))
        return value

    def _remember(
        self, family: CacheFamily, key: str, value: Any, ttl_s: float, *, age_s: float = 0.0
    ) -> None:
        bucket = self._data[family]
        now = self._clock()
        bucket[key] = _Entry(value=value, expires_at=now + ttl_s, stored_at=now - age_s)
        bucket.move_to_end(key)
        while len(bucket) > FAMILY_CAPS[family]:
            bucket.popitem(last=False)
        while sum(len(b) for b in self._data.values()) > self._cfg.max_entries:
            max(self._data.values(), key=len).popitem(last=False)

    def put(self, family: CacheFamily, key: str, value: Any, *, ttl_s: float) -> None:
        if not self._cfg.enabled or ttl_s <= 0:
            return
        self._remember(family, key, value, ttl_s)
        if self.disk is not None:
            self.disk.write(family, key, value, ttl_s)

    def invalidate(self, family: CacheFamily | None = None) -> int:
        """Drop memory entries and this cache's disk files (one family, or all)."""
        removed = 0
        for fam in [family] if family else list(self._data):
            removed += len(self._data[fam])
            self._data[fam].clear()
        if self.disk is not None:
            removed += self.disk.clear(family)
        return removed

    # ------------------------------------------------------------------ disk upkeep

    async def maintain(self, *, index_keys: Iterable[str] | None = None) -> PruneReport | None:
        """One disk sweep (in a thread): temp leftovers, expired entries, the size cap."""
        if self.disk is None:
            return None
        cfg = self._cfg
        keys = tuple(index_keys) if index_keys is not None else None
        report = await asyncio.to_thread(
            self.disk.prune,
            max_bytes=cfg.disk_max_mb * 1024 * 1024,
            stale_window_s=float(cfg.stale_if_error_s),
            ttl_for=lambda fam: float(getattr(cfg.ttl_s, fam)),
            index_keys=keys,
        )
        self.disk_usage = DiskUsage(files=report.files, bytes=report.bytes)
        self.last_prune = self._wall()
        log.info(
            "cache.disk_pruned",
            expired=report.expired,
            tmp=report.tmp,
            evicted=report.evicted,
            files=report.files,
            bytes=report.bytes,
        )
        return report

    def start_maintenance(
        self, *, initial_delay_s: float = 30.0, index_keys: Iterable[str] | None = None
    ) -> None:
        """Sweep shortly after start, then every ``cache.disk_prune_interval_s`` (0: once).

        Idempotent; needs a running event loop. Does nothing without a disk layer.
        """
        if self.disk is None or (self._maint is not None and not self._maint.done()):
            return
        keys = tuple(index_keys) if index_keys is not None else None
        self._maint = asyncio.get_running_loop().create_task(
            self._maintenance_loop(initial_delay_s, keys), name="rgis-mcp-cache-prune"
        )

    async def _maintenance_loop(self, initial_delay_s: float, keys: tuple[str, ...] | None) -> None:
        delay = initial_delay_s
        while True:
            await self._sleep(delay)
            try:
                await self.maintain(index_keys=keys)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a sweep never takes the server down
                log.warning("cache.disk_prune_failed", error=type(exc).__name__)
            interval = self._cfg.disk_prune_interval_s
            if interval <= 0:
                return
            delay = float(interval)

    async def stop_maintenance(self) -> None:
        task, self._maint = self._maint, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def stats(self) -> CacheStats:
        now = self._clock()
        families = {name: len(bucket) for name, bucket in self._data.items() if bucket}
        oldest = {
            name: round(now - min(e.stored_at for e in bucket.values()), 1)
            for name, bucket in self._data.items()
            if bucket
        }
        usage = self.disk_usage
        return CacheStats(
            entries=sum(families.values()),
            hits=self.hits,
            misses=self.misses,
            stale_served=self.stale_served,
            disk_hits=self.disk_hits,
            disk_dir=str(self.disk.directory) if self.disk and self._cfg.enabled else None,
            families=families,
            oldest_age_s=oldest,
            disk_files=usage.files if usage else None,
            disk_bytes=usage.bytes if usage else None,
            disk_max_bytes=self._cfg.disk_max_mb * 1024 * 1024 if self.disk else None,
            disk_pruned_at=self.last_prune,
        )


__all__ = [
    "DISK_FORMAT",
    "FAMILY_SCHEMA",
    "KEEP_FAMILIES",
    "MEMORY_ONLY",
    "CacheFamily",
    "CacheHit",
    "CacheStats",
    "DiskCache",
    "DiskUsage",
    "PruneReport",
    "TTLCache",
    "cache_key",
]
