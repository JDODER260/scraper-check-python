"""Downloading the lists: by `scraper-check update-lists`, or by the site itself (`auto_update`)."""
from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import listsfile, sources
from .names import URL as NAMES_URL
from .names import Names
from .networks import Spans, joined
from .settings import Settings

log = logging.getLogger("scraper_check_core")

BIGGEST = 80 * 1024 * 1024      # no list is near this
TIMEOUT = 60
TRY_AGAIN = 6 * 60 * 60         # seconds before a failed update by the site itself is tried again
CUT_OFF = 30 * 60               # one that never finished, because the site was restarted in the middle

Say = Callable[[str], Any]


class Refused(Exception):
    """The new lists aren't good enough to use. The old file is kept."""


# ------------------------------------------------------------------ one download

class _OnlyHttps(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not newurl.lower().startswith("https://"):
            raise ValueError("sent on to an address that isn't https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str) -> str:
    """A list, over https (or a file of the site's own). Anything else is a ValueError."""
    if url.startswith("https://"):
        opener = urllib.request.build_opener(_OnlyHttps)
    elif url.startswith("file://"):
        opener = urllib.request.build_opener()
    else:
        raise ValueError("only https:// and file:// addresses")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; address list update)"})
    with opener.open(request, timeout=TIMEOUT) as answer:
        whole = answer.read(BIGGEST + 1)
    if len(whole) > BIGGEST:
        raise ValueError("far too big")
    return whole.decode("utf-8", "replace")


# ------------------------------------------------------------------ all of them

def update(settings: Settings, names: Names, *, fetch: Callable[[str], str] = fetch,
           say: Say = lambda text: None, warn: Say = log.warning) -> Dict[str, int]:
    """Download every list and save the file. How many addresses or networks each list had.

    One list being down is only reported, unless it is a needed one. A pile that came back far too small or too wide
    is Refused, and the old file kept.
    """
    if not settings.lists_file:
        raise Refused("lists_file isn't set, so there is nowhere to save the lists.")
    if settings.update_names:
        try:
            names.save(fetch(NAMES_URL))
            say("Newest names: saved")
        except Exception as e:  # noqa: BLE001 - the ones we have are fine
            warn(f"Newest names: skipped ({e})")
    wanted = sources.wanted(settings.lists_on, settings.lists_off, settings.extra_lists, settings.home_countries)
    rows: Dict[str, Dict[int, List[List[int]]]] = {group: {4: [], 6: []} for group in listsfile.GROUPS}
    counted: Dict[str, int] = {}
    last: Tuple[Optional[str], str] = (None, "")
    for name, source in sorted(wanted.items(), key=lambda item: item[1].url):       # one download for two lists
        try:
            if last[0] != source.url:
                last = (None, "")           # let go of the old one first: some are large
                last = (source.url, fetch(source.url))
            spans = sources.read(source.format, last[1], settings.home_countries, names)
        except Exception as e:  # noqa: BLE001 - one list down shouldn't lose the others
            if source.needed:
                raise Refused(f"{name}: {e} (needed; the old file is kept)") from e
            warn(f"{name}: skipped ({e})")
            continue
        counted[name] = sum(len(part) for part in spans.values())
        for version, part in spans.items():
            rows[source.group][version] += part
    groups = {group: {version: joined(part) for version, part in both.items()} for group, both in rows.items()}
    refuse_odd(groups, settings.home_countries)
    listsfile.save(settings.lists_file, groups, counted)
    for name in wanted:
        if name in counted:
            say(f"{name}: {counted[name]:,}")
    return counted


def refuse_odd(groups: Dict[str, Spans], home_countries: Any) -> None:
    """Half a list of a country would send half its people to the check, and so on: refuse those."""
    def size(group: str) -> int:
        return sum(last - first + 1 for first, last in groups[group][4])

    wrong = []
    if home_countries:
        usa = "US" in {code.upper() for code in home_countries}     # the one whose size is known here
        if not size("home") or usa and (size("home") < 1_200_000_000 or len(groups["home"][6]) < 10_000):
            wrong.append("home countries")
    if len(groups["cloud"][4]) < 1000:
        wrong.append("cloud")
    if not groups["search"][4]:
        wrong.append("search")
    # Gone wrong the other way: nobody's list covers a quarter of the internet.
    wrong += [group for group in ("cloud", "scrapers", "vpn") if size(group) > 1_100_000_000]
    # Let through without a look, so these must stay small.
    wrong += [group for group in ("search", "monitors") if size(group) > 20_000_000]
    if wrong:
        raise Refused("Came back wrong, the old file is kept: " + ", ".join(wrong))


# ------------------------------------------------------------------ by the site itself

def _our_turn(lock: Path) -> bool:
    """One worker at a time, and after a failure not again for a while."""
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            about = lock.stat()
            if time.time() - about.st_mtime > (TRY_AGAIN if about.st_size else CUT_OFF):
                lock.unlink()
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except OSError:
        return False


def in_background(settings: Settings, work: Callable[[], Any]) -> Optional[threading.Thread]:
    """Do the work beside the site's own, if the lists are missing or old and it was asked for."""
    if not (settings.auto_update and settings.enabled and settings.lists_file):
        return None
    if time.time() - listsfile.built(settings.lists_file) < settings.update_days * 86400:
        return None
    lock = Path(settings.lists_file).with_suffix(".updating")
    if not _our_turn(lock):
        return None

    def run() -> None:
        try:
            work()
            lock.unlink()
            log.info("scraper-check: new address lists")
        except Exception as e:      # noqa: BLE001 - tried again in TRY_AGAIN; the old lists still work
            log.warning("scraper-check: the address lists were not updated: %s", e)
            with contextlib.suppress(OSError):
                lock.write_text("failed", encoding="ascii")

    thread = threading.Thread(target=run, name="scraper-check-lists", daemon=True)
    thread.start()
    return thread
