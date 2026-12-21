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

    with tempfile.TemporaryDirectory(prefix="eval-") as td:
        result = brain.run_task(
            case["goal"],
            dry_run=bool(case.get("dry_run", True)),
            max_steps=int(case.get("max_steps", 5)),
            work_dir=td,
        )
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
