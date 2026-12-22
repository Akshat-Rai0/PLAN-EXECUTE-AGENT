"""Accessibility (AX) tree extraction for the focused macOS app."""

from __future__ import annotations

import time
from typing import Callable

from . import focus
from .elements import (AXElement, element_summary, resolve_element,
                       snapshot_hash)

_AS = None
_COCOA = None


def _as():
    global _AS
    if _AS is None:
        import ApplicationServices as module
        _AS = module
    return _AS


def _cocoa():
    global _COCOA
    if _COCOA is None:
        import Cocoa as module
        _COCOA = module
    return _COCOA


def _trusted() -> bool:
    try:
        return bool(_as().AXIsProcessTrusted())
    except Exception:
        return False


INTERACTIVE_ROLES = {
    "AXButton", "AXLink", "AXTextField", "AXTextArea", "AXSearchField",
    "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuItem",
    "AXMenuButton", "AXSlider", "AXComboBox", "AXTab", "AXCell", "AXRow",
    "AXSwitch", "AXIncrementor", "AXDecrementor", "AXDisclosureTriangle",
}


def _ax(element, attr: str):
    """Copy an AX attribute, returning (value, error). Never raises."""
    try:
        err, value = _as().AXUIElementCopyAttributeValue(element, attr, None)
        if err != _as().kAXErrorSuccess:
            return None, err
        return value, err
    except Exception:
        return None, -1


def _ax_str(element, attr: str) -> str:
    value, _ = _ax(element, attr)
    return value if isinstance(value, str) else ""


def _as_list(value) -> list:
    """AX array attributes arrive as Objective-C NSArray, which is NOT a
    list/tuple instance — normalize or every tree walk silently returns []."""
    if value is None or isinstance(value, (str, bytes)):
        return []
    try:
        return list(value)
    except TypeError:
        return []


def _element_pid(el) -> int | None:
    """Real owning pid via AXUIElementGetPid; None when unavailable."""
    try:
        err, pid = _as().AXUIElementGetPid(el, None)
        if err == _as().kAXErrorSuccess and isinstance(pid, int):
            return pid
    except Exception:
        pass
    return None


def _geometry(element) -> tuple[float, float, float, float]:
    pos, _ = _ax(element, "AXPosition")
    size, _ = _ax(element, "AXSize")
    x = y = w = h = 0.0
    if pos is not None:
        try:
            ok, pt = _as().AXValueGetValue(
                pos, _as().kAXValueCGPointType, None)
            if ok:
                x, y = float(pt.x), float(pt.y)
        except Exception:
            pass
    if size is not None:
        try:
            ok, sz = _as().AXValueGetValue(
                size, _as().kAXValueCGSizeType, None)
            if ok:
                w, h = float(sz.width), float(sz.height)
        except Exception:
            pass
    return x, y, w, h


def _actions(element) -> list[str]:
    names, _ = _ax(element, "AXActionNames")
    names = _as_list(names)
    if names:
        return [str(n) for n in names]
    actions, _ = _ax(element, "AXActions")
    actions = _as_list(actions)
    if actions:
        return [str(getattr(a, "name", a)) for a in actions]
    return []


def get_focused_app() -> str:
    return focus.frontmost_app_name() or ""


def app_name_key(name: str) -> str:
    return "".join(name.lower().removesuffix(".app").split())


def same_app_name(left: str, right: str) -> bool:
    return app_name_key(left) == app_name_key(right)


def pid_for_app(name: str) -> int | None:
    """Find a running app's pid by localized name, ignoring spaces/case."""
    want = app_name_key(name.strip())
    if not want:
        return None
    try:
        matches = []
        for app in _cocoa().NSWorkspace.sharedWorkspace().runningApplications():
            localized = app.localizedName() or ""
            if app_name_key(localized) == want:
                pid = app.processIdentifier()
                # processIdentifier() returns -1 for apps that are registered
                # but not fully launched — treat as absent, not a target.
                if pid and pid > 0:
                    matches.append(int(pid))
        if matches:
            return matches[0]
    except Exception:
        pass
    return _pgrep_pid(name)


