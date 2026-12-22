"""Pure accessibility-element model and resolver (no macOS imports)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AXElement:
    index: int
    role: str
    title: str
    x: float
    y: float
    w: float
    h: float
    actions: list[str] = field(default_factory=list)
    pid: int | None = None
    subrole: str = ""
    # AXValue kept separate from title: for text fields the title is the
    # placeholder/label while the value is the actual content — type
    # verification must check the value, not the title.
    value: str = ""
    # Raw AXUIElement — only valid while the source app is alive; use
    # immediately (press_element) and never persist across steps.
    ref: Any = None


def _get(el: Any, name: str, default: Any = "") -> Any:
    if isinstance(el, dict):
        return el.get(name, default)
    return getattr(el, name, default)


def _norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def _clean(text: str) -> str:
    text = str(text).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'`":
        text = text[1:-1].strip()
    return text


def _index_match(tree: list, ref: str):
    try:
        idx = int(ref)
    except (TypeError, ValueError):
        return None
    for el in tree:
        if _get(el, "index") == idx:
            return el
    return None


def _title_candidates(tree: list, clean_l: str) -> tuple[list, list]:
    exact = []
    word = []
    pattern = None
    if clean_l:
        pattern = re.compile(r"(?<!\w)" + re.escape(clean_l) + r"(?!\w)")
    for el in tree:
        title = _norm(_clean(_get(el, "title", "")))
        if not title:
            continue
        if title == clean_l:
            exact.append(el)
            continue
        if pattern is not None and pattern.search(title):
            word.append(el)
    return exact, word


def element_candidates(tree: list, ref: str) -> list:
    """Elements that exact- or whole-word-title match `ref` (for errors)."""
    if not ref or not tree:
        return []
    clean = _norm(_clean(str(ref).strip().lstrip("#")))
    exact, word = _title_candidates(tree, clean)
    if exact:
        return list(exact)
    return list(word)


def resolve_element(tree: list, ref: str):
    """Resolve a planner element ref.

    Order: numeric index, exact title (case-insensitive, surrounding quotes
    stripped), then a unique whole-word title match. Roles are never matched.
    Ambiguous or missing refs return None — callers must fail closed.
    """
    if not ref or not tree:
        return None
    ref_s = str(ref).strip()
    if ref_s.startswith("#") and ref_s[1:].isdigit():
        ref_s = ref_s[1:]
    if ref_s.isdigit():
        return _index_match(tree, ref_s)
    clean_l = _clean(ref_s).lower()
    if not clean_l:
        return None
    exact, word = _title_candidates(tree, _norm(clean_l))
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    if len(word) == 1:
        return word[0]
    return None


def element_summary(tree: list, map_box=None) -> str:
    lines = []
    for el in tree:
        x, y = _get(el, "x", 0.0), _get(el, "y", 0.0)
        w, h = _get(el, "w", 0.0), _get(el, "h", 0.0)
        if map_box is not None:
            x, y, w, h = map_box(x, y, w, h)
        lines.append(
            f'[{_get(el, "index")}] {_get(el, "role")} "{_get(el, "title")}" '
            f'@({x:.0f},{y:.0f} {w:.0f}x{h:.0f})'
        )
    return "\n".join(lines)


def same_element_identity(a: Any, b: Any, tolerance: float = 2.0) -> bool:
    """True when `b` is still the same element `a` was at planning time.

    Compares normalized role, normalized title, and bounds within `tolerance`
    points on every edge. Used to abort a batch when an index/title ref now
    resolves to a different element.
    """
    if a is None or b is None:
        return False
    if _norm(_get(a, "role", "")) != _norm(_get(b, "role", "")):
        return False
    if _norm(_get(a, "title", "")) != _norm(_get(b, "title", "")):
        return False
    for key in ("x", "y", "w", "h"):
        try:
            av = float(_get(a, key, 0.0) or 0.0)
            bv = float(_get(b, key, 0.0) or 0.0)
        except (TypeError, ValueError):
            return False
        if abs(av - bv) > tolerance:
            return False
    return True


# Whole-line cap for AX text sent to models: ~80 elements fit, and no
# element line is ever sliced in half (a truncated line looks like a
# different element to the planner).
AX_PROMPT_MAX_CHARS = 6000


def cap_whole_lines(text: str, limit: int) -> str:
    """Cap `text` at `limit` chars without splitting a line.

    Keeps as many complete lines as fit; if the first line alone exceeds
    the limit it is hard-truncated (there is no whole line to keep).
    """
    if len(text) <= limit:
        return text
    out = []
    total = 0
    for line in text.splitlines():
        add = len(line) + (1 if out else 0)
        if out and total + add > limit:
            break
        if not out and len(line) > limit:
            return line[:limit]
        out.append(line)
        total += add
    return "\n".join(out)


def snapshot_hash(tree) -> str:
    rows = sorted(
        (_get(el, "role"), _get(el, "title"), _get(el, "value", ""),
         round(_get(el, "x", 0.0)), round(_get(el, "y", 0.0)),
         round(_get(el, "w", 0.0)), round(_get(el, "h", 0.0)))
        for el in tree
    )
    h = hashlib.sha1()
    for row in rows:
        h.update(repr(row).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()
