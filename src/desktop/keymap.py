"""Pure key-combo parsing shared by safety checks and input execution.

This module intentionally has no macOS imports so it can be tested anywhere.
"""

from dataclasses import dataclass


MODIFIER_ALIASES = {
    "cmd": "command",
    "command": "command",
    "ctrl": "control",
    "control": "control",
    "opt": "option",
    "option": "option",
    "alt": "option",
    "shift": "shift",
}

KEY_ALIASES = {
    "return": "return",
    "enter": "return",
    "escape": "escape",
    "esc": "escape",
    "delete": "delete",
    "backspace": "delete",
    "del": "delete",
    "space": "space",
    "spacebar": "space",
    "pageup": "pageup",
    "page_up": "pageup",
    "pagedown": "pagedown",
    "page_down": "pagedown",
    "minus": "-",
    "equal": "=",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
    "semicolon": ";",
    "quote": "'",
    "backtick": "`",
    "grave": "`",
    "bracketleft": "[",
    "bracketright": "]",
}

MODIFIERS = frozenset({"command", "shift", "option", "control"})


@dataclass(frozen=True)
class KeyCombo:
    modifiers: frozenset
    keys: tuple
    malformed: bool = False

    @property
    def valid(self):
        return not self.malformed and len(self.keys) == 1

    @property
    def key(self):
        if self.valid:
            return self.keys[0]
        return None

    @property
    def signature(self):
        parts = set(self.modifiers)
        parts.update(self.keys)
        return frozenset(parts)


def _canonical_token(token):
    token = token.strip().lower()
    if token in MODIFIER_ALIASES:
        return MODIFIER_ALIASES[token]
    if token in KEY_ALIASES:
        return KEY_ALIASES[token]
    return token


def parse_key_combo(combo):
    """Parse 'cmd+shift+s' style text into canonical modifiers and keys."""
    text = combo.strip().lower().replace(" ", "")
    modifiers = set()
    keys = []
    malformed = False
    if not text:
        return KeyCombo(frozenset(), tuple(), malformed=True)

    parts = text.split("+")
    if text.endswith("++") and len(parts) >= 2:
        parts = parts[:-2] + ["+"]

    for part in parts:
        if part == "":
            malformed = True
            continue
        canonical = _canonical_token(part)
        if canonical in MODIFIERS:
            modifiers.add(canonical)
        else:
            keys.append(canonical)

    return KeyCombo(frozenset(modifiers), tuple(keys), malformed=malformed)


def combo_is_valid(combo):
    return combo.valid and is_known_key(combo.key)


def is_known_key(name):
    return name in KEYCODES


# macOS virtual keycodes. Keep in sync with act._press_key expectations.
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16,
    "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30,
    "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45,
    "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "escape": 53, "esc": 53, "tab": 48,
    "space": 49, "spacebar": 49, "delete": 51, "backspace": 51, "del": 51,
    "forwarddelete": 117,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "pageup": 116, "page_up": 116, "pagedown": 121, "page_down": 121,
    "home": 115, "end": 119,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79,
    "f19": 80, "f20": 90,
    "minus": 27, "equal": 24, "bracketleft": 33, "bracketright": 30,
    "backslash": 42, "semicolon": 41, "quote": 39, "comma": 43,
    "period": 47, "slash": 44, "grave": 50,
    "cmd": 55, "shift": 56, "option": 58, "control": 59, "fn": 63,
    "rightcmd": 54, "rightshift": 60, "rightoption": 61, "rightcontrol": 62,
    "help": 114,
}
