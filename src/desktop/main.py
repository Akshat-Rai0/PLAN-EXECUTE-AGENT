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


def _resolve_background_target(name: str) -> int | None:
    """Resolve or launch the requested app without activating it."""
    from . import act, ax_tree
    act.clear_target_pid()
    pid = ax_tree.resolve_background_pid(
        name, lambda app: act._open_app(app, background=True))
    if pid is not None:
        act.set_target_pid(pid)
    return pid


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


def _set_env_flag(args: argparse.Namespace) -> None:
    """Translate convenience flags into the env vars the modules read."""
    if getattr(args, "fake_planner", None):
        os.environ["DESKTOP_PLANNER_FAKE"] = args.fake_planner
    if getattr(args, "fake_decider", None):
        os.environ["DESKTOP_DECIDER_FAKE"] = args.fake_decider
    if getattr(args, "notes_file", None):
        os.environ["DESKTOP_NOTES_FILE"] = args.notes_file
    if getattr(args, "tasks_file", None):
        os.environ["DESKTOP_TASKS_FILE"] = args.tasks_file


def _run_instant(goal: str, args: argparse.Namespace) -> int | None:
    """Trivial requests bypass the planner entirely (freefall instant.py)."""
    from . import instant, safety
    lines = instant.match_instant(goal)
    if not lines:
        return None
    cmds = [safety.parse_command(ln) for ln in lines]
    cmds = [c for c in cmds if c is not None]
    if not cmds:
        return None

    instant_input = {"key", "type", "scroll"}
    needs_target = any(c.name in instant_input for c in cmds)
    has_target = bool(args.background) or bool(getattr(args, "app", None))
    if needs_target and not has_target:
        print('[main] instant input needs a target: rerun with '
              '--app "App Name" or --background "App Name"',
              file=sys.stderr)
        return 1

    print(f"[main] instant command: {'; '.join(c.raw for c in cmds)}")
    try:
        from . import act
    except Exception as e:  # noqa: BLE001
        _log(f"act unavailable: {e}")
        return 1
    target_pid = act.get_target_pid() if args.background else None
    if args.background or getattr(args, "app", None):
        from . import ax_tree
    else:
        ax_tree = None

    input_pid = None
    front = None
    if not args.dry_run and needs_target:
        from . import focus, host
        if args.background:
            input_pid = target_pid
        else:
            input_pid = ax_tree.resolve_background_pid(
                args.app,
                lambda name: act._open_app(name, background=False))
            if input_pid is None:
                print(f'[main] instant target app not found: "{args.app}"',
                      file=sys.stderr)
                return 1
        if host.is_host_pid(input_pid):
            print('[main] refused: instant input target is the host app',
                  file=sys.stderr)
            return 1
        if not args.background:
            front = focus.make_front_app()

    if args.dry_run:
        for c in cmds:
            if args.background and safety.is_global_shortcut(c):
                print(f"  would refuse: {c.raw} "
                      "(background mode system shortcut)")
                break
            if (args.background and c.name == "open" and c.args
                    and not ax_tree.same_app_name(
                        c.args[0].strip('"').strip("'"), args.background)):
                print(f"  would refuse: {c.raw} "
                      "(background mode only allows the target app)")
                break
            print(f"  would run: {c.raw} "
                  f"(risk={safety.classify(c, pid=target_pid).value})")
        return 0
    ok_all = True
    for c in cmds:
        if args.background and safety.is_global_shortcut(c):
            print(f"  refused: {c.raw} "
                  "(background mode system shortcut)")
            ok_all = False
            break
        if (args.background and c.name == "open" and c.args
                and not ax_tree.same_app_name(
                    c.args[0].strip('"').strip("'"), args.background)):
            print(f"  refused: {c.raw} "
                  "(background mode only allows the target app)")
            ok_all = False
            break
        risk = safety.classify(c, pid=target_pid)
        if risk is safety.Risk.BLOCKED:
            print(f"  BLOCKED: {c.raw}")
            ok_all = False
            continue
        if risk is safety.Risk.NEEDS_APPROVAL and not safety.approval_prompt(c):
            print(f"  denied: {c.raw}")
            ok_all = False
            continue
        # Focus AFTER any approval prompt: the user answers in the
        # terminal, which makes the terminal frontmost — the approved
        # keystroke must not land there (P1-2 for the instant path).
        if needs_target and not args.background:
            how = focus.bring_to_front(front, input_pid) if front else None
            if how is None or focus.frontmost_pid(front) != input_pid:
                print(f"  refused: {c.raw} — could not refocus "
                      f'"{args.app}" before input')
                ok_all = False
                continue
        ok, obs = act.execute(c, [])
        print(f"  {'ok' if ok else 'FAIL'}: {c.raw} — {obs}")
        ok_all = ok_all and ok
    return 0 if ok_all else 1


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
    p.add_argument("--background", metavar="APP",
                   help="control only APP without activating it; system "
                        "shortcuts (cmd+space, cmd+tab) are refused")
    p.add_argument("--app", metavar="APP", default=None,
                   help="instant commands only: focus APP before typing/keys")
    p.add_argument("--work-dir", default=None,
                   help="directory for captured frames (default: tempdir)")
    p.add_argument("--replay", default=None, metavar="DIR",
                   help="play back images from DIR instead of live capture")
    p.add_argument("--history", action="store_true",
                   help="list recent runs and exit")
    p.add_argument("--notes-file", default=None, metavar="PATH",
                   help="per-app notes JSON (default ~/.config/desktop-agent/notes.json)")
    p.add_argument("--tasks-file", default=None, metavar="PATH",
                   help="run history JSONL (default ~/.config/desktop-agent/tasks.jsonl)")
    p.add_argument("--fake-planner", default=None, metavar="FILE|TEXT",
                   help="canned planner response (test hook)")
    p.add_argument("--fake-decider", default=None, metavar="JSON",
                   help='canned decider answers, e.g. \'{"done":0.9}\' (test hook)')
    return p


