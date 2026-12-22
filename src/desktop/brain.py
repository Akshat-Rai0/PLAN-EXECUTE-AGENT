"""Brain: orchestrates the desktop-agent core loop.

capture → ax_tree → planner → parse → safety → precondition → execute →
conditional decider → repeat. See MEGAPLAN.md "Core loop" for semantics.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from typing import Any

from . import (ax_tree, capture, decide, focus, host, input_monitor, mapping,
               notes, planner, safety, terminal)
from .decide import Question
from .elements import AX_PROMPT_MAX_CHARS, cap_whole_lines
from .input_monitor import InputMonitor
from .planner import PlannerExhausted
from .safety import Command, Risk

MAX_HISTORY = 15
MAX_ACTIONS_PER_BATCH = 5
DONE_THRESHOLD = 0.7
ANOMALY_THRESHOLD = 0.6
MAX_CONSECUTIVE_FAILED = 3
# Task-level done check after a batch that acted but didn't say done —
# freefall's early_done_threshold: the planner is weak at declaring
# victory, the decider (which sees the screenshot) is not.
EARLY_DONE_THRESHOLD = 0.8
# Verbs that can repeat-pointlessly; `wait` neither repeats nor resets.
_REPEATABLE = {"click_el", "click_xy", "double_el", "double_xy",
               "right_el", "right_xy", "drag", "type", "key", "scroll",
               "open"}
_INPUT_COMMANDS = {"click_el", "click_xy", "double_el", "double_xy",
                   "right_el", "right_xy", "drag", "hold", "release",
                   "type", "key", "scroll"}


def _log(msg: str) -> None:
    print(f"[brain] {msg}", file=sys.stderr)


def _hist(history: list[str], entry: str) -> None:
    history.append(entry[:300])
    if len(history) > MAX_HISTORY:
        del history[:-MAX_HISTORY]


def _metrics_snapshot(m: dict) -> dict:
    """Compact run metrics for eval/benchmark reporting."""
    return {
        "elapsed_ms": round((time.monotonic() - m["t0"]) * 1000, 1),
        "planner_calls": m["planner_calls"],
        "decider_calls": m["decider_calls"],
        "planner_ms": list(m["planner_ms"]),
        "decider_ms": list(m["decider_ms"]),
    }


def _load_act() -> Any:
    """Lazy import of act.py — it may not exist yet or may fail to import."""
    try:
        from . import act
        return act
    except Exception as e:  # noqa: BLE001 — any import failure = unavailable
        _log(f"act.py unavailable ({type(e).__name__}: {e})")
        return None


def _wait_for_user(monitor: InputMonitor) -> None:
    """Block while the user is active; never counts as a step."""
    if not monitor.user_active:
        return
    _log("user input detected — pausing until idle")
    while monitor.user_active:
        monitor.wait_if_paused(0.5)
    _log("user idle — resuming")


def _prompt_target_pid(background: bool, target_pid: int | None) -> int | None:
    if background:
        return target_pid
    return focus.frontmost_pid()


def _input_target_pid(background: bool,
                      target_pid: int | None) -> int | None:
    if background:
        return target_pid
    return focus.frontmost_pid()


def _input_target_is_host(background: bool, target_pid: int | None,
                          cmd_name: str) -> bool:
    if cmd_name not in _INPUT_COMMANDS:
        return False
    return host.is_host_pid(_input_target_pid(background, target_pid))


_COORD_TARGET_VERBS = {"click_xy", "double_xy", "right_xy", "drag",
                       "hold", "release"}
_HIT_SETTLE_TIMEOUT_S = 1.5
_HIT_POLL_S = 0.15


def _coordinate_hit_point(cmd: Command) -> tuple[float, float] | None:
    """Display-point (x, y) a coordinate verb lands on, or None."""
    name = cmd.name
    if name in ("click_xy", "double_xy", "right_xy"):
        if len(cmd.args) < 2:
            return None
        try:
            return float(cmd.args[0]), float(cmd.args[1])
        except ValueError:
            return None
    if name == "drag":
        if len(cmd.args) < 4:
            return None
        try:
            return float(cmd.args[2]), float(cmd.args[3])
        except ValueError:
            return None
    if name in ("hold", "release"):
        return _cursor_pos()
    return None


def _chain_owner_pids(chain) -> set[int]:
    return {el.pid for el in chain
            if isinstance(getattr(el, "pid", None), int)}


def _usable_hit_chain(chain, expected_pid: int | None):
    """Drop hit chains that provably belong to another app.

    element_chain returns whatever is physically at the point — on a
    multi-Space desktop that can be a different app's window even when
    the target's AX frame covers the same coordinates. A foreign-owned
    chain must classify as unknown (approval) and must never execute.
    Elements without a readable owner pid are kept: they cannot prove
    the hit is foreign.
    """
    if not chain or expected_pid is None:
        return chain
    owners = _chain_owner_pids(chain)
    if owners and expected_pid not in owners:
        return []
    return chain


def _settled_hit_targets(x: float, y: float, expected_pid: int,
                         timeout_s: float | None = None):
    """Poll the hit test until it reflects the expected app.

    Activating an app on another Space is asynchronous: lsappinfo reports
    it frontmost before the Space transition finishes, so a single hit
    test can see the outgoing Space's elements or nothing. Poll until the
    chain is usable, foreign, or time expires.

    Returns (chain, state): "hit" (usable chain), "empty" (repeatedly
    nothing there), or "foreign" (another app owns the point).
    """
    if timeout_s is None:
        timeout_s = _HIT_SETTLE_TIMEOUT_S
    deadline = time.monotonic() + timeout_s
    chain = []
    state = "empty"
    while True:
        try:
            chain = ax_tree.element_chain(x, y) or []
        except Exception:  # noqa: BLE001
            chain = []
        if chain:
            owners = _chain_owner_pids(chain)
            if not owners or expected_pid in owners:
                return chain, "hit"
            state = "foreign"
        else:
            state = "empty"
        if time.monotonic() >= deadline:
            return chain, state
        time.sleep(_HIT_POLL_S)


def _point_in_app_window(x: float, y: float, pid: int) -> bool:
    """True when (x, y) falls inside one of pid's AX window frames.

    Last-resort check for apps (e.g. Chromium) whose web content does not
    answer AXUIElementCopyElementAtPosition: an empty hit chain is only
    acceptable when the point is verifiably inside the target's window.
    """
    try:
        for wx, wy, ww, wh in ax_tree.window_frames(pid):
            if wx <= x < wx + ww and wy <= y < wy + wh:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _targets_for_command(cmd: Command, tree: list, background: bool,
                         target_pid: int | None,
                         expected_pid: int | None = None):
    """Elements a command will land on, for target-aware risk screening.

    Returns None when the command has no target set (caller falls back to
    static classification). An empty list means "we looked and found nothing"
    — classify() treats that as unknown and asks. `expected_pid` is the app
    the input is meant for; hit chains owned by a different pid collapse
    to the same empty/unknown result.
    """
    name = cmd.name
    pid = target_pid if background else None
    if name in ("click_el", "double_el", "right_el"):
        if not cmd.args:
            return None
        el = ax_tree.resolve_element(tree, cmd.args[0])
        return [el] if el is not None else None
    if name in _COORD_TARGET_VERBS:
        point = _coordinate_hit_point(cmd)
        if point is None:
            return [] if name in ("hold", "release") else None
        chain = ax_tree.element_chain(point[0], point[1], pid=pid)
        return _usable_hit_chain(chain, expected_pid)
    if name == "key":
        combo = safety._key_combo(cmd)
        if (combo is None or combo.key not in ("return", "space")
                or "command" in combo.modifiers):
            return None
        targets = []
        info = ax_tree.focused_element_info(pid=pid)
        if info is not None:
            targets.append(info)
        button = ax_tree.default_button_info(pid=pid)
        if button is not None:
            targets.append(button)
        return targets
    return None


def _resume_after_prompt(monitor: InputMonitor, act: Any, cmd: Command | None,
                         pid: int | None, *, history: list[str], step: int
                         ) -> tuple[bool, Any]:
    """After a terminal prompt, put the target app back in front.

    Returns (ok, fresh_tree). Any failure is fail-closed: the caller must not
    send the pending keyboard/pointer input.
    """
    if pid is None:
        _hist(history, f"step{step} refused: no target pid before prompt")
        return False, None
    try:
        monitor.wait_if_paused(0.2)
        _wait_for_user(monitor)
    except Exception:  # noqa: BLE001
        pass
    if monitor.user_active:
        _hist(history, f"step{step} refused: user still active after prompt")
        return False, None

    front = focus.make_front_app()
    if front is None:
        _hist(history, f"step{step} refused: front-app reader unavailable")
        return False, None
    how = focus.bring_to_front(front, pid)
    if how is None:
        _hist(history, f"step{step} refused: could not refocus pid {pid}")
        return False, None

    try:
        fresh_tree = ax_tree.get_ax_tree(pid=pid)
    except Exception as e:  # noqa: BLE001
        _hist(history, f"step{step} refused: AX refresh failed: {e}")
        return False, None
    if act is None or cmd is None:
        return True, fresh_tree
    try:
        pre_ok, pre_msg = act.precondition_ok(
            cmd, fresh_tree, expected=getattr(cmd, "expected", None))
    except Exception as e:  # noqa: BLE001
        pre_ok, pre_msg = False, f"precondition error: {e}"
    if not pre_ok:
        _hist(history, f"step{step} refused: post-prompt precondition "
                      f"failed: {pre_msg}")
        return False, None
    return True, fresh_tree


def _settle(frame, work_dir: str, timeout: float = 1.5):
    """Poll captures until the screen differs from `frame` or timeout.
    Returns the newest Frame (freefall's app-response wait)."""
    deadline = time.monotonic() + timeout
    latest = frame
    while time.monotonic() < deadline:
        try:
            latest = capture.capture_frame(work_dir)
        except Exception:  # noqa: BLE001
            break
        if capture.frames_differ(frame, latest):
            return latest
        time.sleep(0.2)
    return latest


def _settle_ax(pre_hash: str, pid: int, timeout: float = 1.5) -> bool:
    """Wait for the target app's AX snapshot to respond to an action."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            tree = ax_tree.get_ax_tree(pid=pid)
            if ax_tree.snapshot_hash(tree) != pre_hash:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.2)
    return False


def _type_landed(cmd: Command, pid: int | None = None) -> bool | None:
    """Post-type verification via AX: does the typed text appear in a text
    element's value? True=confirmed, False=text fields exist but snippet
    absent, None=inconclusive (no AX text fields / AX unavailable)."""
    snippet = (cmd.args[0] if cmd.args else "").strip()[:20]
    if not snippet:
        return None
    try:
        tree = ax_tree.get_ax_tree(pid=pid)
    except Exception:  # noqa: BLE001
        return None
    text_roles = {"AXTextArea", "AXTextField", "AXSearchField",
                  "AXComboBox"}
    saw_field = False
    for el in tree:
        if el.role in text_roles:
            saw_field = True
            # AXValue holds the actual field content; title is the
            # placeholder/label. Verify against the value when present.
            text = getattr(el, "value", "") or getattr(el, "title", "") or ""
            if snippet.lower() in text.lower():
                return True
    return False if saw_field else None


def _cursor_pos() -> tuple[float, float] | None:
    try:
        from Quartz import CGEventCreate, CGEventGetLocation
        # CGEventGetLocation(None) always returns (0,0) — it needs a real
        # event object; CGEventCreate(None) makes a cursor-state event.
        p = CGEventGetLocation(CGEventCreate(None))
        return (p.x, p.y)
    except Exception:  # noqa: BLE001
        return None


def _parse_batch(raw: str) -> tuple[str, list[Command]]:
    """Split planner text into expected_outcome + ordered commands."""
    expected = ""
    cmds: list[Command] = []
    for line in raw.splitlines():
        cmd = safety.parse_command(line)
        if cmd is None:
            continue
        if cmd.name == "expected":
            expected = cmd.args[0] if cmd.args else ""
            continue
        cmds.append(cmd)
    return expected, cmds


_ELEMENT_VERBS = {"click_el", "double_el", "right_el"}


def _stamp_element_expectations(cmds: list[Command], tree: list) -> None:
    """Record the planning-time element for *_el verbs on each Command.

    `expected` is the AXElement the planner saw, or False when the ref did
    not resolve — execution must then fail closed instead of clicking whatever
    the ref happens to match later.
    """
    for cmd in cmds:
        cmd.expected = None
        if cmd.name in _ELEMENT_VERBS and cmd.args:
            try:
                cmd.expected = ax_tree.resolve_element(tree, cmd.args[0])
            except Exception:  # noqa: BLE001
                cmd.expected = None
            if cmd.expected is None:
                cmd.expected = False


# Coordinate verbs whose args are screenshot pixels in the planner's space.
# Pairs are (x_index, y_index) into cmd.args.
_COORD_PAIRS = {
    "click_xy": [(0, 1)],
    "double_xy": [(0, 1)],
    "right_xy": [(0, 1)],
    "drag": [(0, 1), (2, 3)],
}


def _convert_coords_to_points(cmds: list[Command], shot_w: int,
                              shot_h: int,
                              bounds) -> set[int]:
    """Rewrite coordinate args from screenshot pixels to display points.

    Returns the ids of commands whose points land off the main display (or
    that cannot be converted); the caller drops them — fail closed.
    """
    bad: set[int] = set()
    for cmd in cmds:
        pairs = _COORD_PAIRS.get(cmd.name)
        if not pairs:
            continue
        if bounds is None:
            bad.add(id(cmd))
            continue
        try:
            vals = [float(a) for a in cmd.args]
        except (TypeError, ValueError):
            bad.add(id(cmd))
            continue
        new_args = list(cmd.args)
        ok = True
        for xi, yi in pairs:
            if xi >= len(vals) or yi >= len(vals):
                ok = False
                break
            pt = mapping.shot_to_points(vals[xi], vals[yi],
                                         shot_w, shot_h, bounds)
            if pt is None:
                ok = False
                break
            new_args[xi] = f"{pt[0]:.1f}"
            new_args[yi] = f"{pt[1]:.1f}"
        if not ok:
            bad.add(id(cmd))
            continue
        cmd.args = new_args
        cmd.raw = cmd.name + (" " + " ".join(new_args) if new_args else "")
    return bad


def _done_question() -> Question:
    """Task-level verification (freefall step_done): asks about the GOAL,
    not just the batch's expected outcome."""
    return Question("done", "noul",
                    "Is the user's goal fully achieved on screen? "
                    "Judge from the screenshot and AX elements.")


def _done_verdict(done_emitted: bool, done_ans) -> str | None:
    """Classify the decider's done answer.

    Returns "done" (verified), "unverified" (planner claimed done but there
    is no real verdict — every provider down), "rejected" (verifier said
    no), or None (no claim and no confirmation).
    """
    prob = getattr(done_ans, "probability", None) if done_ans is not None else None
    if prob is not None and prob > DONE_THRESHOLD:
        return "done"
    if done_emitted and prob is None:
        return "unverified"
    if done_emitted:
        return "rejected"
    return None


def _decider_questions() -> list[Question]:
    return [
        _done_question(),
        Question("anomaly", "noul",
                 "Did something unexpected appear (dialog, login wall, error)?"),
        Question("needs_user", "choice",
                 "Does the agent need the user?",
                 options=["none", "approval", "login/captcha", "stuck"]),
    ]


def _decider_ax_text(tree: list) -> str:
    """AX summary for the decider, capped on whole lines like the planner."""
    return cap_whole_lines(ax_tree.element_summary(tree),
                           AX_PROMPT_MAX_CHARS)


def _ask_human(prompt: str) -> str:
    try:
        print(f"\n[brain] {prompt}", file=sys.stderr)
        terminal.discard_typeahead()
        return input("you: ")
    except (EOFError, KeyboardInterrupt, OSError):
        print(file=sys.stderr)
        return ""


def _approval_answer_yes(answer: str) -> bool:
    """Only an explicit y/yes continues; anything else stops the task."""
    return answer.strip().lower() in {"y", "yes"}


def run_task(goal: str, *, dry_run: bool = False,
             max_steps: int = 25, work_dir: str | None = None,
             background_app: str | None = None,
             monitor: InputMonitor | None = None) -> dict:
    """Run the agent loop. Returns a status dict; never raises."""
    work_dir = work_dir or tempfile.mkdtemp(prefix="desktop-agent-")
    history: list[str] = []
    steps = 0
    status: str | None = None
    consecutive_failed = 0
    # Repeated-step guard (ported from freefall brain/loop.py): the action
    # raws of the last step that acted, the current step's so far, and how
    # many steps in a row repeated them with no screen change.
    prev_batch: list[str] = []
    turn_actions: list[str] = []
    repeat_streak = 0
    repeat_blocked = 0
    replans = 0
    MAX_REPLANS = 3
    background = bool(background_app)
    target_pid: int | None = None
    metrics = {"t0": time.monotonic(), "planner_calls": 0,
               "planner_ms": [], "decider_calls": 0, "decider_ms": []}

    if monitor is None:
        monitor = InputMonitor()
    monitor.start()
    monitor.clear_stop()  # don't inherit a stop keypress from a prior run
    # The CGEventTap is created on the monitor thread — wait briefly for it
    # before deciding availability, otherwise we warn on a startup race.
    for _ in range(20):
        if monitor.available:
            break
        time.sleep(0.05)
    act = _load_act()
    if act is not None:
        hook = getattr(act, "set_synthetic_hook", None)
        if callable(hook):
            try:
                hook(monitor.note_synthetic)
            except Exception as e:  # noqa: BLE001
                _log(f"set_synthetic_hook failed: {e}")
    if not monitor.available:
        _log("input monitor unavailable (no Accessibility permission?) — "
             "pause-on-input disabled")

    if act is not None and background:
        try:
            act.clear_target_pid()
        except Exception:  # noqa: BLE001
            pass
        if capture.is_replay():
            # Replay has no live target process. Keep background policy and
            # refusal behavior, while allowing deterministic headless tests.
            _log("background target resolution skipped during replay")
        else:
            target_pid = ax_tree.resolve_background_pid(
                background_app,
                lambda name: act._open_app(name, background=True))
            if target_pid is not None:
                act.set_target_pid(target_pid)
                _log(f'background target "{background_app}" pid={target_pid}')

    try:
        if act is None and not dry_run:
            _hist(history, "act.py unavailable — cannot execute commands")
            return {"status": "aborted", "steps": steps, "history": history,
                    "metrics": _metrics_snapshot(metrics)}
        if background and not capture.is_replay() and target_pid is None:
            _hist(history, f'background target unavailable: "{background_app}"')
            return {"status": "needs_user", "steps": steps, "history": history,
                    "metrics": _metrics_snapshot(metrics)}

        # P4-5: the early-done decider call is read-only, so it runs on a
        # daemon thread while the NEXT plan_next call is in flight (freefall
        # overlaps verification with planning). The verdict is joined before
        # any command from the new plan may execute; if done, the fresh plan
        # is discarded — which is why a successful task can cost one extra
        # planner call.
        pending_early = None  # (thread, result_box, step_submitted)

        while steps < max_steps and status is None:
            # -- pause-on-input gate (not counted as a step) ---------------
            if not background:
                monitor.wait_if_paused(0.2)
                _wait_for_user(monitor)
                if monitor.user_active:
                    continue
            if monitor.stop_requested:
                _hist(history, f"step{steps + 1} emergency stop key pressed")
                _log("emergency stop requested")
                status = "stopped"
                break

            if (background and target_pid is not None
                    and ax_tree.pid_for_app(background_app) != target_pid):
                _hist(history, f'background target exited or changed: "{background_app}"')
                status = "needs_user"
                break

            steps += 1
            step = steps

            # -- capture + AX snapshot ------------------------------------
            try:
                frame = capture.capture_frame(work_dir)
            except Exception as e:  # noqa: BLE001
                _hist(history, f"step{step} capture failed: {e}")
                consecutive_failed += 1
                if consecutive_failed > MAX_CONSECUTIVE_FAILED:
                    status = "stuck"
                continue
            shot_bounds = mapping.display_bounds()
            try:
                tree = ax_tree.get_ax_tree(pid=target_pid if background else None)
                if shot_bounds is not None:
                    def _shot_box(x, y, w, h):
                        return mapping.points_to_shot(
                            x, y, w, h, frame.width, frame.height,
                            shot_bounds)
                    ax_text = ax_tree.element_summary(tree, map_box=_shot_box)
                else:
                    ax_text = ax_tree.element_summary(tree)
                pre_hash = ax_tree.snapshot_hash(tree)
                pre_focus = ax_tree.focused_element_info(
                    pid=target_pid if background else None)
            except Exception as e:  # noqa: BLE001
                tree, ax_text, pre_hash = [], "", ""
                pre_focus = None
                _hist(history, f"step{step} ax_tree failed: {e}")

            # -- planner ---------------------------------------------------
            try:
                app_name = background_app if background else ax_tree.get_focused_app()
                app_note = notes.note_for_app(app_name)
            except Exception:  # noqa: BLE001
                app_note = None
            plan_t0 = time.monotonic()
            try:
                raw = planner.plan_next(goal, history, ax_text, frame.path,
                                        step, cursor=(None if background else _cursor_pos()),
                                        app_note=app_note,
                                        background_app=background_app if background else None,
                                        shot_size=(frame.width, frame.height))
            except PlannerExhausted as e:
                _hist(history, f"step{step} planner exhausted: {e}")
                status = "stuck"
                break
            except Exception as e:  # noqa: BLE001
                _hist(history, f"step{step} planner error: {type(e).__name__}: {e}")
                consecutive_failed += 1
                if consecutive_failed > MAX_CONSECUTIVE_FAILED:
                    status = "stuck"
                continue
            finally:
                metrics["planner_calls"] += 1
                metrics["planner_ms"].append(
                    round((time.monotonic() - plan_t0) * 1000, 1))

            # -- early-done verdict from the previous step -----------------
            # The decider ran concurrently with this plan_next call. Join it
            # now — no command from the new plan may run before the verdict.
            # If the goal is already done, discard the plan and stop.
            if pending_early is not None:
                p_thread, p_box, p_step = pending_early
                pending_early = None
                p_thread.join()
                p_prob = p_box.get("probability")
                if p_prob is not None and p_prob >= EARLY_DONE_THRESHOLD:
                    _hist(history, f"step{step} early done verified "
                                  f"(p={p_prob:.2f}, checked during planning)")
                    _log(f"step {step} early done verified p={p_prob:.2f}")
                    status = "done"
                    break
                if "error" in p_box:
                    _hist(history, f"step{p_step} early-decider error: "
                                  f"{p_box['error']}")

            # -- stale-plan check (freefall _replan_watch, synchronous) ----
            # The screen may have changed while the planner was thinking
            # (user acted, a dialog popped). If it did and we didn't cause
            # it, discard this batch and replan on the fresh frame.
            if (not dry_run and not capture.is_replay()
                    and replans < MAX_REPLANS):
                try:
                    if background:
                        mid_tree = ax_tree.get_ax_tree(pid=target_pid)
                        state_changed = ax_tree.snapshot_hash(mid_tree) != pre_hash
                    else:
                        mid = capture.capture_frame(work_dir)
                        state_changed = capture.frames_differ(frame, mid)
                    if state_changed:
                        replans += 1
                        _hist(history, f"step{step} screen changed during "
                                      "planning — replanning on fresh frame")
                        _log(f"step {step} replan ({replans}/{MAX_REPLANS})")
                        continue
                except Exception:  # noqa: BLE001
                    pass

            expected_outcome, cmds = _parse_batch(raw)
            if expected_outcome:
                _hist(history, f"step{step} EXPECTED: {expected_outcome}")
                _log(f"step {step} expected: {expected_outcome}")
            _stamp_element_expectations(cmds, tree)
            bad_coords = _convert_coords_to_points(
                cmds, frame.width, frame.height, shot_bounds)
            if bad_coords:
                kept = []
                for c in cmds:
                    if id(c) in bad_coords:
                        _hist(history, f"step{step} {c.raw} → refused: "
                                      "coordinates off the main display")
                        _log(f"step {step} refused off-display coords: {c.raw}")
                    else:
                        kept.append(c)
                cmds = kept

            # -- execute batch ---------------------------------------------
            done_emitted = False
            ask_emitted = False
            click_executed = False
            batch_failed = False
            executed: list[str] = []
            action_count = 0
            turn_actions = []
            repeat_blocked = 0
            i = 0
            while i < len(cmds):
                if monitor.stop_requested:
                    _hist(history, f"step{step} emergency stop key pressed")
                    _log("emergency stop requested")
                    status = "stopped"
                    break
                cmd = cmds[i]
                i += 1

                if cmd.name == "done":
                    done_emitted = True
                    _hist(history, f"step{step} done")
                    _log(f"step {step} planner emitted done")
                    break
                if cmd.name == "done_batch":
                    _hist(history, f"step{step} done_batch")
                    break
                if cmd.name == "ask_user":
                    ask_emitted = True
                    q = cmd.args[0] if cmd.args else ""
                    if dry_run:
                        _hist(history, f"step{step} [dry-run] would ask user: {q}")
                    else:
                        prompt_pid = _prompt_target_pid(background, target_pid)
                        ans = _ask_human(f"agent asks: {q}")
                        _hist(history,
                              f"step{step} ask_user → user said: {ans[:200]}")
                        resumed, _ = _resume_after_prompt(
                            monitor, act, None, prompt_pid,
                            history=history, step=step)
                        if not resumed:
                            status = "needs_user"
                    break  # replan with the answer / fresh screen

                # action command
                if action_count >= MAX_ACTIONS_PER_BATCH:
                    _hist(history, f"step{step} batch cap ({MAX_ACTIONS_PER_BATCH})")
                    break

                if not dry_run and cmd.name in _INPUT_COMMANDS:
                    dest_pid = _input_target_pid(background, target_pid)
                    if background:
                        blocked = dest_pid is not None and host.is_host_pid(dest_pid)
                    else:
                        blocked = (host.is_host_pid(dest_pid)
                                   or (dest_pid is None
                                       and focus.make_front_app() is not None))
                    if blocked:
                        _hist(history, f"step{step} {cmd.raw} → refused: "
                                      "input target is the host app")
                        _log(f"step {step} refused host input: {cmd.raw}")
                        batch_failed = True
                        break

                if background and safety.is_global_shortcut(cmd):
                    _hist(history, f"step{step} {cmd.raw} → refused: "
                                  "background mode (system shortcut)")
                    _log(f"step {step} refused system shortcut: {cmd.raw}")
                    batch_failed = True
                    break  # refuse the remainder of this planner turn

                if (background and cmd.name == "open" and cmd.args
                        and not ax_tree.same_app_name(
                            cmd.args[0].strip('"').strip("'"), background_app)):
                    _hist(history, f"step{step} {cmd.raw} → refused: "
                                  "background mode only allows the target app")
                    _log(f"step {step} refused non-target app open: {cmd.raw}")
                    batch_failed = True
                    break

                # repeated-step guard: skip a mutating command that would
                # start a third identical run of the previous step's actions
                if cmd.name in _REPEATABLE:
                    turn_actions.append(cmd.raw)
                    if (repeat_streak >= 1
                            and turn_actions == prev_batch[:len(turn_actions)]):
                        _hist(history, f"step{step} {cmd.raw} → "
                                      "skipped: repeated action")
                        _log(f"step {step} skipped repeated: {cmd.raw}")
                        repeat_blocked += 1
                        continue

                if not background:
                    monitor.wait_if_paused(0.2)

                # precondition recheck against CURRENT AX state — the tree
                # captured at step start may be stale after prior actions.
                fresh_tree = tree
                if act is not None:
                    try:
                        fresh_tree = ax_tree.get_ax_tree(
                            pid=target_pid if background else None)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        pre_ok, pre_msg = act.precondition_ok(
                            cmd, fresh_tree,
                            expected=getattr(cmd, "expected", None))
                    except Exception as e:  # noqa: BLE001
                        pre_ok, pre_msg = False, f"precondition error: {e}"
                    if not pre_ok:
                        _hist(history, f"step{step} {cmd.raw} → "
                                      f"precondition failed: {pre_msg}")
                        _log(f"step {step} precondition failed: {pre_msg}")
                        batch_failed = True
                        break  # abort batch → next planner call

                classify_targets = None
                if act is not None and not dry_run:
                    try:
                        classify_targets = _targets_for_command(
                            cmd, fresh_tree, background, target_pid,
                            expected_pid=_input_target_pid(
                                background, target_pid))
                    except Exception:  # noqa: BLE001
                        classify_targets = []
                risk = safety.classify(
                    cmd, fresh_tree if act is not None else tree,
                    pid=target_pid if background else None,
                    targets=classify_targets)
                if risk is Risk.BLOCKED:
                    _hist(history, f"step{step} {cmd.raw} → BLOCKED by safety")
                    _log(f"step {step} blocked: {cmd.raw}")
                    continue  # never executes
                if risk is Risk.NEEDS_APPROVAL:
                    if dry_run:
                        _hist(history, f"step{step} {cmd.raw} → "
                                      "would need approval (dry-run)")
                        continue
                    prompt_pid = _prompt_target_pid(background, target_pid)
                    if prompt_pid is None:
                        _hist(history, f"step{step} {cmd.raw} → refused: "
                                      "no target pid before prompt")
                        batch_failed = True
                        break
                    if not safety.approval_prompt(cmd):
                        _hist(history, f"step{step} {cmd.raw} → approval denied")
                        continue
                    resumed, resumed_tree = _resume_after_prompt(
                        monitor, act, cmd, prompt_pid,
                        history=history, step=step)
                    if not resumed:
                        _hist(history, f"step{step} {cmd.raw} → refused: "
                                      "target not restored after prompt")
                        batch_failed = True
                        break
                    if resumed_tree is not None:
                        fresh_tree = resumed_tree
                    post_targets = None
                    verified_blind = False
                    coord_point = _coordinate_hit_point(cmd)
                    try:
                        if coord_point is not None:
                            # The approval prompt just stole focus; the
                            # target's Space transition may still be
                            # running. Poll the hit test until it reflects
                            # the approved app instead of trusting one
                            # snapshot taken mid-animation.
                            chain, hstate = _settled_hit_targets(
                                coord_point[0], coord_point[1], prompt_pid)
                            if hstate == "foreign":
                                _hist(history, f"step{step} {cmd.raw} → "
                                              "refused: hit target belongs "
                                              "to another app")
                                _log(f"step {step} refused foreign target: "
                                     f"{cmd.raw}")
                                batch_failed = True
                                break
                            if hstate == "empty":
                                if (_point_in_app_window(
                                        coord_point[0], coord_point[1],
                                        prompt_pid)
                                        and focus.frontmost_pid()
                                        == prompt_pid):
                                    # The app owns the window but exposes
                                    # no AX element at the point (e.g.
                                    # Chromium web content). Approval
                                    # already covered this click.
                                    verified_blind = True
                                    post_targets = []
                                else:
                                    _hist(history, f"step{step} {cmd.raw} → "
                                                  "refused: target unknown "
                                                  "after refocus")
                                    _log(f"step {step} refused unknown "
                                         f"target: {cmd.raw}")
                                    batch_failed = True
                                    break
                            else:
                                post_targets = chain
                        else:
                            post_targets = _targets_for_command(
                                cmd, fresh_tree, background, target_pid)
                    except Exception:  # noqa: BLE001
                        post_targets = []
                    risk = safety.classify(
                        cmd, fresh_tree,
                        pid=target_pid if background else prompt_pid,
                        targets=post_targets)
                    if risk is Risk.BLOCKED:
                        _hist(history, f"step{step} {cmd.raw} → BLOCKED by safety")
                        _log(f"step {step} blocked after refocus: {cmd.raw}")
                        continue
                    if (risk is Risk.NEEDS_APPROVAL and post_targets == []
                            and not verified_blind):
                        _hist(history, f"step{step} {cmd.raw} → refused: "
                                      "target unknown after refocus")
                        _log(f"step {step} refused unknown target: {cmd.raw}")
                        batch_failed = True
                        break

                # Only commands that will actually run consume batch slots —
                # BLOCKED/denied commands are skipped above without counting.
                action_count += 1

                if dry_run:
                    _hist(history, f"step{step} [dry-run] would execute: {cmd.raw}")
                    _log(f"step {step} [dry-run] would execute: {cmd.raw}")
                    executed.append(cmd.raw)
                    if safety.is_layout_changing(cmd):
                        break
                    continue

                try:
                    ok, obs = act.execute(cmd, fresh_tree)
                except Exception as e:  # noqa: BLE001
                    ok, obs = False, f"executor error: {e}"
                obs = (obs or "")[:200]
                # Post-type verification: CGEvent posting succeeding does
                # NOT mean the text landed (focus may be elsewhere). Check
                # the AX tree before claiming ok.
                if ok and cmd.name == "type":
                    time.sleep(0.15)
                    landed = _type_landed(
                        cmd, pid=target_pid if background else None)
                    if landed is False:
                        ok = False
                        obs = ("type unverified: text not found in AX tree")
                    elif landed is True:
                        obs += " (verified in AX)"
                _hist(history, f"step{step} {cmd.name} "
                              f"{' '.join(cmd.args)} → {'ok' if ok else 'fail'}: {obs}")
                _log(f"step {step} {cmd.name} → {'ok' if ok else 'fail'}: {obs[:80]}")
                executed.append(cmd.raw)
                if cmd.name in ("click_el", "click_xy", "double_el",
                                "double_xy", "right_el", "right_xy", "drag"):
                    click_executed = True
                if not ok:
                    if (background and target_pid is not None
                            and ax_tree.pid_for_app(background_app) != target_pid):
                        _hist(history, f'background target exited or changed: "{background_app}"')
                        status = "needs_user"
                    batch_failed = True
                    break  # batch incomplete → planner replans
                if safety.is_layout_changing(cmd):
                    break  # batch ends after a layout-changing action

            if status is not None:
                break

            if not executed and not done_emitted and not ask_emitted:
                batch_failed = True

            # -- post-batch frame: anomaly + repeat guard + decider --------
            # _settle waits for the screen to react (freefall app-response
            # wait) so the decider/planner see the RESULT, not a mid-animation
            # frame — this was the done-rejection bug.
            anomaly = False
            moved = False
            latest_frame = frame
            post_tree: list = []
            post_hash = ""
            if executed and not dry_run:
                try:
                    if background:
                        ax_responded = _settle_ax(pre_hash, target_pid)
                        try:
                            latest_frame = capture.capture_frame(work_dir)
                        except Exception:  # noqa: BLE001
                            pass
                        post_tree = ax_tree.get_ax_tree(pid=target_pid)
                        post_hash = ax_tree.snapshot_hash(post_tree)
                        moved = post_hash != pre_hash
                        responded = ax_responded or moved
                    else:
                        post = _settle(frame, work_dir)
                        latest_frame = post
                        moved = capture.frames_differ(frame, post)
                        # A click into a text field legitimately changes ~no
                        # pixels — count AX tree/focus movement as a response
                        # too, or every field-focus click looks anomalous.
                        try:
                            post_tree = ax_tree.get_ax_tree()
                            post_hash = ax_tree.snapshot_hash(post_tree)
                            responded = (moved or post_hash != pre_hash
                                         or ax_tree.focused_element_info()
                                         != pre_focus)
                        except Exception:  # noqa: BLE001
                            responded = moved
                    anomaly = click_executed and not responded
                except Exception:  # noqa: BLE001
                    anomaly = False
                if anomaly:
                    _hist(history, f"step{step} anomaly: screen unchanged after click")
                    _log(f"step {step} anomaly: frame unchanged after click")

            # -- conditional decider ---------------------------------------
            if done_emitted or anomaly or ask_emitted:
                if not post_tree and not dry_run:
                    try:
                        post_tree = ax_tree.get_ax_tree(
                            pid=target_pid if background else None)
                        post_hash = ax_tree.snapshot_hash(post_tree)
                    except Exception:  # noqa: BLE001
                        post_tree, post_hash = [], ""
                state = {
                    "goal": goal,
                    "expected_outcome": expected_outcome,
                    "commands_executed": executed[-10:],
                    "ax_diff": ("unchanged" if post_hash == pre_hash else "changed"),
                    "ax_elements": len(post_tree),
                    "ax_elements_text": _decider_ax_text(post_tree),
                    "history_tail": history[-5:],
                    # internal: decide.py attaches this as image evidence
                    "_screenshot_path": latest_frame.path,
                }
                dec_t0 = time.monotonic()
                try:
                    answers = decide.decide(state, _decider_questions())
                except Exception as e:  # noqa: BLE001
                    answers = {}
                    _hist(history, f"step{step} decider error: {e}")
                finally:
                    metrics["decider_calls"] += 1
                    metrics["decider_ms"].append(
                        round((time.monotonic() - dec_t0) * 1000, 1))

                done_ans = answers.get("done")
                done_prob = getattr(done_ans, "probability", None) or 0.0
                needs_ans = answers.get("needs_user")
                needs_choice = getattr(needs_ans, "choice", None)
                anom_ans = answers.get("anomaly")
                anom_prob = getattr(anom_ans, "probability", None) or 0.0

                verdict = _done_verdict(done_emitted, done_ans)
                if verdict == "done":
                    _hist(history, f"step{step} decider confirmed done "
                                  f"(p={done_prob:.2f})")
                    status = "done"
                    break
                if verdict == "unverified":
                    # Planner claimed done but every decider backend gave no
                    # verdict — freefall's "unverified": don't repeat the
                    # action blindly.
                    _hist(history, f"step{step} done claimed, no decider "
                                  "verdict — unverified")
                    status = "unverified"
                    break
                if verdict == "rejected":
                    # Planner claimed done, verifier disagreed — tell it
                    # explicitly so it doesn't emit `done` again blindly
                    # (freefall feeds the same feedback into the next turn).
                    _hist(history, f"step{step} verifier says NOT done "
                                  f"(p={done_prob:.2f}) — keep going or "
                                  "ask_user")
                    _log(f"step {step} done rejected p={done_prob:.2f}")

                if needs_choice and needs_choice != "none":
                    _log(f"step {step} decider needs_user={needs_choice}")
                    if dry_run:
                        _hist(history, f"step{step} [dry-run] decider would "
                                      f"need user ({needs_choice})")
                    else:
                        prompt_pid = _prompt_target_pid(background, target_pid)
                        ans = _ask_human(
                            f"decider says the agent needs you "
                            f"({needs_choice}). Context: goal={goal!r} "
                            f"expected={expected_outcome!r}. Respond:")
                        _hist(history, f"step{step} needs_user={needs_choice} "
                                      f"→ user said: {ans[:200]}")
                        if needs_choice == "approval":
                            if not _approval_answer_yes(ans):
                                _hist(history, f"step{step} approval "
                                              "declined → needs_user")
                                status = "needs_user"
                                break
                            resumed, _ = _resume_after_prompt(
                                monitor, act, None, prompt_pid,
                                history=history, step=step)
                            if not resumed:
                                status = "needs_user"
                                break
                        else:
                            status = "needs_user"
                            break

                if anom_prob > ANOMALY_THRESHOLD:
                    _hist(history, f"step{step} decider flagged anomaly "
                                  f"(p={anom_prob:.2f}) — replanning")
                    batch_failed = True

            # -- early done verification (concurrent, P4-5) -----------------
            # The planner often fails to say `done` even when the goal is
            # visibly achieved. Submit the read-only decider check on a
            # daemon thread; its verdict is collected after the NEXT
            # plan_next call returns, hiding the decider latency behind
            # planning (freefall does the same with early_done_threshold).
            if (status is None and executed and not dry_run
                    and not done_emitted and not ask_emitted
                    and pending_early is None):
                try:
                    post_tree = ax_tree.get_ax_tree(
                        pid=target_pid if background else None)
                except Exception:  # noqa: BLE001
                    post_tree = []
                estate = {
                    "goal": goal,
                    "expected_outcome": expected_outcome or goal,
                    "commands_executed": list(executed[-10:]),
                    "ax_elements_text": _decider_ax_text(post_tree),
                    "history_tail": list(history[-5:]),
                    "_screenshot_path": latest_frame.path,
                }
                box: dict[str, Any] = {}

                def _early_done_check(state=estate, out=box):
                    t0 = time.monotonic()
                    try:
                        ea = decide.decide(state, [_done_question()])
                        out["probability"] = getattr(
                            ea.get("done"), "probability", None)
                    except Exception as e:  # noqa: BLE001
                        out["error"] = e
                    finally:
                        metrics["decider_calls"] += 1
                        metrics["decider_ms"].append(
                            round((time.monotonic() - t0) * 1000, 1))

                p_thread = threading.Thread(
                    target=_early_done_check, daemon=True)
                p_thread.start()
                pending_early = (p_thread, box, step)

            # -- repeated-step guard bookkeeping ----------------------------
            # A repeat only counts when the screen did NOT change: the same
            # click on a wizard's Next that keeps changing the screen is
            # progress, not being stuck (freefall _after_repeat).
            if turn_actions:
                if turn_actions == prev_batch and not moved:
                    repeat_streak += 1
                else:
                    repeat_streak = 0
                prev_batch = list(turn_actions)
                if repeat_blocked and repeat_blocked == len(turn_actions):
                    repeat_streak += 1  # the skipped copy counts as another run
                    _hist(history, f"step{step} stuck: only repeated the "
                                  f"same actions {repeat_streak} times")
                    status = "stuck"
                    break
                if repeat_streak == 1:
                    _hist(history, f"step{step} note: identical actions as "
                                  "last step had no effect — do something "
                                  "different or ask_user")
                    _log(f"step {step} repeat streak=1 — warned planner")

            # -- consecutive-failure safety cap -----------------------------
            if batch_failed:
                consecutive_failed += 1
            else:
                consecutive_failed = 0
            if consecutive_failed > MAX_CONSECUTIVE_FAILED:
                _hist(history, f"step{step} too many consecutive failed "
                              "batches — giving up")
                status = "stuck"
                break

        if status is None:
            status = "stuck"
            _hist(history, f"max_steps ({max_steps}) reached")

        return {"status": status, "steps": steps, "history": history,
                "metrics": _metrics_snapshot(metrics)}
    except Exception as e:  # noqa: BLE001 — never crash the caller
        _hist(history, f"fatal: {type(e).__name__}: {e}")
        return {"status": "aborted", "steps": steps, "history": history,
                "metrics": _metrics_snapshot(metrics)}
    finally:
        if act is not None:
            try:
                if act.release_all():
                    _log("released held mouse button during cleanup")
            except Exception as e:  # noqa: BLE001
                _log(f"best-effort input release failed: {e}")
            if background:
                try:
                    act.clear_target_pid()
                except Exception:  # noqa: BLE001
                    pass
        try:
            monitor.stop()
        except Exception:  # noqa: BLE001
            pass
