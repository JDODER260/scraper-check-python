"""Every setting, with what it is when you leave it out, and what can be wrong with one."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Union

from . import data, sources
from .networks import spans
from .store import RedisStore, problem_with

PATHS = ("exempt_paths", "static_paths", "not_hidden", "ask_straight_to")
NETWORKS = ("allow_ips", "ask_ips", "trusted_proxies")
FROM_ENVIRONMENT = {"site_key": "SCRAPER_CHECK_SITE_KEY", "secret_key": "SCRAPER_CHECK_SECRET_KEY"}

_HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^`|~-]+")     # no underscore: that is how WSGI writes one


class SettingsError(ValueError):
    """A setting that can't be right. Its text names every one there is, one a line."""


def _nothing() -> Any:
    return field(default_factory=list)


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    # Who draws the check: "turnstile", "hcaptcha" or "recaptcha". The two keys come from them.
    # Without both keys, nobody is ever asked. Left out: SCRAPER_CHECK_SITE_KEY and SCRAPER_CHECK_SECRET_KEY
    # in the environment.
    provider: str = "turnstile"
    site_key: str = ""
    secret_key: str = field(default="", repr=False)
    # Where the address lists are saved. Without that file, nobody is ever asked.
    lists_file: Union[str, "os.PathLike[str]"] = ""
    # True = a running site downloads new lists by itself once they are update_days old.
    # Leave it False if `scraper-check update-lists` runs from cron or the like.
    auto_update: bool = False
    update_days: float = 7
    # True = also download the newest names of scrapers from django-scraper-check's page on GitHub.
    update_names: bool = False
    # Lists (by the names in data/sources.json) to leave out, or to add from the ones that are off.
    lists_off: Sequence[str] = _nothing()
    lists_on: Sequence[str] = _nothing()
    # Lists of your own: {"The office VPN": {"group": "vpn", "url": "https://..."}}
    extra_lists: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    # The header your own proxy writes the visitor's address in: "X-Real-IP", or "X-Forwarded-For", which is read
    # from the right. Empty when there is no proxy.
    address_header: str = ""
    # Proxies of yours with public addresses (a load balancer, a CDN). Private ones needn't be here.
    trusted_proxies: Sequence[str] = _nothing()
    # False = Cloudflare isn't in front of this site, so whoever comes from there is a program on its servers, and the
    # header it names visitors in (CF-Connecting-IP) is made up.
    behind_cloudflare: bool = True
    # True = count and log who would be asked, but show the check to nobody.
    only_watch: bool = False
    # True = also ask everybody from outside home_countries. Update the lists after changing those.
    ask_abroad: bool = False
    home_countries: Sequence[str] = field(default_factory=lambda: ["US"])
    # Addresses or networks: never asked (your own server's, the office's), and always asked.
    allow_ips: Sequence[str] = _nothing()
    ask_ips: Sequence[str] = _nothing()
    # Parts of a browser's name (User-Agent): always asked, and never asked. Anybody can type a name, so a name in
    # allow_names is a way in for whoever reads your settings.
    ask_names: Sequence[str] = _nothing()
    allow_names: Sequence[str] = _nothing()
    # Beginnings of addresses that aren't pages: an API, webhooks, downloads. Never asked.
    exempt_paths: Sequence[str] = _nothing()
    # The same, for the folders your files (pictures, scripts, styles) are in.
    static_paths: Sequence[str] = _nothing()
    # Beginnings of addresses that are never taken for hidden files, like "/wp-login.php" on a WordPress site.
    not_hidden: Sequence[str] = _nothing()
    # A cookie EVERY visitor gets on their first page, if your site has one: who never keeps it is a program.
    visitor_cookie: str = ""
    # Beginnings of addresses where a visitor with no cookie and no page before it is asked at once. It can ask real
    # people who open a link from an email or a message.
    ask_straight_to: Sequence[str] = _nothing()
    # Different pages one visitor may open before being asked (again).
    pages_a_minute: int = 60
    pages_an_hour: int = 600
    pass_hours: float = 12
    # Days an address the traffic watcher caught is kept after it was last seen.
    keep_days: float = 30
    # For who can't do the check: an email address, a phone number, or a page ("/contact/", never asked).
    contact: str = ""
    # The check's own address. The middleware answers it itself.
    human_path: str = "/are-you-human/"
    # Where things are counted. None = in this process's memory; "redis://..." or RedisStore(client) = shared by all.
    store: Any = None
    # Called with the framework's request: True for people who are never asked.
    signed_in: Optional[Callable[[Any], Any]] = None
    # Called with the framework's request and the reason, when somebody is asked and when somebody passed.
    on_asked: Optional[Callable[[Any, str], Any]] = None
    on_passed: Optional[Callable[[Any, str], Any]] = None
    # Called with a page.Page, gives the HTML: your own page in place of the built-in one.
    template: Optional[Callable[[Any], Union[str, bytes]]] = None


DEFAULTS: Dict[str, Any] = {name: getattr(Settings(), name) for name in (f.name for f in fields(Settings))}