def main() -> int:
    args = _parser().parse_args()
    _set_env_flag(args)
    if args.doctor:
        return doctor()
    if args.history:
        from . import tasks
        runs = tasks.list_runs()
        if not runs:
            print("no runs recorded yet")
            return 0
        for r in runs:
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(r.get('ts', 0)))}"
                  f"  {r.get('status', '?'):12} steps={r.get('steps', 0)}"
                  f"  {r.get('goal', '')[:70]}")
        return 0
    if not args.goal:
        _parser().error("goal is required unless --doctor is given")
    if args.max_steps < 1:
        _parser().error("--max-steps must be >= 1")

    if args.replay:
        from . import capture
        try:
            capture.set_frame_source(capture.ReplaySource(args.replay))
        except ValueError as e:
            _parser().error(str(e))
        _log(f"replay mode: {args.replay}")

    if args.background:
        if args.replay:
            from . import act
            act.clear_target_pid()
            _log("background target resolution skipped during replay")
        else:
            try:
                pid = _resolve_background_target(args.background)
            except Exception as e:  # noqa: BLE001
                pid = None
                _log(f"background target resolution failed: {e}")
            if pid is None:
                print(f'[main] background app not running: "{args.background}"',
                      file=sys.stderr)
                return 1
            _log(f'background target "{args.background}" pid={pid}')

    # Instant commands skip the planner entirely.
    rc = _run_instant(args.goal, args)
    if rc is not None:
        if args.background:
            from . import act
            act.clear_target_pid()
        return rc

    from . import brain
    _log(f"running (press F13 to stop; DESKTOP_STOP_KEY to change)")
    result = brain.run_task(args.goal, dry_run=args.dry_run,
                            max_steps=args.max_steps,
                            work_dir=args.work_dir,
                            background_app=args.background)
    status = result.get("status", "aborted")
    steps = result.get("steps", 0)
    history = result.get("history") or []
    mode = " (dry-run)" if args.dry_run else ""
    print(f"\n== result{mode}: status={status} steps={steps} ==")
    for entry in history[-10:]:
        print(f"  {entry}")
    try:
        from . import tasks
        tasks.record_run(args.goal, status, steps, history)
    except Exception:  # noqa: BLE001
        pass
    _log("done")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
