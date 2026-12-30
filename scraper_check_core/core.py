"""Who gets the "Are you human?" page, and why.

It never blocks anybody: a person always gets the check, passes it once and goes on. And a check that breaks stops
nobody: whatever goes wrong in here, the visitor gets the page they came for.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import parse_qs, quote

from . import csp, data, names, passes, provider, updating
from . import page as pages
from . import settings as conf
from .lists import Lists
from .networks import Address, Networks, is_local, parse
from .request import Answer, Request
from .store import Guarded, MemoryStore, StoreDown
from .watch import HIDDEN_FILE, Watcher, is_hidden

log = logging.getLogger("scraper_check_core")

RULES = data.load("rules")
WHY: Dict[str, str] = RULES["why"]          # {"cloud": "Rented server", ...}
_NOT_PAGES = tuple(RULES["not_pages"])
_MONITORS = re.compile(RULES["monitors"], re.I)
_PROGRAMS = re.compile(RULES["programs"], re.I)
_HONEST = re.compile(RULES["honest"], re.I)     # bots that say so: link previews, other search engines
_SENDS_FETCH_MODE = re.compile(RULES["sends_fetch_mode"])

BIGGEST_FORM = 64 * 1024
OLD = 30            # days
_CSRF_COOKIES = {"csrftoken", "csrf_token", "xsrf-token", "_csrf", "fastapi-csrf-token"}
_HERE = ("", "localhost", "127.0.0.1", "[::1]", "testserver")


@dataclass
class _Found:
    """What the rules make of a visit, before asking whether somebody is signed in."""

    reason: str = ""
    address: Optional[Address] = None


class ScraperCheck:
    """ScraperCheck(site_key="...", secret_key="...", lists_file="..."): one for a site, made when it starts.

    `check(request)` gives the Answer to send instead of the page, or None for "go on". `acheck` is the same for async
    frameworks: it never holds the event loop up. Every setting is in settings.py.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time, **given: Any) -> None:
        self.settings = s = conf.make(given)
        self._clock = clock
        self._in_memory = s.store is None or isinstance(s.store, MemoryStore)
        self.store = s.store if s.store is not None else MemoryStore(clock=clock)
        self.watcher = Watcher(s, Guarded(self.store), clock)
        self.lists = Lists(s.lists_file, self._if_old)
        self.names = names.Names(Path(s.lists_file).with_name("names.json") if s.lists_file and s.update_names else None)
        self._allowed, self._asked, self._proxies = (Networks(n) for n in (s.allow_ips, s.ask_ips, s.trusted_proxies))
        self._ask_names, self._allow_names = names.any_of(s.ask_names), names.any_of(s.allow_names)
        self._skip = (*_NOT_PAGES, *s.exempt_paths, *s.static_paths)
        self._contact_path = re.split(r"[?#]", s.contact)[0] if s.contact else ""
        self._told: Set[str] = set()
        self._fetch, self._ask_provider = updating.fetch, provider.ask       # to be replaced in tests
        for worry in conf.worries(s):
            log.warning("scraper-check: %s", worry)

    # ------------------------------------------------------------------ the two ways in

    def check(self, request: Request) -> Optional[Answer]:
        try:
            if self._own_page(request):
                return self._human(request, self._form(request, request.body(BIGGEST_FORM + 1)) if request.method == "POST" else {})
            found = self._look(request)
            if not found.reason:
                return None
            signed_in = bool(self._called(self.settings.signed_in, request))
            return self._settle(request, found, signed_in)
        except Exception as e:      # noqa: BLE001 - the site matters more than who is reading it
            return self._broken(request, e)

    async def acheck(self, request: Request) -> Optional[Answer]:
        try:
            if self._own_page(request):
                body = request.body(BIGGEST_FORM + 1) if request.method == "POST" else b""
                form = self._form(request, await body if inspect.isawaitable(body) else body)
                return await self._aside(self._human, request, form)
            slow = not self._in_memory or (self.settings.enabled and self.lists.due())
            found = await self._aside(self._look, request) if slow else self._look(request)
            if not found.reason:
                return None
            signed_in = self.settings.signed_in and self.settings.signed_in(request.native)
            if inspect.isawaitable(signed_in):
                signed_in = await signed_in
            args = (request, found, bool(signed_in))
            return self._settle(*args) if self._in_memory else await self._aside(self._settle, *args)
        except Exception as e:      # noqa: BLE001
            return self._broken(request, e)

    @staticmethod
    async def _aside(work: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.to_thread(work, *args)

    def _broken(self, request: Request, error: Exception) -> Optional[Answer]:
        if not isinstance(error, StoreDown):        # that was logged where it happened
            log.error("scraper-check failed, so this visitor wasn't asked", exc_info=error)
        # The check's own address has no page behind it. Whoever is there wants to go on.
        return self._go_on("/") if self._own_page(request) else None

    def _called(self, callback: Optional[Callable[..., Any]], request: Request, *more: Any) -> Any:
        if callback is None:
            return None
        found = callback(request.native, *more)
        if inspect.iscoroutine(found):
            found.close()
            raise TypeError("an async callback can only be used with an async framework; on_asked and on_passed never are")
        return found

    def _told_of(self, callback: Optional[Callable[..., Any]], request: Request, reason: str) -> None:
        try:
            self._called(callback, request, reason)
        except Exception:       # noqa: BLE001 - whatever the site's own code does
            log.exception("scraper-check: a callback failed")

    # ------------------------------------------------------------------ whose address is it

    def _ours(self, address: Address) -> bool:
        return is_local(address) or address in self._proxies

    def trace(self, request: Request) -> Tuple[Optional[Address], str]:
        """The visitor's real address, or None when it can't be told for sure, and how that was found out.

        `address_header` is read only when the connection comes from this server, a private network or a trusted
        proxy. Every proxy adds an entry on the right, so it is read from there, past our own proxies, to the first
        address that isn't ours: anything further left is only what the visitor typed.

        When that address is Cloudflare's, the visitor is the one Cloudflare names. If it names nobody, nobody is
        judged: that would be judging everybody at once. No address of the connection at all is a server listening on
        a socket file: only this machine's own proxy gets in there.
        """
        header = self.settings.address_header.lower()
        address, how = parse(request.remote), "the connection itself"
        if address is None or self._ours(address):
            for entry in reversed(request.headers.get(header, "").split(",") if header else ()):
                said = parse(_without_port(entry))
                if said is None:
                    break
                address, how = said, self.settings.address_header
                if not self._ours(said):
                    break
        if address is None:
            return None, "no address at all"
        if is_local(address):
            return address, f"{how}: this server or a private network"
        if address in self._proxies:
            return None, "one of trusted_proxies, which didn't say who it is"
        if self.settings.behind_cloudflare and self.lists.is_cloudflare(address):
            edge, address = address, parse(request.headers.get("cf-connecting-ip"))
            if address is None or is_local(address):
                if edge in self._asked:
                    return edge, f"{how}, one of Cloudflare's own in ask_ips"
                return None, "from Cloudflare, which didn't say who it is"
            how = "CF-Connecting-IP, from Cloudflare"
        return address, how

    def visitor(self, request: Request) -> Optional[Address]:
        return self.trace(request)[0]

    def is_https(self, request: Request) -> bool:
        if request.https:
            return True
        said = request.headers.get("x-forwarded-proto", "").rpartition(",")[2].strip().lower()
        remote = parse(request.remote)
        return bool(said == "https" and (remote is None or self._ours(remote)))

    # ------------------------------------------------------------------ the rules

    def is_on(self) -> bool:
        """Switched on, and the check itself can work: it has its keys and its lists."""
        s = self.settings
        return bool(s.enabled and s.site_key and s.secret_key and self.lists.ready())

    def why(self, request: Request, signed_in: bool = False) -> Optional[str]:
        """The reason this visit gets the check (a key of WHY), or None. It counts as a visit."""
        found = self._look(request)
        return found.reason if found.reason and not signed_in else None

    def never_asked(self, request: Request) -> bool:
        """Whether this is something no check may ever stop. For a site that has a check of its own for everybody."""
        try:
            return self._left_alone(request)[0] is not None
        except Exception:       # noqa: BLE001
            log.exception("scraper-check failed")
            return False

    def _skipped(self, path: str) -> bool:
        """Whether this isn't a page somebody opens, or is the one for who can't do the check."""
        return (path.startswith(self._skip) or path == self._contact_path
                or (path.startswith("/sitemap") and path.endswith((".xml", ".xml.gz", ".txt"))))

    def _left_alone(self, request: Request) -> Tuple[Optional[str], Optional[Address]]:
        """Why this is never asked, in words, or None. And the visitor's address, if it was looked at."""
        if request.method not in ("GET", "HEAD"):
            return "not a GET for a page", None
        if self._skipped(request.path):
            return "not a page (exempt_paths, static_paths, robots.txt...)", None
        if self._allow_names and self._allow_names.search(request.agent):
            return "its name is in allow_names", None
        address = self.visitor(request)
        if address is None:
            return "its address can't be told", None
        if is_local(address):
            self._hidden_visitors(request)
        return self.let_through(address, request.agent), address

    def let_through(self, address: Address, agent: str) -> Optional[str]:
        """Why nobody at this address is ever asked, in words, or None."""
        if is_local(address):
            return "this server or a private network"
        if self.lists.inside("search", address):
            return "a search engine's own crawler"
        # By name only while the lists don't have the monitors' addresses.
        if self.lists.inside("monitors", address) or (_MONITORS.search(agent) and not self.lists.has("monitors")):
            return "an uptime monitor"
        if address in self._allowed:
            return "in allow_ips"
        return None

    def on_a_list(self, address: Address, agent: str) -> str:
        """What the names, the lists and the traffic watcher have on somebody, before looking at what they do."""
        if self.names.is_scraper(agent) or (self._ask_names and self._ask_names.search(agent)):
            return "name"
        if address in self._asked:
            return "scraper"
        for reason, group in (("scraper", "scrapers"), ("vpn", "vpn"), ("cloud", "cloud")):
            if self.lists.inside(group, address):
                return reason
        if self.lists.is_cloudflare(address):       # nobody lives there: a program on Cloudflare's own servers
            return "cloud"
        if self.settings.ask_abroad and self.lists.abroad(address):
            return "abroad"
        return "watcher" if self.watcher.is_watched(address) else ""

    def _look(self, request: Request) -> _Found:
        """Cheap things first. The sign-in is asked after this, and only when it matters."""
        if not self.is_on():
            return _Found()
        never, address = self._left_alone(request)
        if never or address is None:
            return _Found()
        passed = passes.read(self.settings.secret_key, request.cookies.get(passes.COOKIE, ""), self._clock())
        if passed:
            # Counted by the pass, not the address: a school behind one address shares no limit, and passing again
            # starts a new count. There is nobody to unwatch, so no address either.
            return _Found("pages" if self.watcher.too_many(f"pass:{passed}", request.target) else "")
        return _Found(self._reason(request, address), address)

    def _reason(self, request: Request, address: Address) -> str:
        agent, s = request.agent, self.settings
        if is_hidden(request.path, s.not_hidden):
            self.watcher.catch(address, HIDDEN_FILE)
            return "watcher"
        if self.watcher.too_many(address, request.target):
            return "pages"
        reason = self.on_a_list(address, agent)
        if reason:
            if reason == "watcher":
                self.watcher.seen_again(address)
            return reason
        if self.is_https(request) and not_a_browser(request):       # browsers send those headers over https only
            return "browser"
        if _HONEST.search(agent):
            return ""
        if s.visitor_cookie and self.watcher.never_keeps_cookies(address, s.visitor_cookie in request.cookies, request.route):
            return "watcher"
        return "direct" if self._straight_there(request) else ""

    def _straight_there(self, request: Request) -> bool:
        """At one of ask_straight_to, from nowhere (typed in, a bookmark, a link in a message) and with no cookie."""
        s = self.settings
        if not s.ask_straight_to or not request.path.startswith(tuple(s.ask_straight_to)):
            return False
        if request.headers.get("referer") or request.headers.get("sec-fetch-site", "none") != "none":
            return False
        if s.visitor_cookie:
            return s.visitor_cookie not in request.cookies
        return not {name.lower() for name in request.cookies} - _CSRF_COOKIES - {passes.COOKIE}

    def _hidden_visitors(self, request: Request) -> None:
        """Every visitor looks like this server: say so, because then nobody is ever asked."""
        host = re.sub(r":\d+$", "", request.headers.get("host", ""))
        if host not in _HERE and not self.settings.address_header and (
                "x-forwarded-for" in request.headers or "x-real-ip" in request.headers) and "header" not in self._told:
            self._told.add("header")
            log.warning("scraper-check: visitors come through a proxy, but address_header isn't set, so nobody is asked anything")

    def _settle(self, request: Request, found: _Found, signed_in: bool) -> Optional[Answer]:
        if signed_in:
            if found.address is not None:
                self.watcher.is_a_person(found.address, signed_in=True)
            return None
        self.watcher.tally(found.reason)
        self._told_of(self.settings.on_asked, request, found.reason)
        if self.settings.only_watch:
            log.info("scraper-check would ask: %s", found.reason)
            return None
        return self._page(request, request.target, why=found.reason)

    # ------------------------------------------------------------------ the check's own page

    def _own_page(self, request: Request) -> bool:
        own = (request.prefix + self.settings.human_path).rstrip("/")
        return request.path in (own, own + "/", own + "/style.css")

    @staticmethod
    def _form(request: Request, body: Union[bytes, str]) -> Dict[str, str]:
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        if len(text) > BIGGEST_FORM or not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
            return {}
        return _first_ones(text)

    def _human(self, request: Request, form: Dict[str, str]) -> Answer:
        """The form posts here, and passing goes on to the page they wanted."""
        if request.path.endswith("/style.css"):
            css = data.text("human.css").encode()
            return self._sent(request, 200, [("Content-Type", "text/css; charset=utf-8"), ("Cache-Control", "public, max-age=86400")], css)
        if request.method not in ("GET", "HEAD", "POST"):
            return self._sent(request, 405, [("Content-Type", "text/plain"), ("Allow", "GET, HEAD, POST")], b"")
        onward = pages.next_path(form.get("next") or _first_ones(request.query).get("next") or "/")
        if not self.is_on():
            return self._go_on(onward)
        if request.method != "POST":
            return self._page(request, onward, status=200)
        why = form.get("why", "")
        why = why if why in WHY else ""
        token = form.get(provider.about(self.settings)["field"], "")
        if not provider.verify(self.settings, token, self._ask_provider):
            return self._page(request, onward, why=why, failed=True)
        hours = self.settings.pass_hours * 3600
        answer = self._go_on(onward)
        answer.headers.append(("Set-Cookie", passes.header(
            passes.make(self.settings.secret_key, self._clock() + hours), hours, self.is_https(request))))
        try:
            self._passed(request, why)
        except Exception as e:      # noqa: BLE001 - they passed, whatever the store does
            self._broken(request, e)
        return answer

    def _passed(self, request: Request, why: str) -> None:
        self._told_of(self.settings.on_passed, request, why)
        address = self.visitor(request)
        if address is not None and not is_local(address):
            self.watcher.is_a_person(address)
        self.watcher.tally("passed")
        if why:
            self.watcher.tally(f"ok-{why}")

    @staticmethod
    def _go_on(where: str) -> Answer:
        location = quote(where, safe="/:;?#[]@!$&'()*+,=%-._~")
        return Answer(303, [("Location", location), ("Content-Type", "text/plain"), ("Cache-Control", "no-store"), ("Content-Length", "0")])

    @staticmethod
    def _sent(request: Request, status: int, headers: List[Tuple[str, str]], body: bytes) -> Answer:
        return Answer(status, [*headers, ("Content-Length", str(len(body)))], b"" if request.method == "HEAD" else body)

    def _page(self, request: Request, onward: str, status: int = 403, why: str = "", failed: bool = False) -> Answer:
        """The check itself. 403 so no search engine or cache keeps it as the page that was asked for."""
        s = self.settings
        action, lang = request.prefix + s.human_path, pages.language(request.headers.get("accept-language", ""))
        page = pages.Page(action=action, style=action.rstrip("/") + "/style.css", next=pages.next_path(onward), why=why, failed=failed,
                          site_key=s.site_key, provider=provider.about(s), contact=pages.contact_link(s.contact), lang=lang,
                          words=pages.WORDS[lang], nonce=request.nonce)
        drawn = (s.template or pages.html)(page)
        body = drawn.encode() if isinstance(drawn, str) else bytes(drawn)
        answer = self._sent(request, status, [("Content-Type", "text/html; charset=utf-8"), *pages.NO_STORE], body)
        answer.asking = True
        return answer

    # ------------------------------------------------------------------ for the owner

    def csp(self, policy: str) -> str:
        """A Content-Security-Policy header with the check's box let in: for the check page only."""
        return csp.header_with_check(policy, self.settings.provider)

    def robots_lines(self, allow: Any = ()) -> List[str]:
        """robots.txt's part for the AI crawlers. `allow` stays open to them."""
        return ["# AI crawlers: please stay out.", *(f"User-agent: {name}" for name in self.names.current()["robots"]),
                *(f"Allow: {path}" for path in allow), "Disallow: /"]

    def update_lists(self, say: updating.Say = lambda text: None, warn: updating.Say = log.warning) -> Dict[str, int]:
        """Download every list now. updating.Refused if they aren't good enough; the old file is kept then."""
        counted = updating.update(self.settings, self.names, fetch=self._fetch, say=say, warn=warn)
        self.lists.look_again()
        return counted

    def _if_old(self) -> None:
        updating.in_background(self.settings, self.update_lists)
        built = self.lists._built
        if built and time.time() - built > OLD * 86400 and "old" not in self._told:
            self._told.add("old")
            log.warning("scraper-check: the address lists are over %s days old. Addresses change hands, so people get asked for "
                        "nothing. Run `scraper-check update-lists` every week, or set auto_update.", OLD)

    def explain(self, text: str, agent: str = "") -> List[Tuple[str, str]]:
        """Would this address be asked, and why? [(what, answer), ...]. It counts nothing."""
        address = parse(text)
        if address is None:
            raise ValueError(f"{text!r} isn't an address.")
        on, never = self.is_on(), self.let_through(address, agent)
        reason = "" if never else self.on_a_list(address, agent)
        answer = "no: the check is off, or has no keys or no lists" if not on else f"never: {never}" if never else (
            f"yes: {WHY[reason]}" if reason else "not for its address or name. What it does can still change that")
        return [("Address", str(address)), ("On the lists as", ", ".join(self.lists.groups_of(address)) or "nothing"), ("Asked", answer)]


def _without_port(text: str) -> str:
    """Some load balancers write 203.0.113.9:51234 or [2001:db8::1]:51234."""
    text = text.strip()
    if text.startswith("["):
        return text[1:].partition("]")[0]
    return text.partition(":")[0] if text.count(":") == 1 else text


def _first_ones(text: str) -> Dict[str, str]:
    try:
        return {name: values[0] for name, values in parse_qs(text, max_num_fields=50).items()}
    except ValueError:
        return {}


def not_a_browser(request: Request) -> bool:
    """A program: no name, a program's name, or a browser's name without what it always sends."""
    agent = request.agent
    if not agent or _PROGRAMS.search(agent):
        return True
    if _HONEST.search(agent) or not agent.startswith("Mozilla/"):
        return False
    if "accept-language" not in request.headers:
        return True
    version = _SENDS_FETCH_MODE.search(agent)
    # Only so many digits: a number thousands long is an error in Python, and an error lets everybody through.
    return bool(version and int(version[1][:6]) >= RULES["sends_fetch_mode_since"] and "sec-fetch-mode" not in request.headers)
