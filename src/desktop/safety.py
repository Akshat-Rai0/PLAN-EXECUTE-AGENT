"""Local safety rules: parse planner commands, classify risk, gate approvals."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from enum import Enum


@dataclass
class Command:
    name: str
    args: list[str]
    raw: str


class Risk(Enum):
    LOW = "low"
    NEEDS_APPROVAL = "needs_approval"
    BLOCKED = "blocked"


CONTROL_COMMANDS = {"expected", "done", "done_batch", "ask_user"}
ACTION_COMMANDS = ("click_el", "click_xy", "double_el", "double_xy",
                   "right_el", "right_xy", "drag", "hold", "release",
                   "type", "key", "scroll", "wait", "open")


def _canonical_key(combo: str) -> str:
    parts = {p for p in re.split(r"[+\-\s]+", combo.lower()) if p}
    return "+".join(sorted(parts))


# Keywords that turn a click target into an approval-worthy action.
_RISKY_KEYWORDS = (
    "send", "delete", "remove", "pay", "purchase", "buy", "checkout", "confirm",
    "submit", "post", "publish", "sign out", "logout", "log out", "quit",
    "close window", "close", "transfer", "book", "order", "buy now",
    "place order", "unsubscribe", "revoke", "terminate", "wipe",
    "format", "empty trash", "erase",
)

# Key combos that quit/close/kill apps or trigger destructive dialogs.
_RISKY_KEYS = {
    "cmd+q", "cmd+shift+q", "cmd+shift+delete", "cmd+delete", "cmd+backspace",
    "cmd+w", "cmd+shift+w", "cmd+ctrl+q", "cmd+opt+esc", "alt+cmd+esc",
    "ctrl+alt+delete",
}
_RISKY_KEY_CANON = {_canonical_key(k) for k in _RISKY_KEYS}

# macOS shortcuts intercepted by the system rather than the focused app.
GLOBAL_COMBOS = {
    _canonical_key("cmd+space"),
    _canonical_key("cmd+option+space"),
    _canonical_key("cmd+tab"),
    _canonical_key("cmd+shift+tab"),
}


def is_global_shortcut(cmd: Command | str) -> bool:
    """Return whether a key command is a macOS system-wide shortcut."""
    if isinstance(cmd, str):
        parsed = parse_command(cmd)
        combo = "+".join(parsed.args) if parsed and parsed.name == "key" else cmd
    elif cmd.name == "key" and cmd.args:
        combo = "+".join(cmd.args)
    else:
        return False
    aliases = {"command": "cmd", "opt": "option", "alt": "option"}
    parts = [aliases.get(part.lower(), part.lower())
             for part in re.split(r"[+\-\s]+", combo)
             if part]
    return _canonical_key("+".join(parts)) in GLOBAL_COMBOS

# Keys that navigate / submit / dismiss → can change layout.
_NAV_KEYS = {
    "return", "enter", "tab", "shift+tab", "esc", "escape", "space",
    "pageup", "pagedown", "page_up", "page_down", "home", "end",
    "left", "right", "up", "down",
    "cmd+left", "cmd+right", "alt+left", "alt+right", "cmd+up", "cmd+down",
    "ctrl+left", "ctrl+right",
}
_NAV_KEY_CANON = {_canonical_key(k) for k in _NAV_KEYS}
_NAV_PARTS = {
    "return", "enter", "tab", "esc", "escape", "space", "pageup", "pagedown",
    "home", "end", "left", "right", "up", "down",
}

def parse_command(line: str) -> Command | None:
    """Parse one planner command line. Returns None for blank/unrecognized lines.

    `EXPECTED:`, `done`, `done_batch`, `ask_user` are control commands and still
    produce Command objects. For `type`, the full remainder is kept as one arg
    (may contain spaces); all other commands split on whitespace.
    """
    if not line:
        return None
    raw = line.strip()
    if not raw or raw.startswith("#"):
        return None
    if "#" in raw:
        raw = raw.split("#", 1)[0].rstrip()
    if not raw:
        return None

    lowered = raw.lower()

    if lowered.startswith("expected:"):
        rest = raw[len("EXPECTED:"):].strip()
        return Command(name="expected", args=[rest] if rest else [], raw=raw)

    name = None
    for candidate in CONTROL_COMMANDS | set(ACTION_COMMANDS):
        if lowered == candidate or lowered.startswith(candidate + " "):
            name = candidate
            break
    if name is None:
        return None

    rest = raw[len(name):].strip()
    if name in ("type", "click_el", "double_el", "right_el",
                "open") or name in CONTROL_COMMANDS:
        # type/click_el/open keep the full remainder as one arg (text may
        # contain spaces; element refs are title substrings; app names like
        # "Visual Studio Code" contain spaces too). Control commands keep
        # remainder as well.
        args = [rest] if rest else []
    else:
        args = rest.split() if rest else []
    return Command(name=name, args=args, raw=raw)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().strip())


def _keyword_hit(text: str) -> str | None:
    t = _norm(text)
    for kw in _RISKY_KEYWORDS:
        # (?<!\w)/(?!\w) boundaries work for multi-word phrases ("sign out")
        # where \b fails on the escaped interior space.
        if re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", t):
            return kw
    return None


def _el_texts(el) -> tuple[str, str, str]:
    """(title, role, subrole) — subrole carries AXSecureTextField etc."""
    if isinstance(el, dict):
        return (el.get("title") or "", el.get("role") or "",
                el.get("subrole") or "")
    return (getattr(el, "title", "") or "", getattr(el, "role", "") or "",
            getattr(el, "subrole", "") or "")


def _resolve_element_ref(cmd: Command, ax_tree):
    """Best-effort resolve of a click_el arg to an element (or None).

    Duck-typed: accepts objects with .index/.title/.role or dicts.
    """
    if not ax_tree or not cmd.args:
        return None
    ref = cmd.args[0]
    try:
        ref_i = int(ref)
        for el in ax_tree:
            idx = getattr(el, "index", None)
            if idx is None and isinstance(el, dict):
                idx = el.get("index")
            if idx == ref_i:
                return el
    except (TypeError, ValueError):
        pass
    # substring match on title
    ref_l = _norm(ref)
    for el in ax_tree:
        title, _, _ = _el_texts(el)
        if title and ref_l in _norm(title):
            return el
    return None


def classify(cmd: Command, ax_tree=None, pid: int | None = None) -> Risk:
    """Classify a parsed command's risk.

    - NEEDS_APPROVAL: click_el whose target (raw ref or resolved AX title/role)
      matches risky keywords; quit/close key combos; secrets-looking text typed
      into a focused secure field.
    - BLOCKED: typing into a focused secure field (AXSecureTextField subrole);
      delete-only keystrokes; malformed/impossible commands (missing args,
      bad numbers, absurd waits). No shell is involved, so shell
      metacharacters in `type` text are NOT blocked — typing is just keystrokes.
    - LOW: everything else, including control commands.
    """
    if cmd is None:
        return Risk.BLOCKED
    name = cmd.name

    if name == "click_el":
        if not cmd.args:
            return Risk.BLOCKED
        el = _resolve_element_ref(cmd, ax_tree)
        if el is not None:
            # Resolved target: judge the real element's title/role/subrole.
            for text in _el_texts(el):
                if _keyword_hit(text):
                    return Risk.NEEDS_APPROVAL
        elif _keyword_hit(cmd.args[0]):
            # Unresolvable ref: the planner's declared target is all we have.
            return Risk.NEEDS_APPROVAL
        return Risk.LOW

    if name == "click_xy":
        if len(cmd.args) < 2:
            return Risk.BLOCKED
        try:
            float(cmd.args[0]); float(cmd.args[1])
        except ValueError:
            return Risk.BLOCKED
        # Blind clicks can't be matched to risky labels; any approval for the
        # intended target is driven by the planner's EXPECTED line / click_el.
        return Risk.LOW

    if name in ("double_el", "right_el"):
        if not cmd.args:
            return Risk.BLOCKED
        return Risk.LOW

    if name in ("double_xy", "right_xy"):
        if len(cmd.args) < 2:
            return Risk.BLOCKED
        try:
            float(cmd.args[0]); float(cmd.args[1])
        except ValueError:
            return Risk.BLOCKED
        return Risk.LOW

    if name == "drag":
        if len(cmd.args) < 4:
            return Risk.BLOCKED
        try:
            for a in cmd.args[:4]:
                float(a)
        except ValueError:
            return Risk.BLOCKED
        return Risk.LOW

    if name in ("hold", "release"):
        if not cmd.args or cmd.args[0].lower() != "mouse":
            return Risk.BLOCKED
        return Risk.LOW

    if name == "type":
        if not cmd.args:
            return Risk.BLOCKED
        # Typing into a secure (password) field is never allowed — the
        # reliable signal is AXSubrole == AXSecureTextField on the focused
        # UI element, not the AXRole string.
        try:
            from .ax_tree import focused_element_info
            info = focused_element_info(pid=pid)
        except Exception:
            info = None
        if info:
            blob = _norm(f"{info.get('role','')} {info.get('subrole','')}")
            if "secure" in blob:
                return Risk.BLOCKED
        # Secrets-looking text is LOW: typing isn't destructive and no shell
        # is involved; only the target field's role matters (checked above).
        return Risk.LOW

    if name == "key":
        if not cmd.args:
            return Risk.BLOCKED
        canon = _canonical_key("+".join(cmd.args))
        if canon in _RISKY_KEY_CANON:
            return Risk.NEEDS_APPROVAL
        parts = set(canon.split("+"))
        # delete-only keystrokes destroy text with no undo path → BLOCKED.
        if parts and parts <= {"delete", "backspace", "del"}:
            return Risk.BLOCKED
        return Risk.LOW

    if name == "scroll":
        if len(cmd.args) < 2:
            return Risk.BLOCKED
        try:
            float(cmd.args[0]); float(cmd.args[1])
        except ValueError:
            return Risk.BLOCKED
        return Risk.LOW

    if name == "open":
        if not cmd.args or not cmd.args[0].strip():
            return Risk.BLOCKED
        return Risk.LOW

    if name == "wait":
        if not cmd.args:
            return Risk.BLOCKED
        try:
            secs = float(cmd.args[0])
        except ValueError:
            return Risk.BLOCKED
        if secs < 0 or secs > 300:
            return Risk.BLOCKED
        return Risk.LOW

    # control commands: expected, done, done_batch, ask_user → LOW
    return Risk.LOW


def approval_prompt(cmd: Command) -> bool:
    """Print the command and prompt [y/N]. True only on y/yes. Fails closed."""
    try:
        print(f"\n[agent] approval required: {cmd.raw}", file=sys.stderr)
        print("[agent] allow this action? [y/N]: ", end="", file=sys.stderr, flush=True)
        answer = input()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return False
    return answer.strip().lower() in {"y", "yes"}


def is_layout_changing(cmd: Command) -> bool:
    """Heuristic: True if executing this command may change the UI layout.

    - click_el / click_xy: any click can change layout (menus, navigation).
    - key: navigation combos (return/tab/esc/arrows/page keys) can submit
      forms, move focus, or dismiss dialogs → treated as layout-changing.
    - type / scroll / wait and control commands: content-only, not layout.
    """
    if cmd is None:
        return False
    if cmd.name in {"click_el", "click_xy", "double_el", "double_xy",
                    "right_el", "right_xy", "drag", "open"}:
        return True
    if cmd.name == "key":
        if not cmd.args:
            return False
        canon = _canonical_key("+".join(cmd.args))
        if canon in _NAV_KEY_CANON:
            return True
        parts = set(canon.split("+"))
        if parts & _NAV_PARTS:
            return True
    return False
