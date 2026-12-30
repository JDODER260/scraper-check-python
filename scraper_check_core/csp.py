"""Letting the check's box through a site's Content-Security-Policy, on the check page only."""
from __future__ import annotations

from typing import Dict, List, Mapping, Sequence

from . import data

Policy = Mapping[str, Sequence[str]]


def read(policy: str) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            out.setdefault(words[0].lower(), words[1:])
    return out


def _let_in(values: Sequence[str], hosts: Sequence[str]) -> List[str]:
    kept = [v for v in values if v != "'none'"]
    return [*kept, *(host for host in hosts if host not in kept)]


def with_check(policy: Policy, provider: str = "turnstile") -> Dict[str, List[str]]:
    """The same policy, with the provider's scripts and frames let in.

    A policy without script-src (or frame-src) goes by a broader one, so that is copied first: a script-src with
    nothing but the provider in it would shut the site's own scripts out.
    """
    hosts = data.load("providers")[provider]["hosts"]
    changed = {name: list(values) for name, values in policy.items()}
    for name, broader in (("script-src", ("default-src",)), ("frame-src", ("child-src", "default-src"))):
        found = next((n for n in (name, *broader) if n in policy), None)
        if found is not None:           # else nothing is shut out, so there is nothing to let in
            changed[name] = _let_in(policy[found], hosts)
    if "script-src-elem" in policy:
        changed["script-src-elem"] = _let_in(policy["script-src-elem"], hosts)
    return changed


def header_with_check(value: str, provider: str = "turnstile") -> str:
    """The same for a header as it is sent. It may hold several policies, with commas between them."""
    return ", ".join("; ".join(" ".join([name, *values]) for name, values in with_check(read(one), provider).items())
                     for one in value.split(",") if one.strip())
