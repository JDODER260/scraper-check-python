"""scraper-check update-lists | explain | kept-about | report"""
from __future__ import annotations

import argparse
import sys
from typing import Any, List, Optional

from .core import WHY, ScraperCheck
from .networks import parse
from .settings import SettingsError, from_file
from .updating import Refused


def update_lists(check: ScraperCheck, say: Any = print) -> int:
    try:
        counted = check.update_lists(say=say, warn=say)
    except Refused as e:
        say(str(e))
        return 1
    say(f"Saved {len(counted)} lists to {check.settings.lists_file}")
    return 0


def explain(check: ScraperCheck, address: str, name: str = "", say: Any = print) -> int:
    if parse(address) is None:
        say(f"{address!r} isn't an address.")
        return 1
    for what, answer in check.explain(address, name):
        say(f"{what}: {answer}")
    return 0


def kept_about(check: ScraperCheck, address: str, delete: bool = False, say: Any = print) -> int:
    who = parse(address)
    if who is None:
        say(f"{address!r} isn't an address.")
        return 1
    _only_here(check, say)
    kept = check.watcher.kept_about(who)
    for key, value in kept.items():
        say(f"{key} = {value}")
    if delete:
        check.watcher.forget_about(who)
    say("Nothing is kept." if not kept else "Deleted." if delete else f"{len(kept)} things. --delete takes them away.")
    return 0


def report(check: ScraperCheck, days: int = 7, say: Any = print) -> int:
    _only_here(check, say)
    age = check.lists.age()
    say("No address lists yet: nobody is asked." if age is None else f"Address lists: {age:.0f} days old")
    for day, row in check.watcher.totals(days).items():
        asked = {what: n for what, n in row.items() if what in WHY}
        say(f"{day}: asked {sum(asked.values())}, passed {row.get('passed', 0)}")
        for what, n in sorted(asked.items(), key=lambda item: -item[1]):
            say(f"    {WHY[what]}: {n} ({row.get('ok-' + what, 0)} passed)")
    return 0


def _only_here(check: ScraperCheck, say: Any) -> None:
    if check._in_memory:
        say("The store is this program's own memory, so what the running site counted isn't seen here. Use Redis for that.")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scraper-check", description="The address lists of the scraper check, and what it knows.")
    parser.add_argument("--config", help="a JSON file with your settings")
    parser.add_argument("--lists-file", help="where the lists are, in place of the one in --config")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("update-lists", help="download the newest address lists")
    one = commands.add_parser("explain", help="would this address be asked, and why?")
    one.add_argument("address")
    one.add_argument("--name", default="", help="the browser's name (User-Agent) it used")
    one = commands.add_parser("kept-about", help="everything kept about an address")
    one.add_argument("address")
    one.add_argument("--delete", action="store_true", help="delete it all; this can't be undone")
    one = commands.add_parser("report", help="who was asked, day by day")
    one.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    try:
        given = from_file(args.config) if args.config else {}
        if args.lists_file:
            given["lists_file"] = args.lists_file
        check = ScraperCheck(**{**given, "auto_update": False})
    except (SettingsError, OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2
    if args.command == "update-lists":
        return update_lists(check)
    if args.command == "explain":
        return explain(check, args.address, args.name)
    return kept_about(check, args.address, args.delete) if args.command == "kept-about" else report(check, args.days)
