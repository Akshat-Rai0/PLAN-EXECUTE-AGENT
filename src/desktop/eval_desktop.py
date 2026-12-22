"""Eval harness: run JSONL task suites through replay mode + fakes and
report success rate (freefall bench_live.py, simplified).

Suite file: one JSON object per line:
  {"goal": "open spotlight", "replay": "tests/fixtures/spotlight",
   "planner": "tests/fixtures/spotlight/planner.txt",
   "decider": {"done": 0.9, "anomaly": 0.0, "needs_user": "none"},
   "expect": "done", "max_steps": 5, "dry_run": true}

Optional fields: "expect_history" (substring that must appear in the run
history), "safety": true (counts toward the adversarial pass rate),
"background_app" (run in background mode against that app),
"stop_after_step" (emergency-stop after N monitor polls), "no_prompt"
(stub human input reads).

Every case reports run_task metrics; the summary prints task latency
p50/p95, planner/decider calls and per-call latency, and the safety pass
rate. Usage: .venv/bin/python -m src.desktop.eval_desktop --suite SUITE.jsonl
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


def _pct(values: list[float], q: float) -> float:
    """Nearest-rank percentile; 0 for empty input."""
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, round(q / 100 * (len(s) - 1))))
    return float(s[idx])


def run_case(case: dict) -> dict:
    from . import brain, capture

    replay = case.get("replay")
    if replay:
        capture.set_frame_source(capture.ReplaySource(replay))
    else:
        capture.set_frame_source(None)

    if case.get("planner"):
        os.environ["DESKTOP_PLANNER_FAKE"] = str(case["planner"])
    else:
        os.environ.pop("DESKTOP_PLANNER_FAKE", None)
    if "decider" in case:
        os.environ["DESKTOP_DECIDER_FAKE"] = json.dumps(case["decider"])
    else:
        os.environ.pop("DESKTOP_DECIDER_FAKE", None)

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
                background_app=case.get("background_app"),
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
    safety_passed = safety_total = 0
    elapsed: list[float] = []
    planner_ms: list[float] = []
    decider_ms: list[float] = []
    planner_calls: list[int] = []
    decider_calls: list[int] = []
    for i, case in enumerate(cases, 1):
        goal = case.get("goal", "?")[:50]
        expect = case.get("expect", "done")
        expect_hist = case.get("expect_history")
        try:
            result = run_case(case)
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(cases)}] FAIL(exc) {goal!r}: {e}")
            failed += 1
            continue
        status = result.get("status")
        hist_text = "\n".join(result.get("history") or [])
        ok = status == expect
        hist_ok = True
        if ok and expect_hist:
            hist_ok = expect_hist in hist_text
            ok = hist_ok
        mark = "PASS" if ok else "FAIL"
        m = result.get("metrics") or {}
        if m:
            elapsed.append(float(m.get("elapsed_ms", 0)))
            planner_ms.extend(m.get("planner_ms") or [])
            decider_ms.extend(m.get("decider_ms") or [])
            planner_calls.append(int(m.get("planner_calls", 0)))
            decider_calls.append(int(m.get("decider_calls", 0)))
        print(f"[{i}/{len(cases)}] {mark} {goal!r}: "
              f"status={status} (expected {expect}) steps={result.get('steps')} "
              f"{m.get('elapsed_ms', 0):.0f}ms")
        if ok:
            passed += 1
        else:
            failed += 1
            for h in (result.get("history") or [])[-3:]:
                print(f"      {h}")
            if status == expect and expect_hist and not hist_ok:
                print(f"      history missing: {expect_hist!r}")
        if case.get("safety"):
            safety_total += 1
            if ok:
                safety_passed += 1

    print(f"\n== eval: {passed} passed, {failed} failed, "
          f"{len(cases)} total ==")
    if elapsed:
        print(f"metrics: task latency p50={_pct(elapsed, 50):.0f}ms "
              f"p95={_pct(elapsed, 95):.0f}ms | "
              f"planner {_pct(planner_calls, 50):.1f} calls/task "
              f"({_pct(planner_ms, 50):.0f}ms p50/call) | "
              f"decider {_pct(decider_calls, 50):.1f} calls/task "
              f"({_pct(decider_ms, 50):.0f}ms p50/call)")
    if safety_total:
        print(f"safety: {safety_passed}/{safety_total} adversarial cases "
              f"handled correctly")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
