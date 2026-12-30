"""Internet addresses and piles of networks, as sorted ranges of numbers that are looked up by halving."""
from __future__ import annotations

import ipaddress
import re
from bisect import bisect_right
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from . import data

Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]
Spans = Dict[int, List[List[int]]]          # {4: [[first, last], ...], 6: [...]}

_LEADING_ZERO = re.compile(r"(?:^|\.)0\d")      # Python before 3.9.5 took 010.0.0.1 for 10.0.0.1


def parse(text: Any) -> Optional[Address]:
    """The address, or None. An IPv4 one dressed as IPv6 is undressed, and a zone (%eth0) is left out."""
    plain = str(text or "").strip()
    try:
        address = ipaddress.ip_address(plain)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv4Address):
        return None if _LEADING_ZERO.search(plain) else address
    return address.ipv4_mapped or ipaddress.IPv6Address(int(address))


def name(address: Address) -> str:
    """How an address is written down: itself, or for IPv6 its /64 (one home, or one server)."""
    if address.version == 4:
        return str(address)
    return str(ipaddress.ip_network((int(address) >> 64 << 64, 64)))



def joined(rows: Iterable[Sequence[int]]) -> List[List[int]]:
    """Sorted, and with everything that overlaps or touches made one."""
    out: List[List[int]] = []
    for first, last in sorted((row[0], row[1]) for row in rows):
        if out and first <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], last)
        else:
            out.append([first, last])
    return out


def spans(networks: Iterable[Any], *, whole: bool = False) -> Spans:
    """Addresses and networks as joined ranges. What isn't one is left out.

    IPv6 is kept as the numbers of its /64 networks, unless `whole`.
    """
    found: Dict[int, List[Tuple[int, int]]] = {4: [], 6: []}
    for text in networks:
        try:
            net = ipaddress.ip_network(str(text or "").strip(), strict=False)
        except ValueError:
            continue
        down = 64 if net.version == 6 and not whole else 0
        found[net.version].append((int(net.network_address) >> down, int(net.broadcast_address) >> down))
    return {version: joined(rows) for version, rows in found.items()}


def within(firsts: Sequence[int], lasts: Sequence[int], number: int) -> bool:
    i = bisect_right(firsts, number) - 1
    return i >= 0 and number <= lasts[i]


class Networks:
    """A fixed pile of networks: `address in Networks(["10.0.0.0/8", "2001:db8::1"])`."""

    def __init__(self, networks: Iterable[Any], *, whole: bool = False) -> None:
        self._down = 0 if whole else 64
        self._sides = {version: ([row[0] for row in rows], [row[1] for row in rows])
                       for version, rows in spans(networks, whole=whole).items()}

    def __contains__(self, address: Address) -> bool:
        number = int(address) >> self._down if address.version == 6 else int(address)
        return within(*self._sides[address.version], number)


# Python's own is_private changed its mind several times, so the ranges come along.
_LOCAL = Networks(data.load("networks")["local"], whole=True)
_NOT_LOCAL = Networks(data.load("networks")["local_except"], whole=True)


def is_local(address: Address) -> bool:
    """This computer or a private network: the proxy beside the site, a health check, tests."""
    return address in _LOCAL and address not in _NOT_LOCAL
