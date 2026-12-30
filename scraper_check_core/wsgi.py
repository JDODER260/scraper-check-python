"""For any WSGI site: application = ScraperCheckWSGI(application, ScraperCheck(...))"""
from __future__ import annotations

from http import HTTPStatus
from typing import Any, Callable, Iterable

from .core import ScraperCheck
from .request import Answer, Request, target_of


def request_from(environ: Any, native: Any = None) -> Request:
    def text(name: str) -> str:         # WSGI has the bytes of an address dressed as latin-1
        return str(environ.get(name, "")).encode("latin-1", "replace").decode("utf-8", "replace")

    def body(most: int) -> bytes:
        try:
            sent = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            return b""
        return environ["wsgi.input"].read(min(max(sent, 0), most))

    headers = {name[5:].replace("_", "-"): value for name, value in environ.items() if name.startswith("HTTP_")}
    headers["content-type"] = environ.get("CONTENT_TYPE", "")
    prefix = text("SCRIPT_NAME").rstrip("/")
    target = target_of(prefix + (text("PATH_INFO") or "/"), environ.get("QUERY_STRING", ""))
    return Request(method=environ.get("REQUEST_METHOD", "GET"), target=target,
                   https=environ.get("wsgi.url_scheme") == "https", remote=environ.get("REMOTE_ADDR", ""), headers=headers, prefix=prefix,
                   body=body, native=environ if native is None else native)


def send(answer: Answer, start_response: Callable[..., Any]) -> Iterable[bytes]:
    start_response(f"{answer.status} {HTTPStatus(answer.status).phrase}", answer.headers)
    return [answer.body]


class ScraperCheckWSGI:
    def __init__(self, app: Any, check: ScraperCheck) -> None:
        self.app, self.scraper_check = app, check

    def __call__(self, environ: Any, start_response: Any) -> Any:
        answer = self.scraper_check.check(request_from(environ))
        return self.app(environ, start_response) if answer is None else send(answer, start_response)