def _pgrep_pid(name: str) -> int | None:
    """Fallback when NSWorkspace reports processIdentifier -1 (seen live for
    TextEdit launched via `open -g`): pgrep matches the process name."""
    import subprocess
    candidates = [name.strip(),
                  name.strip().removesuffix(".app")]
    for candidate in dict.fromkeys(candidates):
        if not candidate:
            continue
        try:
            out = subprocess.run(
                ["pgrep", "-x", candidate], capture_output=True,
                text=True, timeout=5).stdout.split()
        except Exception:
            continue
        for tok in out:
            try:
                pid = int(tok)
            except ValueError:
                continue
            if pid > 0:
                return pid
    return None


def resolve_background_pid(
    name: str,
    launch: Callable[[str], object],
    *,
    timeout: float = 5.0,
) -> int | None:
    """Find a running app or launch it, then wait briefly for its pid."""
    pid = pid_for_app(name)
    if pid is not None:
        return pid
    try:
        launch(name)
    except Exception:
        return None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid = pid_for_app(name)
        if pid is not None:
            return pid
        time.sleep(0.1)
    return None


def get_ax_tree(max_nodes: int = 80,
                pid: int | None = None) -> list[AXElement]:
    if not _trusted():
        return []
    if pid is None:
        pid = focus.frontmost_pid()
        if pid is None:
            return []
    app_el = _as().AXUIElementCreateApplication(pid)

    roots = []
    focused, _ = _ax(app_el, "AXFocusedWindow")
    if focused is not None:
        roots.append(focused)
    windows, _ = _ax(app_el, "AXWindows")
    for w in _as_list(windows):
        if w is not None and w not in roots:
            roots.append(w)

    out: list[AXElement] = []
    # De-dupe by element equality/hash, not id(): PyObjC can hand back a new
    # wrapper for the same AXUIElement on each attribute read, so id() both
    # misses real duplicates and (worse) never matches across reads.
    seen: set = set()

    def walk(el, depth: int) -> None:
        if len(out) >= max_nodes or depth > 40:
            return
        try:
            if el in seen:
                return
            seen.add(el)
        except Exception:
            pass

        role = _ax_str(el, "AXRole")
        actions = _actions(el)
        interactive = role in INTERACTIVE_ROLES or "AXPress" in actions
        if interactive and len(out) < max_nodes:
            title = ""
            for attr in ("AXTitle", "AXDescription"):
                t = _ax_str(el, attr)
                if t:
                    title = t
                    break
            value = _ax_str(el, "AXValue")[:500]
            if not title:
                title = value[:60]
            title = title[:60]
            x, y, w, h = _geometry(el)
            out.append(AXElement(
                index=len(out), role=role or "AXUnknown", title=title,
                x=x, y=y, w=w, h=h, actions=actions,
                pid=pid if isinstance(pid, int) else None,
                subrole=_ax_str(el, "AXSubrole"),
                value=value,
                ref=el,
            ))

        # AXChildren is the full child list; AXVisibleChildren is a subset.
        # Reading both double-counts every element — prefer children and
        # only fall back when an app exposes nothing else.
        kids, _ = _ax(el, "AXChildren")
        children = _as_list(kids)
        if not children:
            kids, _ = _ax(el, "AXVisibleChildren")
            children = _as_list(kids)
        for child in children:
            if child is not None:
                walk(child, depth + 1)

    for root in roots:
        if root is not None:
            walk(root, 0)
    return out


def focused_element_info(pid: int | None = None) -> dict | None:
    """Role/subrole/title of the focused UI element in an app.

    Used by safety.py to detect typing into secure (password) fields —
    the subrole 'AXSecureTextField' is the reliable signal, not the role.
    Returns None when AX is unavailable or nothing is focused.
    """
    if not _trusted():
        return None
    if pid is None:
        pid = focus.frontmost_pid()
        if pid is None:
            return None
    app_el = _as().AXUIElementCreateApplication(pid)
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


