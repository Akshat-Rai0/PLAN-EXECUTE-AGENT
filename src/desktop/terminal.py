"""Terminal prompt helpers that never read keys typed before the prompt."""

from __future__ import annotations

import sys
import termios


def discard_typeahead(stream=None) -> None:
    """Discard terminal input already buffered for `stream` (stdin default).

    Does nothing for non-TTY streams. Raises when the flush fails so callers
    can treat the answer as "no" instead of reading stale keys.
    """
    stream = sys.stdin if stream is None else stream
    if stream is None or not stream.isatty():
        return
    termios.tcflush(stream.fileno(), termios.TCIFLUSH)


def ask_line(prompt: str = "") -> str:
    """input() that discards type-ahead first; flush failure raises."""
    discard_typeahead()
    return input(prompt)
