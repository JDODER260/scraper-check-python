"""The traffic watcher: finds addresses that behave like programs, from what they ask for, and counts.

* Hidden files: nobody's browser asks for /.env. One request is enough.
* Never keeps a cookie: many page loads in a day, and hardly any of them brings back the cookie the site gave out.

What it finds gets the check for `keep_days` after it was last seen, never a block. Nobody is watched where somebody
signed in in the last `keep_days`, or passed the check in the last `pass_hours` (a program can pay for that).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from . import data
from .networks import Address, name
from .settings import Settings

RULES = data.load("rules")
_HIDDEN = re.compile(RULES["hidden"], re.I)
_MANY, _SPREAD, _MOSTLY = (RULES["watcher"][what] for what in ("many", "spread_seconds", "mostly"))
DAY = 24 * 60 * 60
YEAR = 366
WINDOWS = (60, 3600)

HIDDEN_FILE, NO_COOKIE = "hidden file", "never keeps a cookie"


def is_hidden(path: str, but_not: Any = ()) -> bool:
    return bool(_HIDDEN.search(path)) and not path.lower().startswith(tuple(p.lower() for p in but_not))


def mostly_without(without: int, kept: int, seconds: float) -> bool:
    """Page loads without the cookie and with it, over that long: is it a program?"""
    return without >= _MANY and seconds >= _SPREAD and without >= _MOSTLY * (without + kept)


class Watcher:
    def __init__(self, settings: Settings, store: Any, clock: Callable[[], float] = time.time) -> None:
        self._store, self._clock = store, clock
        self._keep = settings.keep_days * DAY
        self._pass = settings.pass_hours * 3600
        self._limits = dict(zip(WINDOWS, (settings.pages_a_minute, settings.pages_an_hour)))

    # -------------------------------------------------------------- the names things are kept under

    def _day(self, ago: int = 0) -> str:
        return (datetime.fromtimestamp(self._clock(), timezone.utc) - timedelta(days=ago)).strftime("%Y-%m-%d")

    @staticmethod
    def _watched(address: Address) -> str:
        return f"scraper_check:watched:{name(address)}"

    @staticmethod
    def _person(address: Address) -> str:
        return f"scraper_check:person:{name(address)}"

    def _pages(self, who: Any, window: int, ago: int = 0) -> str:
        return f"scraper_check:pages:{window}:{who}:{int(self._clock() // window) - ago}"

    # -------------------------------------------------------------- watched addresses

    def is_watched(self, address: Address) -> bool:
        return self._store.get(self._watched(address)) is not None

    def catch(self, address: Address, reason: str, detail: str = "") -> bool:
        """Watch this address from now on. True if it is watched."""
        person = self._person(address)
        if self._store.get(person) or self._store.get(person + ":passed"):
            return False
        self._remember(address, reason, detail)
        return True

    def _remember(self, address: Address, reason: str = "", detail: str = "") -> None:
        now = int(self._clock())
        try:
            row = json.loads(self._store.get(self._watched(address)) or "{}")
            row["last_seen"]
        except (ValueError, KeyError, TypeError):
            row = {"reason": reason, "detail": detail[:200], "first_seen": now}
        self._store.set(self._watched(address), json.dumps({**row, "last_seen": now}), self._keep)

    def seen_again(self, address: Address) -> None:
        """A watched address came back: its time starts again (written down once an hour at most)."""
        if self._store.add(self._watched(address) + ":seen", "1", 3600):
            self._remember(address)

    def is_a_person(self, address: Address, signed_in: bool = False) -> None:
        """Somebody signed in or passed the check here: not watched any more, and not again for a while."""
        if signed_in:
            self._store.set(self._person(address), "1", self._keep)
        else:           # under a name of its own, so that it never shortens the other
            self._store.set(self._person(address) + ":passed", "1", self._pass)
        self._store.delete(self._watched(address))

    # -------------------------------------------------------------- counting

    def too_many(self, who: Any, target: str) -> bool:
        """Count this page; True once it is over either limit. Only different pages count: some pages reload
        themselves every few seconds, and nobody copies a site by reloading."""
        page = hashlib.sha256(target.encode("utf-8", "replace")).hexdigest()[:16]
        if not self._store.add(f"scraper_check:page:{who}:{page}", "1", 3600):
            return False
        counted = [self._store.incr(self._pages(who, window), window + 5) > most for window, most in self._limits.items()]
        return any(counted)

    def never_keeps_cookies(self, address: Address, has_cookie: bool, route: Optional[str]) -> bool:
        """Count this page load; True once the address is one that never keeps the cookie."""
        base = f"scraper_check:day:{self._day()}:{name(address)}"
        if has_cookie:
            self._store.incr(base + ":kept", DAY)
            return False
        now = self._clock()
        self._store.add(base + ":first", str(int(now)), DAY)
        without = self._store.incr(base + ":without", DAY)
        if without < _MANY:
            return False
        kept, first = int(self._store.get(base + ":kept") or 0), int(self._store.get(base + ":first") or now)
        return mostly_without(without, kept, now - first) and self.catch(
            address, NO_COOKIE, f"{without} visits" + (f", last to {route}" if route else ""))

    def tally(self, what: str) -> None:
        """One more check shown (its reason), or "passed", for the owner's daily totals."""
        self._store.incr(f"scraper_check:tally:{self._day()}:{what}", YEAR * DAY)

    # -------------------------------------------------------------- for the owner

    def totals(self, days: int = 7) -> Dict[str, Dict[str, int]]:
        """{"2026-12-30": {"cloud": 12, "passed": 1, "ok-cloud": 1}, ...}, the newest day first."""
        reasons = list(RULES["why"])
        kinds = [*reasons, "passed", *(f"ok-{reason}" for reason in reasons)]
        out = {}
        for ago in range(days):
            day = self._day(ago)
            row = {what: int(self._store.get(f"scraper_check:tally:{day}:{what}") or 0) for what in kinds}
            out[day] = {what: n for what, n in row.items() if n}
        return out

    def kept_about(self, address: Address) -> Dict[str, str]:
        """Everything kept about somebody, for when they ask. Not which pages were opened: that is only kept as
        fingerprints, for an hour."""
        found = {key: self._store.get(key) for key in self._names(address)}
        return {key: value for key, value in found.items() if value is not None}

    def forget_about(self, address: Address) -> None:
        for key in self._names(address):
            self._store.delete(key)

    def _names(self, address: Address) -> List[str]:
        days = [f"scraper_check:day:{self._day(ago)}:{name(address)}" for ago in (0, 1)]
        return [self._watched(address), self._watched(address) + ":seen", self._person(address), self._person(address) + ":passed",
                *(f"{day}:{what}" for day in days for what in ("first", "kept", "without")),
                *(self._pages(address, window, ago) for window in WINDOWS for ago in (0, 1))]