def _describe_hit(el, pid: int | None) -> AXElement:
    title = ""
    for attr in ("AXTitle", "AXDescription", "AXValue"):
        t = _ax_str(el, attr)
        if t:
            title = t[:60]
            break
    x, y, w, h = _geometry(el)
    return AXElement(
        index=-1, role=_ax_str(el, "AXRole") or "AXUnknown",
        title=title, x=x, y=y, w=w, h=h, actions=[],
        # Real owner pid — a hit test returns whatever app is physically at
        # the point, which on multi-Space desktops can be a different app.
        # Falls back to the caller's pid only when AXUIElementGetPid fails.
        pid=_element_pid(el) or (pid if isinstance(pid, int) else None),
        subrole=_ax_str(el, "AXSubrole"), ref=el,
    )


def _copy_element_at_position(system_wide, x: float, y: float):
    try:
        err, el = _as().AXUIElementCopyElementAtPosition(
            system_wide, float(x), float(y), None)
        if err == _as().kAXErrorSuccess:
            return el
    except Exception:
        pass
    return None


def element_chain(x: float, y: float, depth: int = 4,
                  pid: int | None = None) -> list[AXElement]:
    """Elements under a screen point: hit element plus up to `depth` parents.

    Used to screen coordinate clicks/drags/holds before they run. Returns an
    empty list when AX is unavailable or the hit test fails — callers must
    treat that as unknown and ask.
    """
    if not _trusted():
        return []
    try:
        system_wide = _as().AXUIElementCreateSystemWide()
    except Exception:
        return []
    hit = _copy_element_at_position(system_wide, x, y)
    if hit is None:
        return []
    out = []
    current = hit
    for _ in range(depth + 1):
        if current is None:
            break
        out.append(_describe_hit(current, pid))
        parent, _ = _ax(current, "AXParent")
        current = parent
    return out


def default_button_info(pid: int | None = None) -> dict | None:
    """The focused window's AXDefaultButton, for return/space screening."""
    if not _trusted():
        return None
    if pid is None:
        pid = focus.frontmost_pid()
        if pid is None:
            return None
    app_el = _as().AXUIElementCreateApplication(pid)
    window, _ = _ax(app_el, "AXFocusedWindow")
    if window is None:
        windows, _ = _ax(app_el, "AXWindows")
        windows = _as_list(windows)
        window = windows[0] if windows else None
    if window is None:
        return None
    button, _ = _ax(window, "AXDefaultButton")
    if button is None:
        return None
    title = ""
    for attr in ("AXTitle", "AXDescription", "AXValue"):
        t = _ax_str(button, attr)
        if t:
            title = t[:60]
            break
    return {
        "role": _ax_str(button, "AXRole"),
        "subrole": _ax_str(button, "AXSubrole"),
        "title": title,
    }


def window_frames(pid: int | None = None
                  ) -> list[tuple[float, float, float, float]]:
    """(x, y, w, h) frames of an app's windows in global display points.

    AXWindows alone misses apps (e.g. Chromium) that only expose
    AXFocusedWindow/AXMainWindow, so all three are read and deduped.
    """
    if not _trusted() or pid is None:
        return []
    try:
        app_el = _as().AXUIElementCreateApplication(pid)
    except Exception:
        return []
    frames = []
    for attr in ("AXWindows", "AXFocusedWindow", "AXMainWindow"):
        val, _ = _ax(app_el, attr)
        els = (_as_list(val) if attr == "AXWindows"
               else ([val] if val is not None else []))
        for w in els:
            x, y, ww, hh = _geometry(w)
            if ww <= 0 or hh <= 0:
                continue
            frame = (round(x, 1), round(y, 1), round(ww, 1), round(hh, 1))
            if frame not in frames:
                frames.append(frame)
    return frames


def press_element(el: AXElement) -> bool:
    """AXPress the element directly. Returns False when the action is
    unsupported or the ref is stale — caller falls back to CGEvent click."""
    ref = getattr(el, "ref", None)
    if ref is None:
        return False
    try:
        return _as().AXUIElementPerformAction(
            ref, "AXPress") == _as().kAXErrorSuccess
    except Exception:
        return False
