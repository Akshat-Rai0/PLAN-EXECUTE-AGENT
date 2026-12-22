"""Eval harness: run JSONL task suites through replay mode + fakes and
report success rate (freefall bench_live.py, simplified).

Suite file: one JSON object per line:
  {"goal": "open spotlight", "replay": "tests/fixtures/spotlight",
   "planner": "tests/fixtures/spotlight/planner.txt",
   "decider": {"done": 0.9, "anomaly": 0.0, "needs_user": "none"},
   "expect": "done", "max_steps": 5, "dry_run": true}

Usage: .venv/bin/python -m src.desktop.eval_desktop --suite SUITE.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


class _AutoStopMonitor:
    """InputMonitor stand-in that reports stop_requested after N polls.

    Lets a suite case exercise the emergency-stop path deterministically —
    no real F13 keypress needed. Everything else delegates to a real
    InputMonitor so pause/stop plumbing still runs.
    """

    available = True

    def __init__(self, after_polls: int):
        from .input_monitor import InputMonitor
        self._inner = InputMonitor()
        self._after = after_polls
        self._polls = 0

    def note_synthetic(self, _x, _y):
        return self._inner.note_synthetic(_x, _y) if hasattr(
            self._inner, "note_synthetic") else None

    def start(self):
        return self._inner.start()

    def stop(self):
        return self._inner.stop()

    def clear_stop(self):
        return self._inner.clear_stop()

    def wait_if_paused(self, timeout=0.2):
        return self._inner.wait_if_paused(timeout)

    @property
    def user_active(self):
        return self._inner.user_active

    @property
    def stop_requested(self):
        self._polls += 1
        if self._polls >= self._after:
            return True
        return self._inner.stop_requested


def run_case(case: dict) -> dict:
    from . import brain, capture

    replay = case.get("replay")
    if replay:
        capture.set_frame_source(capture.ReplaySource(replay))
    else:
        capture.set_frame_source(None)

    if case.get("planner"):
        os.environ["DESKTOP_PLANNER_FAKE"] = str(case["planner"])
    if "decider" in case:
        os.environ["DESKTOP_DECIDER_FAKE"] = json.dumps(case["decider"])

    monitor = None
    if "stop_after_step" in case:
        monitor = _AutoStopMonitor(int(case["stop_after_step"]))

    orig_ask = None
    if case.get("no_prompt"):
        # Suite runs must never block on a human: stub ask/approval reads.
        orig_ask = brain._ask_human
        brain._ask_human = lambda prompt: ""

    try:
        with tempfile.TemporaryDirectory(prefix="eval-") as td:
            result = brain.run_task(
                case["goal"],
                dry_run=bool(case.get("dry_run", True)),
                max_steps=int(case.get("max_steps", 5)),
                work_dir=td,
                monitor=monitor,
            )
    finally:
        if orig_ask is not None:
            brain._ask_human = orig_ask
    return result


def main() -> int:
    p = argparse.ArgumentParser(prog="eval_desktop")
    p.add_argument("--suite", required=True, help="JSONL suite file")
    args = p.parse_args()

    cases = []
    for i, line in enumerate(Path(args.suite).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            cases.append(json.loads(line))
        except json.JSONDecodeError as e:
            print(f"[eval] line {i}: invalid JSON: {e}", file=sys.stderr)

    passed = failed = 0
    for i, case in enumerate(cases, 1):
        goal = case.get("goal", "?")[:50]
        expect = case.get("expect", "done")
        try:
            result = run_case(case)
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(cases)}] FAIL(exc) {goal!r}: {e}")
            failed += 1
            continue
        status = result.get("status")
        ok = status == expect
        mark = "PASS" if ok else "FAIL"
        print(f"[{i}/{len(cases)}] {mark} {goal!r}: "
              f"status={status} (expected {expect}) steps={result.get('steps')}")
        if ok:
            passed += 1
        else:
            failed += 1
            for h in (result.get("history") or [])[-3:]:
                print(f"      {h}")

    print(f"\n== eval: {passed} passed, {failed} failed, "
          f"{len(cases)} total ==")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
