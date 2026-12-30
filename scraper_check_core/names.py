"""Names: of scrapers, of hosting and VPN companies, and of the AI crawlers for robots.txt.

They are in data/names.json. With `update_names` the weekly update also downloads the newest ones from
django-scraper-check's page on GitHub. What comes from there is treated as a stranger's: plain names only, never
patterns, not too many, and none that a real browser, a search engine or a link preview has.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from functools import cache
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Pattern

from . import data

URL = "https://raw.githubusercontent.com/JDODER260/django-scraper-check/main/scraper_check/data/names.json"
KINDS = ("scrapers", "hosting", "vpn", "not_hosting", "robots")
RECHECK = 600       # seconds between looks for newer downloaded names

_RULES = data.load("rules")
_PLAIN = re.compile(_RULES["plain_name"])
_HOST_IN_IT = re.compile(_RULES["host_in_it"], re.I)

NameLists = Dict[str, List[str]]


def checked(found: Any) -> NameLists:
    """The names, or a ValueError saying what is wrong with them."""
    if not isinstance(found, dict) or not all(isinstance(found.get(kind), list) for kind in KINDS):
        raise ValueError("not a list of names")
    for kind in KINDS:
        if len(found[kind]) > _RULES["most_names"]:
            raise ValueError(f"too many names in {kind}")
        for name in found[kind]:
            if not isinstance(name, str) or not _PLAIN.fullmatch(name):
                raise ValueError(f"not a plain name in {kind}: {str(name)[:60]!r}")
    for name in found["scrapers"]:
        if len(name) < 5 or any(name.lower() in agent.lower() for agent in _RULES["innocent"]):
            raise ValueError(f"{name!r} would match people's browsers or a search engine")
    for name in (*found["hosting"], *found["vpn"]):
        if any(name.lower() in home or home in name.lower() for home in _RULES["home_companies"]):
            raise ValueError(f"{name!r} would match people's home connections")
    return {kind: list(found[kind]) for kind in KINDS}


def any_of(names: Iterable[str]) -> Optional[Pattern[str]]:
    """A pattern that finds any of these pieces of text, or None for no names."""
    pieces = [re.escape(name) for name in names if name]
    return re.compile("|".join(pieces), re.I) if pieces else None


class Names:
    """The names that came along, or newer downloaded ones kept beside the lists file."""

    def __init__(self, downloaded: Optional[Path] = None) -> None:
        self._downloaded = downloaded
        self._lock = threading.Lock()
        self._changed: Optional[float] = None
        self._looked = float("-inf")
        self._use(checked(data.load("names")))

    def _use(self, names: NameLists) -> None:
        # One object swapped in at once: another thread sees the old names or the new ones, never a mix.
        self._now = (names, any_of(names["scrapers"]))

    def _current(self) -> Any:
        if self._downloaded and time.monotonic() - self._looked > RECHECK:
            with self._lock:
                if time.monotonic() - self._looked > RECHECK:
                    self._look()
        return self._now

    def _look(self) -> None:
        assert self._downloaded is not None     # noqa: S101 - _current asked
        try:
            changed = self._downloaded.stat().st_mtime
            if changed != self._changed:
                self._use(checked(json.loads(self._downloaded.read_text(encoding="utf-8"))))
                self._changed = changed
        except (OSError, ValueError, RecursionError):
            pass                # none yet, or a bad one: what we have is better
        self._looked = time.monotonic()

    def current(self) -> NameLists:
        return self._current()[0]

    def is_scraper(self, agent: str) -> bool:
        pattern = self._current()[1]
        return bool(pattern and pattern.search(agent))

    def save(self, text: str) -> None:
        """Keep a downloaded names.json, if there is nothing wrong with it."""
        if self._downloaded is None:
            raise ValueError("there is nowhere to keep them")
        names = checked(json.loads(text))
        part = self._downloaded.with_suffix(f".{os.getpid()}.names-part")
        part.write_text(json.dumps(names), encoding="utf-8")
        part.replace(self._downloaded)
        self._looked = float("-inf")

    def company(self, kind: str) -> Callable[[str], bool]:
        """A function that says whether the owner of a network, as the routing tables name it, is a "hosting" or a
        "vpn" company."""
        def words(names: Iterable[str]) -> Pattern[str]:
            return re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(n) for n in names) + r")(?![a-z0-9])", re.I)

        found = self.current()
        yes, no = words(found[kind]), words(found["not_hosting"])
        also = _HOST_IN_IT if kind == "hosting" else None

        @cache        # lives as long as one update: a company has many networks
        def matches(owner: str) -> bool:
            plain = re.sub(r"[-_,]", " ", owner)
            return bool(yes.search(plain) or (also and also.search(plain))) and not no.search(plain)

        return matches
