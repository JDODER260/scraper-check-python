"""What every language's version of scraper-check shares: names, sources, patterns, words. Never edited here."""
from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent


def text(file: str) -> str:
    return (HERE / file).read_text(encoding="utf-8")


@cache
def load(name: str) -> Any:
    """data/<name>.json. The same object every time: don't change it."""
    return json.loads(text(f"{name}.json"))
