"""Executor: turns parsed planner Commands into CGEvent / AX actions.

Coordinates note: AX geometry and CGEvent mouse coordinates both use global
top-left-origin points, so element centers map directly — Retina pixel
density is handled by the OS (we always deal in points, never pixels).

Quartz (pyobjc) is imported lazily inside helpers so this module imports
cleanly on headless machines without GUI frameworks.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from .safety import Command

# -- synthetic-event hook ----------------------------------------------------
# brain.py wires this to input_monitor.note_synthetic so the pause-on-input
# tap ignores our own posted events. Default is a no-op; posting still works
# because the tap also filters by source PID.

_synthetic_hook: Callable[[], None] | None = None


def set_synthetic_hook(fn: Callable[[], None] | None) -> None:
    """Register fn() to be called after every CGEventPost (e.g. monitor's
    note_synthetic). Pass None to clear."""
    global _synthetic_hook
    _synthetic_hook = fn


def _note_synthetic() -> None:
    if _synthetic_hook is not None:
        try:
            _synthetic_hook()
        except Exception:
            pass


_Q: Any = None


def _q():
    """Lazily import Quartz so act.py stays importable without pyobjc-GUI."""
    global _Q
    if _Q is None:
        import Quartz
        _Q = Quartz
    return _Q


def _post(event: Any) -> None:
    q = _q()
    q.CGEventPost(q.kCGHIDEventTap, event)
    _note_synthetic()


# -- click helpers -----------------------------------------------------------

def _click_at(x: float, y: float) -> None:
    q = _q()
    pt = q.CGPointMake(x, y)
    # Hover first — some apps ignore clicks without a preceding move.
    _post(q.CGEventCreateMouseEvent(None, q.kCGEventMouseMoved, pt, q.kCGMouseButtonLeft))
    time.sleep(0.05)
    _post(q.CGEventCreateMouseEvent(None, q.kCGEventLeftMouseDown, pt, q.kCGMouseButtonLeft))
    _post(q.CGEventCreateMouseEvent(None, q.kCGEventLeftMouseUp, pt, q.kCGMouseButtonLeft))


# -- key helpers -------------------------------------------------------------

# macOS virtual keycodes for named keys and printable ASCII.
_KEYCODES = {
    "return": 36, "enter": 36, "escape": 53, "esc": 53, "tab": 48,
    "space": 49, "spacebar": 49, "delete": 51, "backspace": 51, "del": 51,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "pageup": 116, "page_up": 116, "pagedown": 121, "page_down": 121,
    "home": 115, "end": 119,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "minus": 27, "equal": 24, "bracketleft": 33, "bracketright": 30,
    "backslash": 42, "semicolon": 41, "quote": 39, "comma": 43,
    "period": 47, "slash": 44, "grave": 50,
}
_KEYCODES.update({
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16,
    "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30,
    "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45,
    "m": 46, ".": 47, "`": 50,
})

_MODS = {"cmd": "command", "command": "command", "shift": "shift",
         "opt": "option", "option": "option", "alt": "option",
         "ctrl": "control", "control": "control"}

_FLAG_NAMES = {"command": "kCGEventFlagMaskCommand",
               "shift": "kCGEventFlagMaskShift",
               "option": "kCGEventFlagMaskOption",
               "control": "kCGEventFlagMaskControl"}


def _press_key(name: str, flags: int) -> bool:
    q = _q()
    keycode = _KEYCODES.get(name.lower())
    if keycode is None:
        return False
    down = q.CGEventCreateKeyboardEvent(None, keycode, True)
    up = q.CGEventCreateKeyboardEvent(None, keycode, False)
    if flags:
        q.CGEventSetFlags(down, flags)
        q.CGEventSetFlags(up, flags)
    try:
        _post(down)
    except Exception:
        pass  # still attempt keyup — a stuck modifier is worse than a miss
    try:
        _post(up)
    except Exception:
        pass
    return True


def _do_key(combo: str) -> tuple[bool, str]:
    q = _q()
    tokens = [t for t in re.split(r"[+\-\s]+", combo.lower()) if t]
    flags = 0
    keys = []
    for tok in tokens:
        if tok in _MODS:
            flags |= getattr(q, _FLAG_NAMES[_MODS[tok]])
        else:
            keys.append(tok)
    if not keys:
        return False, f"no key in combo: {combo!r}"
    for name in keys:
        if not _press_key(name, flags):
            return False, f"unknown key: {name!r}"
    return True, f"key {combo}"


def _type_text(text: str) -> tuple[bool, str]:
    q = _q()
    for ch in text:
        # CGEventKeyboardSetUnicodeString wants a UniChar buffer: UTF-16
        # code units, so length is utf16 byte count / 2 (handles surrogate
        # pairs for non-BMP chars correctly).
        utf16 = ch.encode("utf-16-le")
        n = len(utf16) // 2
        down = q.CGEventCreateKeyboardEvent(None, 0, True)
        up = q.CGEventCreateKeyboardEvent(None, 0, False)
        q.CGEventKeyboardSetUnicodeString(down, n, utf16)
        q.CGEventKeyboardSetUnicodeString(up, n, utf16)
        try:
            _post(down)
        except Exception:
            pass
        try:
            _post(up)
        except Exception:
            pass
        time.sleep(0.01)
    return True, f"typed {len(text)} chars"


# -- precondition / dispatch --------------------------------------------------

# Loose sanity bound for click targets: multi-monitor setups can have
# negative coordinates, but nothing real lives beyond ~50k points.
_MAX_COORD = 50000.0


def _coords_sane(x: float, y: float) -> bool:
    return abs(x) <= _MAX_COORD and abs(y) <= _MAX_COORD


def precondition_ok(cmd: Command, tree: list) -> tuple[bool, str]:
    """Re-verify a command is still safe to run against the CURRENT AX tree.

    click_el: element ref must resolve and have sane geometry (w>0, h>0).
    click_xy/type/key/scroll/wait: nothing to verify -> (True, "").
    control commands (expected/done/done_batch/ask_user): (True, "control").
    """
    if cmd.name in ("expected", "done", "done_batch", "ask_user"):
        return True, "control"
    if cmd.name == "click_el":
        if not cmd.args:
            return False, "click_el missing element ref"
        from .ax_tree import resolve_element  # lazy: Cocoa deps
        el = resolve_element(tree, cmd.args[0])
        if el is None:
            return False, f"element not found: {cmd.args[0]!r}"
        if getattr(el, "w", 0) <= 0 or getattr(el, "h", 0) <= 0:
            return False, f"element has no geometry: {cmd.args[0]!r}"
        return True, (f'{el.role} "{el.title}" '
                      f'@({el.x:.0f},{el.y:.0f} {el.w:.0f}x{el.h:.0f})')
    if cmd.name in ("click_xy", "type", "key", "scroll", "wait"):
        return True, ""
    return False, f"unknown command: {cmd.name}"


def execute(cmd: Command, tree: list) -> tuple[bool, str]:
    """Execute one command. Returns (success, observation for history).

    Never raises: Quartz/AX failures return (False, "error: ...").
    """
    try:
        name = cmd.name
        if name in ("expected", "done", "done_batch", "ask_user"):
            return True, f"control: {name}"

        if name == "click_el":
            from .ax_tree import resolve_element  # lazy: Cocoa deps
            el = resolve_element(tree, cmd.args[0]) if cmd.args else None
            if el is None:
                return False, f"element not found: {cmd.args[0] if cmd.args else ''!r}"
            if el.w <= 0 or el.h <= 0:
                return False, f"element has no geometry: {cmd.args[0]!r}"
            cx, cy = el.x + el.w / 2.0, el.y + el.h / 2.0
            if not _coords_sane(cx, cy):
                return False, f"element center offscreen: ({cx:.0f},{cy:.0f})"
            _click_at(cx, cy)
            return True, f'clicked {el.role} "{el.title}" @({cx:.0f},{cy:.0f})'

        if name == "click_xy":
            if len(cmd.args) < 2:
                return False, "click_xy needs x y"
            x, y = float(cmd.args[0]), float(cmd.args[1])
            if not _coords_sane(x, y):
                return False, f"click_xy offscreen: ({x:.0f},{y:.0f})"
            _click_at(x, y)
            return True, f"clicked @({x:.0f},{y:.0f})"

        if name == "type":
            if not cmd.args:
                return False, "type needs text"
            return _type_text(cmd.args[0])

        if name == "key":
            if not cmd.args:
                return False, "key needs a combo"
            return _do_key("+".join(cmd.args))

        if name == "scroll":
            if len(cmd.args) < 2:
                return False, "scroll needs dx dy"
            dx, dy = float(cmd.args[0]), float(cmd.args[1])
            q = _q()
            ev = q.CGEventCreateScrollWheelEvent(
                None, q.kCGScrollEventUnitLine, 2, dy, dx)
            _post(ev)
            return True, f"scrolled dx={dx:.0f} dy={dy:.0f}"

        if name == "wait":
            if not cmd.args:
                return False, "wait needs seconds"
            secs = min(max(float(cmd.args[0]), 0.0), 30.0)
            time.sleep(secs)
            return True, f"waited {secs:.2f}s"

        return False, f"unknown command: {name}"
    except Exception as e:
        return False, f"error: {e}"
