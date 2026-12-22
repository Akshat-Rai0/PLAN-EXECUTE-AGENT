"""Identify the app that hosts this agent's terminal.

The agent must never send keyboard or pointer input to the app the user is
running it from. The host is found by walking the parent process chain to
the first ancestor that LaunchServices reports as an app; if none is found
(for example under tmux), the app frontmost at launch is used instead.
"""

from __future__ import annotations

import os
import subprocess

from . import focus

_TERMINAL_NAMES = {
    "terminal", "iterm", "iterm2", "warp", "ghostty", "kitty", "alacritty",
    "wezterm", "wezterm-gui", "hyper", "tabby", "rio", "wave", "cmux",
}

_HOST_PID: int | None = None
_HOST_NAME: str | None = None
_RESOLVED = False


def _name_key(name: str) -> str:
    return "".join(name.lower().removesuffix(".app").split())


def is_terminal_name(name: str | None) -> bool:
    if not name:
        return False
    return _name_key(name) in _TERMINAL_NAMES


def _ppid(pid: int) -> int | None:
    try:
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=2)
    except Exception:
        return None
    try:
        return int(out.stdout.strip())
    except ValueError:
        return None


def _app_name_for_pid(pid: int) -> str | None:
    reader = focus.make_front_app()
    app_name = getattr(reader, "app_name", None)
    if not callable(app_name):
        return None
    try:
        return app_name(pid)
    except Exception:
        return None


def _detect() -> tuple[int | None, str | None]:
    pid = os.getppid()
    seen = set()
    while pid and pid > 1 and pid not in seen:
        seen.add(pid)
        name = _app_name_for_pid(pid)
        if name:
            return pid, name
        pid = _ppid(pid)
    front_pid = focus.frontmost_pid()
    if front_pid is not None:
        return front_pid, focus.frontmost_app_name()
    return None, None


def host_pid() -> int | None:
    global _HOST_PID, _HOST_NAME, _RESOLVED
    if not _RESOLVED:
        _HOST_PID, _HOST_NAME = _detect()
        _RESOLVED = True
    return _HOST_PID


def host_name() -> str | None:
    host_pid()
    return _HOST_NAME


def is_host_pid(pid: int | None) -> bool:
    host = host_pid()
    return host is not None and pid is not None and int(pid) == int(host)


def reset_for_tests() -> None:
    global _HOST_PID, _HOST_NAME, _RESOLVED
    _HOST_PID = None
    _HOST_NAME = None
    _RESOLVED = False
