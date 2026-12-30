"""Where things are counted and remembered: in this process's memory, or in Redis, shared by all of them.

A store of your own is any object with these five. They may be called from many threads at once.

    add(key, value, seconds) -> bool    only if the key isn't there; whether it was put there
    incr(key, seconds) -> int           one more; a new key starts at 1 and lives that long
    get(key) -> str or None
    set(key, value, seconds)
    delete(key)

Keys and values are text. A store that raises stops nobody: the visitor is let through.
"""
from __future__ import annotations

import inspect
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Optional, Tuple

log = logging.getLogger("scraper_check_core")

METHODS = ("add", "incr", "get", "set", "delete")
A_DAY = 24 * 60 * 60
REST = 5            # seconds a store that failed is left alone


def problem_with(store: Any) -> Optional[str]:
    missing = [name for name in METHODS if not callable(getattr(store, name, None))]
    if missing:
        return f"it has no {' and no '.join(missing)}."
    if any(inspect.iscoroutinefunction(getattr(store, name)) for name in METHODS):
        return "its methods must be ordinary ones, not async. They are called from a thread, so they hold nobody up."
    return None


class _Shelf:
    """Entries that live about as long as each other. The one unused for longest goes when it is full."""

    def __init__(self, most: int) -> None:
        self.most = most
        self.held: "OrderedDict[str, Tuple[str, float]]" = OrderedDict()
        self.swept = 0.0

    def get(self, key: str, now: float) -> Optional[Tuple[str, float]]:
        found = self.held.get(key)
        if found is None:
            return None
        if found[1] <= now:
            del self.held[key]
            return None
        self.held.move_to_end(key)
        return found

    def put(self, key: str, value: str, until: float, now: float) -> None:
        if now - self.swept >= 60 or now < self.swept:
            self.swept = now
            for old in [k for k, (_, ends) in self.held.items() if ends <= now]:
                del self.held[old]
        self.held[key] = (value, until)
        self.held.move_to_end(key)
        while len(self.held) > self.most:
            self.held.popitem(last=False)


class MemoryStore:
    """In this process's memory. Every worker process counts for itself, so with three workers the limits are about
    three times as high, and a restart forgets everything.

    It never holds more than `most` pages and page counts, and `most` watched addresses and people: apart, so that a
    flood of visitors can't push the watched addresses out.
    """

    def __init__(self, most: int = 100_000, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._short, self._long = _Shelf(most), _Shelf(most)

    def _find(self, key: str, now: float) -> Tuple[Optional[_Shelf], Optional[Tuple[str, float]]]:
        for shelf in (self._short, self._long):
            found = shelf.get(key, now)
            if found:
                return shelf, found
        return None, None

    def _put(self, key: str, value: str, seconds: float, now: float) -> None:
        shelf, other = (self._short, self._long) if seconds < A_DAY else (self._long, self._short)
        other.held.pop(key, None)
        shelf.put(key, value, now + seconds, now)

    def add(self, key: str, value: str, seconds: float) -> bool:
        with self._lock:
            now = self._clock()
            if self._find(key, now)[1]:
                return False
            self._put(key, value, seconds, now)
            return True

    def incr(self, key: str, seconds: float) -> int:
        with self._lock:
            now = self._clock()
            shelf, found = self._find(key, now)
            if shelf is None or found is None:
                self._put(key, "1", seconds, now)
                return 1
            n = int(found[0]) + 1
            shelf.held[key] = (str(n), found[1])
            return n

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            found = self._find(key, self._clock())[1]
            return found[0] if found else None

    def set(self, key: str, value: str, seconds: float) -> None:
        with self._lock:
            self._put(key, value, seconds, self._clock())

    def delete(self, key: str) -> None:
        with self._lock:
            for shelf in (self._short, self._long):
                shelf.held.pop(key, None)

    def __len__(self) -> int:
        return len(self._short.held) + len(self._long.held)


class RedisStore:
    """In Redis (or Valkey), with your own client: RedisStore(redis.Redis(host="...", socket_timeout=1)).

    Give the client short timeouts, because a visitor waits for it. With an async framework too it is the ordinary
    client, not redis.asyncio: it is only used from a thread of its own.
    """

    def __init__(self, client: Any) -> None:
        if inspect.iscoroutinefunction(getattr(client, "execute_command", None)):
            raise ValueError("RedisStore takes the ordinary client, redis.Redis, not the one from redis.asyncio.")
        self._client = client

    @classmethod
    def from_url(cls, url: str) -> "RedisStore":
        import redis

        return cls(redis.Redis.from_url(url, socket_timeout=1, socket_connect_timeout=1))

    def add(self, key: str, value: str, seconds: float) -> bool:
        return bool(self._client.set(key, value, nx=True, ex=max(1, int(seconds))))

    def incr(self, key: str, seconds: float) -> int:
        # Both in one go, so that a counter can never be left without an end.
        with self._client.pipeline(transaction=True) as together:
            together.set(key, 0, nx=True, ex=max(1, int(seconds)))
            together.incr(key)
            return int(together.execute()[1])

    def get(self, key: str) -> Optional[str]:
        found = self._client.get(key)
        return found.decode("utf-8", "replace") if isinstance(found, bytes) else found

    def set(self, key: str, value: str, seconds: float) -> None:
        self._client.set(key, value, ex=max(1, int(seconds)))

    def delete(self, key: str) -> None:
        self._client.delete(key)


class StoreDown(Exception):
    """The store failed a moment ago."""


class Guarded:
    """A store that is left alone for a few seconds after it failed, so that visitors don't all wait for it in turn."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self._until = float("-inf")

    def _do(self, method: str, *args: Any) -> Any:
        if time.monotonic() < self._until:
            raise StoreDown
        try:
            return getattr(self.store, method)(*args)
        except Exception as e:      # noqa: BLE001 - whatever a store of somebody's own raises
            self._until = time.monotonic() + REST
            log.error("scraper-check: the store failed (%s), so nobody is asked for a moment", type(e).__name__)
            raise StoreDown from e

    def add(self, key: str, value: str, seconds: float) -> bool:
        return bool(self._do("add", key, value, seconds))

    def incr(self, key: str, seconds: float) -> int:
        return int(self._do("incr", key, seconds))

    def get(self, key: str) -> Optional[str]:
        return self._do("get", key)

    def set(self, key: str, value: str, seconds: float) -> None:
        self._do("set", key, value, seconds)

    def delete(self, key: str) -> None:
        self._do("delete", key)
