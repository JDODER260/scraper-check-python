"""What goes into the check and what comes out of it. No framework is known here."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple, Union
from urllib.parse import quote, unquote

Headers = List[Tuple[str, str]]


def _joined(headers: Union[Mapping[str, str], Iterable[Tuple[str, str]]]) -> Dict[str, str]:
    """By name in small letters. One that was sent twice is one with a comma, as WSGI has it."""
    out: Dict[str, str] = {}
    for name, value in headers.items() if isinstance(headers, Mapping) else headers:
        key = name.lower()
        out[key] = out[key] + ("; " if key == "cookie" else ", ") + value if key in out else value
    return out


def _cookies(text: str) -> Dict[str, str]:
    """Read one by one, so that an odd cookie of somebody else's doesn't hide the others."""
    out: Dict[str, str] = {}
    for piece in text.split(";"):
        name, equals, value = piece.partition("=")
        if equals:
            out.setdefault(name.strip(), value.strip().strip('"'))
    return out


def target_of(path: str, query: str = "") -> str:
    """An address as it is sent, out of a decoded path and the query as it came."""
    return quote(path, safe="/:;@&=+$,-_.!~*'()") + (f"?{query}" if query else "")


@dataclass
class Request:
    """One visit.

    target      the path and query, percent-encoded as they were sent
    remote      the address of the connection, "" for a socket file
    prefix      where the app is mounted ("/shop"), already part of the target
    route       the framework's pattern for this page ("/item/<id>"), if it is known. Never the page's own address
    body        gives at most that many bytes (or one more) of the form; awaitable for ScraperCheck.acheck
    native      the framework's own request, for your callbacks
    nonce       for a Content-Security-Policy that goes by them
    """

    method: str
    target: str
    https: bool = False
    remote: str = ""
    headers: Any = field(default_factory=dict)
    prefix: str = ""
    route: Optional[str] = None
    body: Callable[[int], Any] = lambda most: b""
    native: Any = None
    nonce: str = ""

    def __post_init__(self) -> None:
        self.headers = _joined(self.headers)
        self.cookies = _cookies(self.headers.get("cookie", ""))
        raw, _, self.query = self.target.partition("?")
        self.path = unquote(raw)

    @property
    def agent(self) -> str:
        return str(self.headers.get("user-agent", ""))


@dataclass
class Answer:
    """What to send instead of the page. `asking` is True when it is the check itself."""

    status: int
    headers: Headers
    body: bytes = b""
    asking: bool = False
