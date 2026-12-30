"""Remembering who passed: a signed cookie. v1.<id>.<until>.<signature>, the same in every language's version."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

COOKIE = "scraper_check_pass"
_SHAPE = re.compile(r"v1\.([0-9a-f]{16})\.([0-9]{1,12})\.([0-9a-f]{64})")


def _signature(secret: str, text: str) -> str:
    key = hashlib.sha256(b"scraper-check pass v1:" + secret.encode()).digest()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def make(secret: str, until: float) -> str:
    text = f"v1.{secrets.token_hex(8)}.{int(until)}"
    return f"{text}.{_signature(secret, text)}"


def read(secret: str, cookie: str, now: float) -> str:
    """What tells this pass from others, or "" for one that is no good or has run out."""
    found = _SHAPE.fullmatch(cookie)
    if not found or not secret:
        return ""
    good = hmac.compare_digest(_signature(secret, cookie.rpartition(".")[0]), found[3])
    return found[1] if good and now < int(found[2]) else ""


def header(value: str, seconds: float, https: bool) -> str:
    return f"{COOKIE}={value}; Path=/; Max-Age={int(seconds)}; HttpOnly; SameSite=Lax" + ("; Secure" if https else "")
