"""Task store: append-only JSONL log of agent runs (freefall tasks/,
simplified — no SQLite, no queue)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

DEFAULT_PATH = Path.home() / ".config" / "desktop-agent" / "tasks.jsonl"


def _path() -> Path:
    override = os.environ.get("DESKTOP_TASKS_FILE", "").strip()
    return Path(override) if override else DEFAULT_PATH


def record_run(goal: str, status: str, steps: int,
               history: list[str] | None = None) -> None:
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": time.time(),
            "goal": goal,
            "status": status,
            "steps": steps,
            "history_tail": (history or [])[-10:],
        }
        with p.open("a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass  # logging must never break a run


def list_runs(limit: int = 20) -> list[dict]:
    try:
        lines = _path().read_text().splitlines()
    except Exception:
        return []
    runs = []
    for ln in lines[-limit:]:
        try:
            runs.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return list(reversed(runs))
