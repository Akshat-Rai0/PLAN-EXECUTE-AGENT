"""CLI entry: `python -m src.desktop.main "task"`.

Thin wrapper around brain.run_task plus a --doctor preflight that checks
API keys and macOS permissions without running the agent or any LLM calls.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _log(msg: str) -> None:
    print(f"[main] {msg}", file=sys.stderr)


def _check_keys() -> bool:
    ok = True
    for var in ("GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        present = bool(os.environ.get(var))
        print(f"{'PASS' if present else 'FAIL'}  {var} "
              f"{'set' if present else 'not set (env or .env)'}")
        if not present:
            ok = False
    if not ok:
        print("  fix: add the key(s) to .env or your shell environment. "
              "Planner needs GEMINI_API_KEY; OPENROUTER_API_KEY enables "
              "the fallback providers.")
    return ok


def _check_screen_recording() -> bool:
    try:
        from . import capture
        with tempfile.TemporaryDirectory(prefix="doctor-") as td:
            frame = capture.capture_frame(td)
            size = Path(frame.path).stat().st_size
            ok = size > 1024  # non-trivial JPEG/PNG
        print(f"{'PASS' if ok else 'FAIL'}  Screen Recording "
              f"(captured {size // 1024}KB frame)")
        if not ok:
            print("  fix: the capture produced an empty/tiny file — "
                  "re-check Screen Recording permission.")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"FAIL  Screen Recording ({type(e).__name__}: {e})")
        print("  fix: System Settings → Privacy & Security → "
              "Screen Recording → enable this terminal/IDE, then "
              "relaunch it. Alternatively run: "
              "tccutil reset ScreenCapture")
        return False


def _check_accessibility() -> bool:
    try:
        import ApplicationServices as AS  # type: ignore
        trusted = bool(AS.AXIsProcessTrusted())
    except Exception as e:  # noqa: BLE001
        print(f"FAIL  Accessibility check error ({type(e).__name__}: {e})")
        return False
    print(f"{'PASS' if trusted else 'FAIL'}  Accessibility "
          f"({'trusted' if trusted else 'not trusted'})")
    if not trusted:
        print("  fix: System Settings → Privacy & Security → "
              "Accessibility → enable this terminal/IDE, then relaunch.")
    return trusted


def _check_input_monitor() -> bool:
    try:
        from .input_monitor import InputMonitor
        m = InputMonitor()
        m.start()
        time.sleep(0.3)
        available = m.available
        try:
            m.stop()
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001
        print(f"FAIL  Input monitor ({type(e).__name__}: {e})")
        print("  fix: grant Accessibility permission (see above); "
              "without it the agent cannot pause on your input.")
        return False
    print(f"{'PASS' if available else 'FAIL'}  Input monitor "
          f"({'event tap active' if available else 'event tap unavailable'})")
    if not available:
        print("  fix: grant Accessibility permission (see above). "
              "Pause-on-input will be disabled without it.")
    return available


def _check_providers() -> None:
    from . import decide, planner
    pchain = os.getenv("PLANNER_MODELS", planner.DEFAULT_MODELS)
    dchain = os.getenv("DECIDER_MODELS", decide.DEFAULT_DECIDER_MODELS)
    print("INFO  Planner providers:  " + ", ".join(
        s.strip() for s in pchain.split(",") if s.strip()))
    print("INFO  Decider providers:  " + ", ".join(
        s.strip() for s in dchain.split(",") if s.strip()))


def doctor() -> int:
    """Permission/config preflight. No agent run, no LLM calls."""
    print("== desktop-agent doctor ==")
    results = [
        _check_keys(),
        _check_screen_recording(),
        _check_accessibility(),
        _check_input_monitor(),
    ]
    _check_providers()
    ok = all(results)
    print(f"\n{'ALL CHECKS PASSED' if ok else 'SOME CHECKS FAILED'}")
    return 0 if ok else 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m src.desktop.main",
        description="Text-in/text-out macOS desktop agent.")
    p.add_argument("goal", nargs="?",
                   help="task to perform (omit with --doctor)")
    p.add_argument("--dry-run", action="store_true",
                   help="plan and narrate, never execute")
    p.add_argument("--max-steps", type=int, default=25,
                   help="maximum planner steps (default: 25)")
    p.add_argument("--doctor", action="store_true",
                   help="check permissions/config only; no agent run")
    p.add_argument("--work-dir", default=None,
                   help="directory for captured frames (default: tempdir)")
    return p


def main() -> int:
    args = _parser().parse_args()
    if args.doctor:
        return doctor()
    if not args.goal:
        _parser().error("goal is required unless --doctor is given")
    if args.max_steps < 1:
        _parser().error("--max-steps must be >= 1")

    from . import brain
    result = brain.run_task(args.goal, dry_run=args.dry_run,
                            max_steps=args.max_steps,
                            work_dir=args.work_dir)
    status = result.get("status", "aborted")
    steps = result.get("steps", 0)
    history = result.get("history") or []
    mode = " (dry-run)" if args.dry_run else ""
    print(f"\n== result{mode}: status={status} steps={steps} ==")
    for entry in history[-10:]:
        print(f"  {entry}")
    _log("done")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
