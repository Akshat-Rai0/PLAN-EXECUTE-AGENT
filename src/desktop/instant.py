"""Instant commands: a small grammar matched BEFORE any model call
(freefall instant.py). Saves planner quota on common one-liners.

Anything unmatched returns None and goes to the model as usual.
"""

from __future__ import annotations

import re

_SCROLL_DIRECTIONS = {
    "up": (0, -5), "down": (0, 5),
    "left": (-5, 0), "right": (5, 0),
}


def match_instant(text: str) -> list[str] | None:
    """Return planner command LINES for trivial requests, else None.

    The returned lines go through the normal safety gate + executor —
    instant matching never bypasses safety. Matching is case-insensitive
    but captured text keeps the user's original casing (typed text and
    app names are case-sensitive data).
    """
    t = text.strip()
    if not t:
        return None

    m = re.fullmatch(r"(?:please\s+)?open\s+[\"']?(.+?)[\"']?", t,
                     re.IGNORECASE)
    if m:
        name = m.group(1).strip()
        # Reject task phrases ("open the settings and turn on dark mode"):
        # app names are short and don't contain function words.
        name_l = name.lower()
        if (len(name_l.split()) <= 4
                and not re.search(r"\b(and|the|to|in|on|for|with|settings|"
                                  r"preferences|page|tab|window)\b", name_l)):
            return [f'open "{name}"']

    m = re.fullmatch(r"(?:please\s+)?press\s+([\w+\- ]+)", t,
                     re.IGNORECASE)
    if m:
        return [f"key {m.group(1).strip()}"]

    m = re.fullmatch(r"type\s+[\"']?(.+?)[\"']?$", t, re.IGNORECASE)
    if m:
        typed = m.group(1).strip()
        # Reject task phrases ("type X into the document", "type hello in
        # Notes"): they describe a target, not literal text. Observed live:
        # the whole goal was typed verbatim into the focused app.
        typed_l = typed.lower()
        if (len(typed) <= 200
                and not re.search(r"\b(into|inside|onto|in\s+the|document|"
                                  r"app|application|window|field|box|notes|"
                                  r"textedit|safari|chrome)\b", typed_l)):
            # parse_command keeps the whole remainder as one arg — no quotes.
            return [f"type {typed}"]

    m = re.fullmatch(r"scroll\s+(up|down|left|right)(?:\s+(\d+))?", t,
                     re.IGNORECASE)
    if m:
        d = _SCROLL_DIRECTIONS[m.group(1).lower()]
        n = int(m.group(2)) if m.group(2) else 1
        return [f"scroll {d[0] * n} {d[1] * n}"]

    m = re.fullmatch(r"wait\s+(\d+(?:\.\d+)?)", t, re.IGNORECASE)
    if m:
        return [f"wait {m.group(1)}"]

    return None
