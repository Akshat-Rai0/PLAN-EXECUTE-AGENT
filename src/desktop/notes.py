"""Per-app notes: short user instructions injected into the planner prompt
for the frontmost app (freefall app_notes.py, simplified to JSON)."""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_PATH = Path.home() / ".config" / "desktop-agent" / "notes.json"


def _path() -> Path:
    override = os.environ.get("DESKTOP_NOTES_FILE", "").strip()
    return Path(override) if override else DEFAULT_PATH


def load_notes() -> dict[str, str]:
    try:
        data = json.loads(_path().read_text())
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def note_for_app(app_name: str, notes: dict[str, str] | None = None) -> str | None:
    """Case-insensitive substring match: note key "safari" matches app
    "Safari Technology Preview"."""
    if not app_name:
        return None
    notes = load_notes() if notes is None else notes
    low = app_name.lower()
    for key, text in notes.items():
        if key.lower() in low or low in key.lower():
            return text
    return None


def set_note(app_name: str, text: str) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    notes = load_notes()
    notes[app_name] = text
    p.write_text(json.dumps(notes, indent=2))
