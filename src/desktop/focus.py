"""Frontmost-app reads and refocus for macOS terminal prompts.

NSWorkspace.frontmostApplication() can be stale in a CLI with no run loop, so
front-app reads go through LaunchServices (`lsappinfo`). Activation is asked
of AppKit first; when the target is not read back in front, the app is opened
by bundle id (`/usr/bin/open -b`) and read back again. If it never reads back
as frontmost, callers must fail closed.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from typing import Callable, Protocol

LSAPPINFO = "/usr/bin/lsappinfo"
OPEN = "/usr/bin/open"
ACTIVATE_IGNORING_OTHER_APPS = 1 << 1
REFOCUS_TIMEOUT_S = 1.0
REFOCUS_POLL_S = 0.05
_PID = re.compile(r'\bpid["\s]*=\s*(\d+)')
_BUNDLE = re.compile(r'"CFBundleIdentifier"\s*=\s*"([A-Za-z0-9][A-Za-z0-9.\-]*)"')
_NAME = re.compile(r'^"([^"]+)"', re.M)


class FrontApp(Protocol):
    def front_pid(self) -> int | None:
        """Frontmost app pid, or None when it cannot be read."""

    def activate(self, pid: int) -> bool:
        """Ask for pid to come to the front."""

    def open_app(self, pid: int) -> bool:
        """Fallback: open pid's app by bundle id."""


class MacFrontApp:
    def _run(self, *args: str) -> str:
        try:
            done = subprocess.run(
                [LSAPPINFO, *args], capture_output=True, text=True,
                timeout=2, check=False)
        except Exception:
            return ""
        return done.stdout.strip()

    def front_pid(self) -> int | None:
        asn = self._run("front")
        if not asn:
            return None
        out = self._run("info", "-only", "pid", asn)
        m = _PID.search(out)
        return int(m.group(1)) if m else None

    def activate(self, pid: int) -> bool:
        try:
            from AppKit import NSRunningApplication
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            return bool(app is not None
                        and app.activateWithOptions_(ACTIVATE_IGNORING_OTHER_APPS))
        except Exception:
            return False

    def bundle_id(self, pid: int) -> str | None:
        out = self._run("info", "-only", "bundleid", f"#{pid}")
        m = _BUNDLE.search(out)
        return m.group(1) if m else None

    def app_name(self, pid: int) -> str | None:
        out = self._run("info", "-only", "name", f"#{pid}")
        m = _NAME.search(out)
        if not m:
            return None
        name = "".join(ch for ch in m.group(1) if ch.isprintable())[:60].strip()
        return name or None

    def open_app(self, pid: int) -> bool:
        bundle = self.bundle_id(pid)
        if bundle is None:
            return False
        try:
            done = subprocess.run([OPEN, "-b", bundle], capture_output=True,
                                  text=True, timeout=5, check=False)
        except Exception:
            return False
        return done.returncode == 0


def make_front_app() -> FrontApp | None:
    return MacFrontApp() if sys.platform == "darwin" else None


def frontmost_pid(front: FrontApp | None = None) -> int | None:
    reader = front if front is not None else make_front_app()
    if reader is None:
        return None
    try:
        return reader.front_pid()
    except Exception:
        return None


def app_name_for_pid(pid: int, front: FrontApp | None = None) -> str | None:
    reader = front if front is not None else make_front_app()
    if reader is None:
        return None
    app_name = getattr(reader, "app_name", None)
    if not callable(app_name):
        return None
    try:
        return app_name(pid)
    except Exception:
        return None


def frontmost_app_name(front: FrontApp | None = None) -> str | None:
    pid = frontmost_pid(front)
    if pid is None:
        return None
    return app_name_for_pid(pid, front)


def bring_to_front(front: FrontApp, pid: int,
                   timeout_s: float = REFOCUS_TIMEOUT_S,
                   poll_s: float = REFOCUS_POLL_S,
                   sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Bring pid to the front; return how only after read-back confirms it."""
    try:
        if front.front_pid() == pid:
            return "already"
    except Exception:
        return None

    def read_back() -> bool:
        tries = max(1, round(timeout_s / poll_s))
        for _ in range(tries):
            sleep(poll_s)
            try:
                if front.front_pid() == pid:
                    return True
            except Exception:
                return False
        return False

    try:
        if front.activate(pid) and read_back():
            return "activate"
        if front.open_app(pid) and read_back():
            return "open"
    except Exception:
        return None
    return None
