"""Accessibility (AX) tree extraction for the focused macOS app."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXValueGetValue,
    kAXErrorSuccess,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from Cocoa import NSWorkspace
from Quartz import CGPointMake, CGSizeMake

INTERACTIVE_ROLES = {
    "AXButton", "AXLink", "AXTextField", "AXTextArea", "AXSearchField",
    "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuItem",
    "AXMenuButton", "AXSlider", "AXComboBox", "AXTab", "AXCell", "AXRow",
    "AXSwitch", "AXIncrementor", "AXDecrementor", "AXDisclosureTriangle",
}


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
    # Raw AXUIElement — only valid while the source app is alive; use
    # immediately (press_element) and never persist across steps.
    ref: Any = None


def _ax(element, attr: str):
    """Copy an AX attribute, returning (value, error). Never raises."""
    try:
        err, value = AXUIElementCopyAttributeValue(element, attr, None)
        if err != kAXErrorSuccess:
            return None, err
        return value, err
    except Exception:
        return None, -1


def _ax_str(element, attr: str) -> str:
    value, _ = _ax(element, attr)
    return value if isinstance(value, str) else ""


def _geometry(element) -> tuple[float, float, float, float]:
    pos, _ = _ax(element, "AXPosition")
    size, _ = _ax(element, "AXSize")
    pt = CGPointMake(0, 0)
    sz = CGSizeMake(0, 0)
    if pos is not None:
        try:
            AXValueGetValue(pos, kAXValueCGPointType, pt)
        except Exception:
            pass
    if size is not None:
        try:
            AXValueGetValue(size, kAXValueCGSizeType, sz)
        except Exception:
            pass
    return pt.x, pt.y, sz.width, sz.height


def _actions(element) -> list[str]:
    names, _ = _ax(element, "AXActionNames")
    if isinstance(names, (list, tuple)):
        return [str(n) for n in names]
    actions, _ = _ax(element, "AXActions")
    if isinstance(actions, (list, tuple)):
        return [str(getattr(a, "name", a)) for a in actions]
    return []


def get_focused_app() -> str:
    try:
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return ""
        return app.localizedName() or ""
    except Exception:
        return ""


def get_ax_tree(max_nodes: int = 80) -> list[AXElement]:
    if not AXIsProcessTrusted():
        return []
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return []
    try:
        pid = app.processIdentifier()
    except Exception:
        return []
    app_el = AXUIElementCreateApplication(pid)

    roots = []
    focused, _ = _ax(app_el, "AXFocusedWindow")
    if focused is not None:
        roots.append(focused)
    windows, _ = _ax(app_el, "AXWindows")
    if isinstance(windows, (list, tuple)):
        for w in windows:
            if w is not None and w not in roots:
                roots.append(w)

    out: list[AXElement] = []
    seen: set[int] = set()

    def walk(el, depth: int) -> None:
        if len(out) >= max_nodes or depth > 40:
            return
        try:
            eid = id(el)
        except Exception:
            eid = id(object())
        if eid in seen:
            return
        seen.add(eid)

        role = _ax_str(el, "AXRole")
        actions = _actions(el)
        interactive = role in INTERACTIVE_ROLES or "AXPress" in actions
        if interactive and len(out) < max_nodes:
            title = ""
            for attr in ("AXTitle", "AXDescription", "AXValue"):
                t = _ax_str(el, attr)
                if t:
                    title = t
                    break
            title = title[:60]
            x, y, w, h = _geometry(el)
            out.append(AXElement(
                index=len(out), role=role or "AXUnknown", title=title,
                x=x, y=y, w=w, h=h, actions=actions,
                pid=pid if isinstance(pid, int) else None,
                subrole=_ax_str(el, "AXSubrole"),
                ref=el,
            ))

        children = []
        for attr in ("AXChildren", "AXVisibleChildren"):
            kids, _ = _ax(el, attr)
            if isinstance(kids, (list, tuple)):
                children.extend(kids)
        if children:
            for child in children:
                if child is not None:
                    walk(child, depth + 1)

    for root in roots:
        if root is not None:
            walk(root, 0)
    return out


def focused_element_info() -> dict | None:
    """Role/subrole/title of the focused UI element in the frontmost app.

    Used by safety.py to detect typing into secure (password) fields —
    the subrole 'AXSecureTextField' is the reliable signal, not the role.
    Returns None when AX is unavailable or nothing is focused.
    """
    if not AXIsProcessTrusted():
        return None
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    try:
        pid = app.processIdentifier()
    except Exception:
        return None
    app_el = AXUIElementCreateApplication(pid)
    focused, _ = _ax(app_el, "AXFocusedUIElement")
    if focused is None:
        return None
    title = ""
    for attr in ("AXTitle", "AXDescription", "AXValue"):
        t = _ax_str(focused, attr)
        if t:
            title = t[:60]
            break
    return {
        "role": _ax_str(focused, "AXRole"),
        "subrole": _ax_str(focused, "AXSubrole"),
        "title": title,
    }


def press_element(el: AXElement) -> bool:
    """AXPress the element directly. Returns False when the action is
    unsupported or the ref is stale — caller falls back to CGEvent click."""
    ref = getattr(el, "ref", None)
    if ref is None:
        return False
    try:
        return AXUIElementPerformAction(ref, "AXPress") == kAXErrorSuccess
    except Exception:
        return False


def element_summary(tree: list[AXElement]) -> str:
    lines = []
    for el in tree:
        lines.append(
            f'[{el.index}] {el.role} "{el.title}" '
            f'@({el.x:.0f},{el.y:.0f} {el.w:.0f}x{el.h:.0f})'
        )
    return "\n".join(lines)


def resolve_element(tree: list[AXElement], ref: str) -> AXElement | None:
    if not ref:
        return None
    ref = ref.strip()
    if ref.isdigit():
        idx = int(ref)
        for el in tree:
            if el.index == idx:
                return el
        return None
    low = ref.lower()
    for el in tree:
        if low in el.title.lower() or low in el.role.lower():
            return el
    return None


def snapshot_hash(tree) -> str:
    rows = sorted(
        (el.role, el.title, round(el.x), round(el.y),
         round(el.w), round(el.h))
        for el in tree
    )
    h = hashlib.sha1()
    for row in rows:
        h.update(repr(row).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()