def make(given: Mapping[str, Any]) -> Settings:
    """Settings from a dictionary, or a SettingsError that names everything that is wrong."""
    given = dict(given)
    for name, variable in FROM_ENVIRONMENT.items():
        given.setdefault(name, os.environ.get(variable, ""))
    if isinstance(given.get("store"), str):
        given["store"] = _named_store(given["store"])
    wrong = list(_problems(given))
    if wrong:
        raise SettingsError("\n".join(wrong))
    return Settings(**given)


def from_file(path: Union[str, "os.PathLike[str]"]) -> Dict[str, Any]:
    """The settings in a JSON file: ScraperCheck(**from_file("scraper-check.json")).

    A relative `lists_file` in it is beside that file, wherever the program was started.
    """
    path = Path(path)
    found = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(found, dict):
        raise SettingsError(f"{path.name} holds one {{...}} with settings in it.")
    if isinstance(found.get("lists_file"), str) and found["lists_file"]:
        found["lists_file"] = str(path.resolve().parent / found["lists_file"])
    return found


def _named_store(text: str) -> Any:
    if text in ("", "memory"):
        return None
    if not text.startswith(("redis://", "rediss://", "unix://")):
        raise SettingsError('store is "memory", "redis://...", or an object with add, incr, get, set and delete.')
    try:
        return RedisStore.from_url(text)
    except ImportError:
        raise SettingsError('store: Redis needs one more package: pip install "scraper-check[redis]"') from None
    except ValueError as e:
        raise SettingsError(f"store: {e}") from None


def _wrong_type(name: str, value: Any) -> Optional[str]:
    usual = DEFAULTS[name]
    if name == "lists_file":
        return None if isinstance(value, (str, os.PathLike)) else f"{name} is the path of a file."
    if usual is None:
        return None if value is None or name == "store" or callable(value) else f"{name} is a function."
    if isinstance(usual, bool):
        return None if isinstance(value, bool) else f"{name} is True or False, not {value!r}."
    if isinstance(usual, (int, float)):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < float("inf")
        return None if ok else f"{name} is a number above 0, not {value!r}."
    if isinstance(usual, str):
        if name == "secret_key":        # its value belongs in no log
            return None if isinstance(value, str) else f"{name} is text."
        return None if isinstance(value, str) else f"{name} is text, not {value!r}."
    if isinstance(usual, dict):
        return None if isinstance(value, Mapping) else f"{name} is a dictionary, not {value!r}."
    if not isinstance(value, (list, tuple, set, frozenset)):
        return f"{name} is a list: [{value!r}]."
    odd = [one for one in value if not isinstance(one, str)]
    return f"{name}: {odd[0]!r} isn't text." if odd else None


def _problems(given: Mapping[str, Any]) -> Iterator[str]:
    for name in given:
        if name not in DEFAULTS:
            also = str(name).lower()
            yield f"There is no setting called {name!r}." + (f" It is called {also!r}." if also in DEFAULTS else "")
    wrong = [said for said in (_wrong_type(name, value) for name, value in given.items() if name in DEFAULTS) if said]
    if wrong:           # the rest would only trip over them
        yield from wrong
        return
    said = {**DEFAULTS, **given}
    if said["provider"] not in data.load("providers"):
        yield f"provider is one of {', '.join(data.load('providers'))}."
    for name in PATHS:
        for path in said[name]:
            if not path.startswith("/"):
                yield f"{name}: {path!r} doesn't start with a /."
    for name in NETWORKS:
        for text in said[name]:
            if not any(spans([text]).values()):
                yield f"{name}: {text!r} isn't an address or a network."
    for text in sources.problems(said["lists_on"], said["lists_off"], said["extra_lists"]):
        yield f"The lists: {text}"
    path = said["human_path"]
    if not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+/?", path):
        yield f"human_path is a path of its own on this site, like {DEFAULTS['human_path']!r}, not {path!r}."
    header = said["address_header"]
    if header and (not _HEADER.fullmatch(header) or header.upper().startswith("HTTP-")):
        plain = re.sub(r"^HTTP_", "", header.upper()).replace("_", "-").title()
        yield f"address_header is the header as it is sent: {plain!r}."
    if said["store"] is not None:
        odd = problem_with(said["store"])
        if odd:
            yield f"store: {odd}"


def worries(settings: Settings) -> List[str]:
    """What isn't wrong, but means that nobody is asked, or not what you'd think."""
    from .page import contact_link

    found = []
    if settings.contact and not contact_link(settings.contact):
        found.append("contact is an email address, a phone number, or a page: '/contact/' or 'https://...'. It isn't shown now.")
    for name in ("exempt_paths", "static_paths"):
        if "/" in getattr(settings, name):
            found.append(f"{name} has '/' in it, which every address begins with, so nobody is ever asked. "
                         "To switch the check off, set enabled to False.")
    if settings.ask_abroad and not settings.home_countries:
        found.append("ask_abroad is on without any home_countries, so nobody is asked for being abroad.")
    if settings.enabled and settings.only_watch:
        found.append("only_watch is on: it counts who would be asked, and asks nobody.")
    if settings.enabled and not (settings.site_key and settings.secret_key):
        found.append("site_key and secret_key aren't both set, so nobody is asked anything.")
    elif settings.enabled and not settings.lists_file:
        found.append("lists_file isn't set, so nobody is asked anything.")
    return found
