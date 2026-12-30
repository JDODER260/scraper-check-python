"""The address lists a running site goes by: read when first needed, and again when the file is newer."""
from __future__ import annotations

import contextlib
import threading
import time
from typing import Any, Callable, List, Optional

from . import data, listsfile
from .networks import Address, Networks, within

RECHECK = 600       # seconds between looks for a newer file
RECHECK_NONE = 15   # the same while there is no file at all

_CLOUDFLARE = Networks(data.load("networks")["cloudflare"])     # its edge, for when a file has none


class Lists:
    def __init__(self, path: Any, when_looked: Callable[[], Any] = lambda: None) -> None:
        self._path = path
        self._when_looked = when_looked
        self._lock = threading.Lock()
        self._ranges: listsfile.Ranges = {}
        self._built = 0
        self._looked = float("-inf")

    def due(self) -> bool:
        """Whether the next question reads the file."""
        return time.monotonic() - self._looked >= (RECHECK if self._ranges else RECHECK_NONE)

    def look_again(self) -> None:
        """Look for a newer file at the next question. What there is stays in use until then."""
        self._looked = float("-inf")

    def _now(self) -> listsfile.Ranges:
        if self.due():
            with self._lock:
                if self.due():
                    self._read()
                    self._looked = time.monotonic()
                    self._when_looked()
        return self._ranges

    def _read(self) -> None:
        made = listsfile.built(self._path) if self._path else 0
        if made and made != self._built:
            with contextlib.suppress(OSError, ValueError):      # a bad new file: what we have is better
                self._ranges, self._built = listsfile.read(self._path)[0], made

    def has(self, group: str) -> bool:
        ranges = self._now()
        return any(len(ranges[key][0]) for key in (f"{group}.4", f"{group}.6") if key in ranges)

    def ready(self) -> bool:
        """Without lists Google's crawler can't be told from somebody using its name, so then nobody is asked."""
        return self.has("search")

    def age(self) -> Optional[float]:
        """Days since the lists in use were made, or None without any."""
        return (time.time() - self._built) / 86400 if self.ready() else None

    def inside(self, group: str, address: Address) -> bool:
        ranges = self._now().get(f"{group}.{address.version}")
        number = int(address) >> 64 if address.version == 6 else int(address)
        return ranges is not None and within(ranges[0], ranges[1], number)

    def groups_of(self, address: Address) -> List[str]:
        return [group for group in listsfile.GROUPS if self.inside(group, address)]

    def is_cloudflare(self, address: Address) -> bool:
        return address in _CLOUDFLARE or self.inside("cloudflare", address)

    def abroad(self, address: Address) -> bool:
        """Outside home_countries. False too when it can't be told."""
        ranges = self._now().get(f"home.{address.version}")
        return bool(ranges and len(ranges[0])) and not self.inside("home", address)


