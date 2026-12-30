"""Asking the check's provider whether it was passed."""
from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from typing import Any, Dict

from . import data
from .settings import Settings

log = logging.getLogger("scraper_check_core")
TIMEOUT = 5


def about(settings: Settings) -> Dict[str, Any]:
    """script, css_class, field, verify_url and hosts of the provider in the settings."""
    return data.load("providers")[settings.provider]


def ask(url: str, fields: Dict[str, str]) -> Any:
    sent = urllib.parse.urlencode(fields).encode()
    with urllib.request.urlopen(url, sent, timeout=TIMEOUT) as answer:      # noqa: S310 - fixed https addresses
        return json.loads(answer.read(64 * 1024))


def verify(settings: Settings, token: str, ask: Any = ask) -> bool:
    """True if the provider says so, or can't be asked: a person must always be able to go on.

    The visitor's address isn't sent along. None of them needs it.
    """
    if not token or len(token) > 8192:
        return False
    try:
        answer = ask(about(settings)["verify_url"], {"secret": settings.secret_key, "response": token})
        passed, errors = answer.get("success") is True, answer.get("error-codes") or []
    except Exception as e:      # noqa: BLE001 - down, slow, or an answer that makes no sense
        log.warning("scraper-check: %s could not check a visitor (%s); letting them through", settings.provider, type(e).__name__)
        return True
    if not passed and any("secret" in str(code) for code in errors):
        log.error("scraper-check: secret_key is wrong, so everybody who answers the check gets through")
        return True
    return passed
