import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from scraper_check_core import Request, ScraperCheck, passes

HERE = Path(__file__).parent
CASES = json.loads((HERE / "conformance.json").read_text(encoding="utf-8"))
LISTS = str(HERE / "test-lists.bin")
HOME, CLOUD, GOOGLE = "8.20.30.40", "3.10.20.30", "66.249.64.5"     # made-up visitors, in test-lists.bin
BROWSER = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9", "Sec-Fetch-Mode": "navigate"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def make(**given):
    check = ScraperCheck(**{"site_key": "site-key", "secret_key": "secret-key", "lists_file": LISTS, "address_header": "X-Real-IP", **given})
    check._ask_provider = lambda url, fields: {"success": fields["response"] == "good"}
    return check


def visit(address=HOME, target="/some-page/", method="GET", https=True, form=None, **headers):
    sent = {**BROWSER, "X-Real-IP": address, **{k.replace("_", "-"): v for k, v in headers.items()}}
    body = b""
    if form is not None:
        body, sent, method = urlencode(form).encode(), {**sent, **FORM}, "POST"
    return Request(method=method, target=target, https=https, remote="127.0.0.1",
                   headers={k: v for k, v in sent.items() if v is not None}, body=lambda most: body[:most])


def header(answer, name):
    return next((value for key, value in answer.headers if key == name), None)


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Case(unittest.TestCase):
    def folder(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        return Path(held.name)


__all__ = ["mock", "passes"]
