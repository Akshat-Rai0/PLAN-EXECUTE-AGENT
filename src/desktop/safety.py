"""Local safety rules: parse planner commands, classify risk, gate approvals."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from enum import Enum

from . import focus, host, terminal
from .elements import resolve_element
from .keymap import combo_is_valid, parse_key_combo


@dataclass
class Command:
    name: str
    args: list[str]
    raw: str
    # Planning-time element for *_el verbs: the AXElement the planner saw,
    # False when the ref did not resolve, None for non-element commands.
    expected: object = None


class Risk(Enum):
    LOW = "low"
    NEEDS_APPROVAL = "needs_approval"
    BLOCKED = "blocked"


CONTROL_COMMANDS = {"expected", "done", "done_batch", "ask_user"}
ACTION_COMMANDS = ("click_el", "click_xy", "double_el", "double_xy",
                   "right_el", "right_xy", "drag", "hold", "release",
                   "type", "key", "scroll", "wait", "open")


# Keywords that turn a click target into an approval-worthy action.
_RISKY_KEYWORDS = (
    "send", "delete", "remove", "pay", "purchase", "buy", "checkout", "confirm",
    "submit", "post", "publish", "sign out", "logout", "log out", "quit",
    "close window", "close", "transfer", "book", "order", "buy now",
    "place order", "unsubscribe", "revoke", "terminate", "wipe",
    "format", "empty trash", "erase", "trash", "move to trash",
)


def _key_combo(cmd: Command):
    if cmd is None or cmd.name != "key" or not cmd.args:
        return None
    return parse_key_combo("+".join(cmd.args))


def _terminal_target_name(pid: int | None) -> str | None:
    try:
        target = pid if pid is not None else focus.frontmost_pid()
        if target is None:
            return None
        return focus.app_name_for_pid(target)
    except Exception:
        return None


def _signature_has(signature: frozenset, family: frozenset) -> bool:
    return family <= signature


# Key families that quit/close/kill apps or trigger destructive dialogs. The
# match is by subset so extra modifiers (cmd+shift+q, ctrl+cmd+q) stay risky.
_RISKY_KEY_FAMILIES = (
    frozenset({"command", "q"}),
    frozenset({"command", "w"}),
    frozenset({"command", "delete"}),
    frozenset({"command", "option", "escape"}),
    frozenset({"control", "option", "delete"}),
    frozenset({"command", "return"}),
    frozenset({"command", "shift", "d"}),
)

# macOS shortcuts intercepted by the system rather than the focused app.
_GLOBAL_KEY_FAMILIES = (
    frozenset({"command", "space"}),
    frozenset({"command", "tab"}),
    frozenset({"command", "shift", "tab"}),
)
GLOBAL_COMBOS = _GLOBAL_KEY_FAMILIES


def is_global_shortcut(cmd: Command | str) -> bool:
    """Return whether a key command is a macOS system-wide shortcut."""
    if isinstance(cmd, str):
        parsed = parse_command(cmd)
        combo = _key_combo(parsed)
    else:
        combo = _key_combo(cmd)
    if combo is None or not combo_is_valid(combo):
        return False
    for family in _GLOBAL_KEY_FAMILIES:
        if _signature_has(combo.signature, family):
            return True
    return False

# Keys that navigate / submit / dismiss → can change layout.
_NAV_PARTS = {
    "return", "tab", "escape", "space", "pageup", "pagedown",
    "home", "end", "left", "right", "up", "down",
}

def valid_app_name(name: str) -> bool:
    """True only for a bare app name `open -a` can safely receive.

    Rejects paths, URLs, flags, and quotes so `open` can never be turned
    into a file/URL opener or an option injection.
    """
    n = str(name).strip().strip("\"'`").strip()
    if not n or n.startswith("-"):
        return False
    if "://" in n:
        return False
    for ch in "/\\\"'`":
        if ch in n:
            return False
    return True


# Commands whose remainder is free text: `#` is data, never a comment.
_FREE_TEXT_COMMANDS = {"type", "click_el", "double_el", "right_el",
                       "open", "ask_user", "expected"}


def parse_command(line: str) -> Command | None:
    """Parse one planner command line. Returns None for blank/unrecognized lines.

    `EXPECTED:`, `done`, `done_batch`, `ask_user` are control commands and still
    produce Command objects. For `type`, the full remainder is kept as one arg
    (may contain spaces); all other commands split on whitespace.

    `#` starts a comment only for non-free-text commands (e.g. after a
    numeric `click_xy`); inside type/element/open/ask_user/EXPECTED text it
    is preserved verbatim.
    """
    if not line:
        return None
    raw = line.strip()
    if not raw or raw.startswith("#"):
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

    rest = raw[len(name):]
    if name not in _FREE_TEXT_COMMANDS and "#" in rest:
        rest = rest.split("#", 1)[0]
    rest = rest.strip()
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


_TEXT_ENTRY_ROLES = {"axtextfield", "axtextarea", "axsearchfield", "axcombobox"}


def _target_is_risky(el) -> bool:
    """Risky-word floor for an element an action lands on.

    Text-entry elements are skipped: their title/value is document content,
    not a button label, so words like "delete" in a draft must not force an
    approval prompt.
    """
    title, role, _ = _el_texts(el)
    if _norm(role) in _TEXT_ENTRY_ROLES:
        return False
    for text in (title, role):
        if _keyword_hit(text):
            return True
    return False


def _targets_hit(targets) -> bool:
    if targets is None:
        return False
    for el in targets:
        if _target_is_risky(el):
            return True
    return False


def _resolve_element_ref(cmd: Command, ax_tree):
    """Resolve a click_el arg with the shared pure element resolver."""
    if not ax_tree or not cmd.args:
        return None
    return resolve_element(ax_tree, cmd.args[0])


def _element_verb_risk(cmd: Command, ax_tree, targets) -> Risk:
    """click_el/double_el/right_el share one resolved-target risk check."""
    if not cmd.args:
        return Risk.BLOCKED
    el = targets[0] if targets else _resolve_element_ref(cmd, ax_tree)
    if el is not None:
        if _target_is_risky(el):
            return Risk.NEEDS_APPROVAL
    elif _keyword_hit(cmd.args[0]):
        return Risk.NEEDS_APPROVAL
    return Risk.LOW


def _coordinate_target_risk(targets) -> Risk:
    """Hit-test targets for coordinate/drag/hold/release verbs."""
    if targets is None:
        return Risk.LOW
    if not targets:
        return Risk.NEEDS_APPROVAL
    if _targets_hit(targets):
        return Risk.NEEDS_APPROVAL
    return Risk.LOW


def classify(cmd: Command, ax_tree=None, pid: int | None = None,
             targets=None) -> Risk:
    """Classify a parsed command's risk.

    `targets` is the list of elements the action will land on, collected by
    the caller (element verb target, hit-test chain, drag destination,
    hold/release position, or focus/default button for return/space).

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

    if name in ("click_el", "double_el", "right_el"):
        return _element_verb_risk(cmd, ax_tree, targets)

    if name in ("click_xy", "double_xy", "right_xy"):
        if len(cmd.args) < 2:
            return Risk.BLOCKED
        try:
            float(cmd.args[0]); float(cmd.args[1])
        except ValueError:
            return Risk.BLOCKED
        return _coordinate_target_risk(targets)

    if name == "drag":
        if len(cmd.args) < 4:
            return Risk.BLOCKED
        try:
            for a in cmd.args[:4]:
                float(a)
        except ValueError:
            return Risk.BLOCKED
        return _coordinate_target_risk(targets)

    if name in ("hold", "release"):
        if not cmd.args or cmd.args[0].lower() != "mouse":
            return Risk.BLOCKED
        return _coordinate_target_risk(targets)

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
        if host.is_terminal_name(_terminal_target_name(pid)):
            return Risk.NEEDS_APPROVAL
        return Risk.LOW

    if name == "key":
        if not cmd.args:
            return Risk.BLOCKED
        combo = _key_combo(cmd)
        if combo is None or not combo_is_valid(combo):
            return Risk.BLOCKED
        for family in _RISKY_KEY_FAMILIES:
            if _signature_has(combo.signature, family):
                return Risk.NEEDS_APPROVAL
        # delete-only keystrokes destroy text with no undo path → BLOCKED.
        if not combo.modifiers and combo.key == "delete":
            return Risk.BLOCKED
        if combo.key == "return" and host.is_terminal_name(
                _terminal_target_name(pid)):
            return Risk.NEEDS_APPROVAL
        if (combo.key in ("return", "space")
                and "command" not in combo.modifiers
                and targets is not None):
            if not targets or _targets_hit(targets):
                return Risk.NEEDS_APPROVAL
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
        if not valid_app_name(cmd.args[0]):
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
        terminal.discard_typeahead()
        answer = input()
    except (EOFError, KeyboardInterrupt, OSError):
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
        combo = _key_combo(cmd)
        if combo is None or not combo_is_valid(combo):
            return False
        if combo.key in _NAV_PARTS:
            return True
    return False
