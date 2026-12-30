"""The "Are you human?" page itself: its words, its links and its HTML."""
from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from typing import Any, Dict, Optional

from . import data

WORDS: Dict[str, Dict[str, str]] = data.load("words")
_NEXT = re.compile(r"/(?![/\\])[^\\\x00-\x1f\x7f]*")

NO_STORE = [("X-Robots-Tag", "noindex, nofollow"),
            ("Cache-Control", "max-age=0, no-cache, no-store, must-revalidate, private"),
            ("Vary", "Accept-Language, Cookie")]


def next_path(text: str) -> str:
    """Where to go on to: a path on this site, or "/". Never another site."""
    return text if _NEXT.fullmatch(text) else "/"


def language(accept: str) -> str:
    """The best of our languages for an Accept-Language header."""
    ours = {tag.lower(): tag for tag in WORDS}
    ours["pt"] = "pt-BR"
    best, how_much = "en", 0.0
    for piece in accept[:1000].split(","):
        tag, _, rest = piece.strip().lower().partition(";")
        q = re.fullmatch(r"\s*q\s*=\s*([01](?:\.\d{0,3})?)\s*", rest) if rest else None
        if rest and not q:
            continue
        worth = float(q[1]) if q else 1.0
        found = ours.get(tag) or ours.get(tag.split("-")[0])
        if found and worth > how_much:
            best, how_much = found, worth
    return best


def contact_link(said: Any) -> Optional[Dict[str, str]]:
    """`contact` as {"href", "text"}, or None. The text is empty for a page: the page has words for that."""
    said = str(said or "").strip()
    if re.fullmatch(r"/(?!/)\S*|https?://\S+", said):
        return {"href": said, "text": ""}
    plain = re.sub(r"^(mailto|tel):", "", said)
    if re.fullmatch(r"[^@\s/:?]+@[^@\s/:?]+", plain):
        return {"href": f"mailto:{plain}", "text": plain}
    if re.fullmatch(r"\+?[\d\s().-]{5,}", plain):
        return {"href": "tel:" + re.sub(r"[^\d+]", "", plain), "text": plain}
    return None


@dataclass
class Page:
    """Everything the page needs. Nothing in it is escaped yet: a template of your own must do that."""

    action: str                 # where the form posts to
    style: str                  # the address of the style sheet
    next: str
    why: str
    failed: bool                # they tried, and it didn't work
    site_key: str
    provider: Dict[str, Any]    # script, css_class, field
    contact: Optional[Dict[str, str]]
    lang: str
    words: Dict[str, str]
    nonce: str = ""


def html(page: Page) -> str:
    w = {name: escape(text) for name, text in page.words.items()}
    nonce = f' nonce="{escape(page.nonce)}"' if page.nonce else ""
    failed = f'\n  <p class="error" role="alert">{w["failed"]}</p>' if page.failed else ""
    contact = ""
    if page.contact:
        text = escape(page.contact["text"]) or w["contact"]
        contact = f'\n  <p>{w["cant"]} <a href="{escape(page.contact["href"])}">{text}</a></p>'
    return f"""<!doctype html>
<html lang="{escape(page.lang)}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{w["title"]}</title>
  <link rel="stylesheet" href="{escape(page.style)}">
  <script src="{escape(page.provider["script"])}"{nonce} async defer></script>
</head>
<body>
<main>
  <h1>{w["title"]}</h1>
  <p>{w["intro"]}</p>{failed}
  <form method="post" action="{escape(page.action)}">
    <input type="hidden" name="next" value="{escape(page.next)}">
    <input type="hidden" name="why" value="{escape(page.why)}">
    <div class="{escape(page.provider["css_class"])}" data-sitekey="{escape(page.site_key)}"></div>
    <button type="submit">{w["continue"]}</button>
  </form>
  <noscript><p>{w["noscript"]}</p></noscript>
  <p class="small">{w["cookies"]}</p>{contact}
</main>
</body>
</html>
"""
