"""The packed file the address lists are kept in. Every language's version reads and writes the same one.

ADDRLST1, the length of the head (4 bytes, little-endian), the head (JSON), and then for each group in GROUPS, for
IPv4 (4 bytes a number) and for IPv6 (8 bytes: the /64), all first addresses and then all last ones.
"""
from __future__ import annotations

import contextlib
import json
import os
import struct
import sys
import threading
import time
from array import array
from pathlib import Path
from typing import Any, BinaryIO, Dict, Mapping, Optional, Tuple, Union

from . import data
from .networks import Spans

GROUPS = tuple(data.load("networks")["groups"])     # read by position: never in another order
MAGIC = b"ADDRLST1"
BIGGEST_HEAD = 1024 * 1024
_CODES = {4: "I", 6: "Q"}

Ranges = Dict[str, Tuple["array[int]", "array[int]"]]       # {"cloud.4": (firsts, lasts), ...}
PathLike = Union[str, "os.PathLike[str]"]


def _little_endian(numbers: "array[int]") -> "array[int]":
    if sys.byteorder != "little":
        numbers = array(numbers.typecode, numbers)
        numbers.byteswap()
    return numbers


def save(path: PathLike, groups: Mapping[str, Spans], sources: Optional[Mapping[str, int]] = None,
         built: Optional[float] = None) -> None:
    """Write {"cloud": {4: spans, 6: spans}, ...}: beside the old file, then swapped in, so never half a file."""
    counts, body = {}, []
    for group in GROUPS:
        for version, code in _CODES.items():
            rows = (groups.get(group) or {}).get(version) or []
            counts[f"{group}.{version}"] = len(rows)
            for side in (0, 1):
                body.append(_little_endian(array(code, [row[side] for row in rows])).tobytes())
    head = json.dumps({"built": int(built or time.time()), "sources": dict(sources or {}), "counts": counts}).encode()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}.part")
    try:
        with part.open("wb") as f:
            f.write(MAGIC + struct.pack("<I", len(head)) + head)
            f.writelines(body)
        part.replace(path)
    finally:
        with contextlib.suppress(OSError):
            part.unlink()


def _head(f: BinaryIO) -> Dict[str, Any]:
    if f.read(len(MAGIC)) != MAGIC:
        raise ValueError("not an address list")
    size = f.read(4)
    if len(size) != 4 or struct.unpack("<I", size)[0] > BIGGEST_HEAD:
        raise ValueError("not an address list")
    head = json.loads(f.read(struct.unpack("<I", size)[0]))
    if not isinstance(head, dict) or not isinstance(head.get("built"), int) or not isinstance(head.get("counts"), dict):
        raise ValueError("not an address list")
    return head


def built(path: PathLike) -> int:
    """When a file's lists were made; 0 if there is no good file there."""
    try:
        with Path(path).open("rb") as f:
            return _head(f)["built"]
    except (OSError, ValueError, RecursionError):
        return 0


def read(path: PathLike) -> Tuple[Ranges, Dict[str, Any]]:
    """The ranges, and the head. A short or odd file is a ValueError."""
    found = {}
    with Path(path).open("rb") as f:
        head = _head(f)
        counts = [(f"{group}.{version}", code) for group in GROUPS for version, code in _CODES.items()]
        sizes = {key: head["counts"].get(key, 0) for key, _ in counts}
        if any(type(n) is not int or n < 0 for n in sizes.values()):
            raise ValueError("odd counts")
        # Before anything is read: a wrong count must not ask for gigabytes. More than that is a newer version's group.
        if os.fstat(f.fileno()).st_size - f.tell() < sum(2 * sizes[key] * array(code).itemsize for key, code in counts):
            raise ValueError("half a file")
        for key, code in counts:
            sides = []
            for _ in (0, 1):
                numbers = array(code)
                numbers.frombytes(f.read(sizes[key] * numbers.itemsize))
                if len(numbers) != sizes[key]:
                    raise ValueError("half a file")
                sides.append(_little_endian(numbers))
            found[key] = (sides[0], sides[1])
    return found, head
