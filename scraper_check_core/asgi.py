"""For any ASGI site: app = ScraperCheckASGI(app, ScraperCheck(...)). Only page loads are looked at: WebSockets, and
whatever an answer streams, go past untouched."""
from __future__ import annotations

from typing import Any

from .core import ScraperCheck
from .request import Answer, Request, target_of


def request_from(scope: Any, receive: Any = None, native: Any = None) -> Request:
    async def body(most: int) -> bytes:
        got = b""
        while len(got) < most:
            message = await receive()
            if message["type"] != "http.request":       # they left
                break
            got += message.get("body", b"")
            if not message.get("more_body"):
                break
        return got

    prefix, path = scope.get("root_path", "").rstrip("/"), scope["path"]
    if prefix and not (path + "/").startswith(prefix + "/"):        # servers from before ASGI 3's note on root_path
        path = prefix + path
    return Request(method=scope["method"], target=target_of(path, scope.get("query_string", b"").decode("latin-1")),
                   https=scope.get("scheme") == "https", remote=(scope.get("client") or ("",))[0] or "",
                   headers=[(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]], prefix=prefix, body=body,
                   native=scope if native is None else native)


async def send_answer(answer: Answer, send: Any) -> None:
    headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in answer.headers]
    await send({"type": "http.response.start", "status": answer.status, "headers": headers})
    await send({"type": "http.response.body", "body": answer.body})


class ScraperCheckASGI:
    def __init__(self, app: Any, check: ScraperCheck) -> None:
        self.app, self.scraper_check = app, check

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        answer = await self.scraper_check.acheck(request_from(scope, receive)) if scope["type"] == "http" else None
        if answer is None:
            await self.app(scope, receive, send)
        else:
            await send_answer(answer, send)
