"""Pause-on-input monitor via Quartz CGEventTap.

A listen-only session event tap on a dedicated thread with its own
CFRunLoop records the timestamp of the last real user input event.
Synthetic events posted by this process (the agent's own clicks/keys)
are filtered out via the event's source PID and a short suppression
window, so the agent never pauses itself.

If tap creation fails (missing Accessibility permission, no GUI session),
`available` is False and `user_active` is permanently False — callers
should surface that as a warning, not crash.
"""

from __future__ import annotations

import os
import sys
import threading
import time

PAUSE_WINDOW_SECONDS = float(os.environ.get("DESKTOP_PAUSE_SECONDS", "1.5"))
_SYNTHETIC_WINDOW = 0.35  # ignore events this long after note_synthetic()

# HID event types that count as "the user touched something".
_EVENT_TYPES = (
    1,   # kCGEventLeftMouseDown
    2,   # kCGEventLeftMouseUp
    3,   # kCGEventRightMouseDown
    4,   # kCGEventRightMouseUp
    5,   # kCGEventMouseMoved
    6,   # kCGEventLeftMouseDragged
    7,   # kCGEventRightMouseDragged
    10,  # kCGEventKeyDown
    11,  # kCGEventKeyUp
    12,  # kCGEventFlagsChanged
    22,  # kCGEventScrollWheel
    25,  # kCGEventOtherMouseDown
    26,  # kCGEventOtherMouseUp
    27,  # kCGEventOtherMouseDragged
)


def _event_mask() -> int:
    mask = 0
    for t in _EVENT_TYPES:
        mask |= 1 << t
    return mask


class InputMonitor:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_event = 0.0
        self._synthetic_until = 0.0
        self._tap = None
        self._runloop_source = None
        self._thread: threading.Thread | None = None
        self._stopped = threading.Event()
        self._available = False

    # -- tap callback --------------------------------------------------------

    def _on_cgevent(self, proxy, event_type, event, user_info):
        try:
            from Quartz import CGEventGetIntegerValueField, kCGEventSourceUnixProcessID
            src_pid = CGEventGetIntegerValueField(event, kCGEventSourceUnixProcessID)
            now = time.monotonic()
            with self._lock:
                synthetic = now < self._synthetic_until
            # Our own posted events carry this process's PID as their source.
            if src_pid != os.getpid() and not synthetic:
                with self._lock:
                    self._last_event = now
        except Exception:
            pass
        return event  # listen-only tap: always pass the event through

    # -- thread plumbing -----------------------------------------------------

    def _run(self) -> None:
        try:
            from Quartz import (
                CGEventTapCreate, kCGSessionEventTap, kCGHeadInsertEventTap,
                kCGEventTapOptionListenOnly, CFMachPortCreateRunLoopSource,
                CFRunLoopAddSource, CFRunLoopGetCurrent, CFRunLoopRunInMode,
                kCFRunLoopDefaultMode, kCFRunLoopCommonModes,
                CGEventTapEnable,
            )
            tap = CGEventTapCreate(
                kCGSessionEventTap, kCGHeadInsertEventTap,
                kCGEventTapOptionListenOnly, _event_mask(),
                self._on_cgevent, None,
            )
            if tap is None:
                print("[input_monitor] CGEventTapCreate failed — grant "
                      "Accessibility permission to pause on user input",
                      file=sys.stderr)
                return
            src = CFMachPortCreateRunLoopSource(None, tap, 0)
            rl = CFRunLoopGetCurrent()
            CFRunLoopAddSource(rl, src, kCFRunLoopCommonModes)
            CGEventTapEnable(tap, True)
            self._tap = tap
            self._runloop_source = src
            self._available = True
            while not self._stopped.is_set():
                CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.1, False)
            try:
                CGEventTapEnable(tap, False)
            except Exception:
                pass
        except Exception as e:
            print(f"[input_monitor] setup failed: {e}", file=sys.stderr)

    # -- public API ----------------------------------------------------------

    def start(self) -> None:
        """Spawn the monitor thread. Idempotent."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="input-monitor")
        self._thread.start()

    def stop(self) -> None:
        """Signal the monitor thread to exit; it tears down within ~0.1s."""
        self._stopped.set()
        self._available = False
        try:
            if self._thread is not None:
                self._thread.join(timeout=1.0)
        except Exception:
            pass
        self._thread = None
        self._tap = None
        self._runloop_source = None

    @property
    def available(self) -> bool:
        return self._available

    def note_synthetic(self) -> None:
        """Call after the agent posts synthetic input events so the tap
        ignores them even if the source-PID check misses."""
        with self._lock:
            self._synthetic_until = time.monotonic() + _SYNTHETIC_WINDOW

    @property
    def user_active(self) -> bool:
        """True if real user input was seen within PAUSE_WINDOW_SECONDS."""
        with self._lock:
            if not self._available or self._last_event == 0.0:
                return False
            return (time.monotonic() - self._last_event) < PAUSE_WINDOW_SECONDS

    def wait_if_paused(self, timeout: float = 0.2) -> None:
        """Block while the user is active, up to `timeout` seconds total."""
        deadline = time.monotonic() + timeout
        while self.user_active and time.monotonic() < deadline:
            time.sleep(0.05)
