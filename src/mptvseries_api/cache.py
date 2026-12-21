"""TTL caches: in-process, with an optional on-disk layer.

The v4 API is rate limited and MP-TVSeries hammers the same handful of endpoints
(series/{id}/all/{lang} for every series in a library), so caching is not an optimisation
here — it is what keeps the upstream key alive.  Two layers:

  * `TTLCache` — process-local, single-flight protected.
  * disk mirror for composite payloads (the zipped per-series bundles) so a proxy restart
    does not re-fetch an entire library.
"""

from __future__ import annotations

import asyncio
import json
import logging
import pickle
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("mptvseries_api.cache")


@dataclass(slots=True)
class _Entry:
    value: Any
    expires_at: float
    size_hint: int = 0


@dataclass(slots=True)
class TTLCache:
    """Async-safe TTL cache with per-key single-flight de-duplication."""

    max_entries: int = 4096
    _data: dict[str, _Entry] = field(default_factory=dict, repr=False)
    _flights: dict[str, asyncio.Future] = field(default_factory=dict, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def get(self, key: str) -> Any | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        if entry.expires_at <= time.time():
            self._data.pop(key, None)
            return None
        return entry.value

    def set(self, key: str, value: Any, ttl: float) -> None:
        if ttl <= 0:
            return
        now = time.time()
        self._data[key] = _Entry(value=value, expires_at=now + ttl, size_hint=_size(value))
        if len(self._data) > self.max_entries:
            self._evict(now)

    async def get_or_call(self, key: str, ttl: float, factory: Callable[[], Awaitable[Any]]) -> Any:
        """Return the cached value, or run `factory` exactly once for this key."""
        cached = self.get(key)
        if cached is not None:
            return cached

        async with self._lock:
            # Re-check: another task may have populated it while we waited.
            cached = self.get(key)
            if cached is not None:
                return cached
            flight = self._flights.get(key)
            if flight is not None:
                waiter = asyncio.create_task(_await_flight(flight))
            else:
                flight = asyncio.ensure_future(_run_flight(factory))
                self._flights[key] = flight
                waiter = asyncio.create_task(_await_flight(flight))

        try:
            value = await waiter
        finally:
            if self._flights.get(key) is flight and flight.done():
                self._flights.pop(key, None)

        if isinstance(value, _Failed):
            # Re-raise the factory's own exception. A cache layer that substitutes its own error type
            # for upstream's destroys exactly the information every caller branches on: `app.py` maps
            # V4Error to a legacy XML `<Error>` document with the right status code, and search.py /
            # updates.py degrade to an empty-but-valid document on V4Error. A bare RuntimeError matched
            # none of those, so a 502 upstream came out as a FastAPI 500 with no XML at all.
            raise value.cause
        self.set(key, value, ttl)
        return value

    def invalidate_prefix(self, prefix: str) -> int:
        doomed = [k for k in self._data if k.startswith(prefix)]
        for key in doomed:
            self._data.pop(key, None)
        return len(doomed)

    def stats(self) -> dict[str, Any]:
        now = time.time()
        live = [e for e in self._data.values() if e.expires_at > now]
        return {
            "entries": len(self._data),
            "live": len(live),
            "bytes": sum(e.size_hint for e in live),
            "in_flight": len(self._flights),
        }

    def _evict(self, now: float) -> None:
        for key in [k for k, e in self._data.items() if e.expires_at <= now]:
            self._data.pop(key, None)
        if len(self._data) <= self.max_entries:
            return
        # Oldest-expiry-first eviction: keeps the hot, long-lived records (languages, token).
        ordered = sorted(self._data.items(), key=lambda kv: kv[1].expires_at)
        for key, _ in ordered[: len(self._data) - self.max_entries]:
            self._data.pop(key, None)


@dataclass(slots=True)
class _Failed:
    """A failed flight, carrying the exception it failed with.

    A sentinel object is not enough: the type of the failure *is* the answer. `V4NotFound` and `V4Error`
    produce different XML and different status codes downstream, and a shared placeholder cannot survive
    that translation. The exception is stored rather than raised inside the flight so that every waiter
    gets its own copy of the same failure instead of one task consuming it.
    """

    cause: BaseException


async def _run_flight(factory: Callable[[], Awaitable[Any]]) -> Any:
    try:
        return await factory()
    except Exception as exc:
        # Callers must see the error, but peers waiting on the same key get the same one, and nothing
        # partial/None ever reaches the cache.
        return _Failed(exc)


async def _await_flight(flight: asyncio.Future) -> Any:
    """Await a shared flight without cancelling it if this particular waiter goes away.

    Returns the raw result, including a `_Failed` marker: the decision about what to raise belongs to
    `get_or_call`, which is the only caller, so failure handling lives in exactly one place.
    """
    return await asyncio.shield(flight)


def _size(value: Any) -> int:
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, str):
        return len(value)
    try:
        return len(json.dumps(value))
    except TypeError:
        return 0


class DiskCache:
    """Tiny pickle-backed mirror for composite payloads (zip bundles)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._started = False

    def _ensure(self) -> None:
        if not self._started:
            self.root.mkdir(parents=True, exist_ok=True)
            self._started = True

    def _path(self, key: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
        return self.root / f"{safe[:180]}.pkl"

    def get(self, key: str, ttl: float) -> Any | None:
        path = self._path(key)
        if not path.exists():
            return None
        if ttl > 0 and path.stat().st_mtime + ttl < time.time():
            path.unlink(missing_ok=True)
            return None
        try:
            with path.open("rb") as handle:
                return pickle.load(handle)
        except Exception as exc:  # corrupt/foreign pickle — treat as a miss, never raise.
            log.debug("disk cache read failed for %s: %s", key, exc)
            return None

    def set(self, key: str, value: Any) -> None:
        self._ensure()
        try:
            with self._path(key).open("wb") as handle:
                pickle.dump(value, handle, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception as exc:
            log.debug("disk cache write failed for %s: %s", key, exc)
