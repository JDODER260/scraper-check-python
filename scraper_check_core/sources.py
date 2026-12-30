"""Where the address lists come from, and how to read them.

This package contains no lists: your server downloads them from the people who make them. The addresses and terms are
in data/sources.json. The ones that are off have terms you must read yourself first; name them in `lists_on`.
"""
from __future__ import annotations

import csv
import io
import json
import re
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Sequence, Tuple

from . import data
from .listsfile import GROUPS
from .networks import Spans, joined, spans

if TYPE_CHECKING:
    from .names import Names

YOUR_OWN = ("lines", "prefixes")        # the formats `extra_lists` may have


class Source(NamedTuple):
    group: str
    url: str
    format: str = "lines"
    terms: str = "Your own"
    terms_url: str = ""
    on: bool = True
    needed: bool = False


SOURCES: Dict[str, Source] = {name: Source(**about) for name, about in data.load("sources").items()}


# ------------------------------------------------------------------ reading them

def _lines(text: str) -> List[str]:
    """One address or network a line; a CSV's first column; more after a ; # or , is left out."""
    found = (re.split(r"[;#,\s]", line.strip(), maxsplit=1)[0] for line in text.splitlines())
    return [a for a in found if a[:1].isdigit() or ":" in a]


def _prefixes(text: str) -> List[Any]:
    """Google's way of writing it, which nearly everybody copied."""
    return [p.get("ipv4Prefix") or p.get("ipv6Prefix") for p in json.loads(text)["prefixes"]]


def _aws(text: str) -> List[Any]:
    found = json.loads(text)
    return [p["ip_prefix"] for p in found["prefixes"]] + [p["ipv6_prefix"] for p in found["ipv6_prefixes"]]


def _oracle(text: str) -> List[Any]:
    return [c["cidr"] for region in json.loads(text)["regions"] for c in region["cidrs"]]


def _numbers(text: str) -> Iterator[Tuple[int, int, int, List[str]]]:
    """Rows of ip-location-db's files: 4 or 6, first and last address as numbers (IPv6: of the /64), and the rest."""
    for row in csv.reader(io.StringIO(text)):
        if len(row) > 2:
            first, last = int(row[0]), int(row[1])
            if not 0 <= first <= last < 1 << 128:
                raise ValueError("an address that can't be")
            down = 64 if last >> 32 else 0
            yield 6 if down else 4, first >> down, last >> down, row[2:]


def _spans(rows: Iterable[Tuple[int, int, int]]) -> Spans:
    found: Dict[int, List[Tuple[int, int]]] = {4: [], 6: []}
    for version, first, last in rows:
        found[version].append((first, last))
    return {version: joined(part) for version, part in found.items()}


_PLAIN_FORMATS = {"lines": _lines, "prefixes": _prefixes, "aws": _aws, "oracle": _oracle}


def read(format_: str, text: str, home_countries: Sequence[str], names: "Names") -> Spans:
    """A downloaded list as joined ranges."""
    if format_ in _PLAIN_FORMATS:
        return spans(_PLAIN_FORMATS[format_](text))
    if format_ == "home":
        codes = {code.upper() for code in home_countries}
        return _spans((v, a, b) for v, a, b, rest in _numbers(text) if rest[0] in codes)
    matches = names.company(format_)
    return _spans((v, a, b) for v, a, b, rest in _numbers(text) if matches(rest[-1]))


# ------------------------------------------------------------------ which ones

def problems(lists_on: Iterable[str], lists_off: Iterable[str], extra: Mapping[str, Any]) -> List[str]:
    """What is wrong with `lists_on`, `lists_off` and `extra_lists`, in words."""
    found = [f"There is no list called {name!r}." for name in (*lists_on, *lists_off) if name not in SOURCES]
    found += [f"{name!r} can't be left out: the check needs it." for name in lists_off
              if name in SOURCES and SOURCES[name].needed]
    for name, about in extra.items():
        if not isinstance(about, dict) or not {"group", "url"} <= set(about) <= {"group", "url", "format"}:
            found.append(f"{name!r} needs a group and a url (and may have a format).")
        elif about["group"] not in GROUPS or about["group"] == "home":
            found.append(f"{name!r}: there is no group {about['group']!r}.")
        elif not str(about["url"]).startswith(("https://", "file://")):
            found.append(f"{name!r}: only https:// and file:// addresses.")
        elif about.get("format", "lines") not in YOUR_OWN:
            found.append(f"{name!r}: the format is one of {', '.join(YOUR_OWN)}.")
    return found


def wanted(lists_on: Sequence[str], lists_off: Sequence[str], extra: Mapping[str, Any],
           home_countries: Sequence[str]) -> Dict[str, Source]:
    """The lists a site uses, by name."""
    found = {name: source for name, source in SOURCES.items()
             if (source.on or name in lists_on) and (source.needed or name not in lists_off)
             and (source.group != "home" or home_countries)}
    found.update((name, Source(**about)) for name, about in extra.items())
    return found
