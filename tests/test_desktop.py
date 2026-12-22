"""Tests for src/desktop — the distilled freefall agent.

Safe by design: replay frames + fake planner/decider mean no live screen,
no LLM calls, and no synthetic input events (fixtures only emit `wait`,
which sleeps)."""

import json
import os
import sys
import importlib.util
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.desktop import (capture, decide, instant, notes, planner,  # noqa: E402
                         safety, tasks)
from src.desktop.decide import Question  # noqa: E402

HAS_MAC_AX = (sys.platform == "darwin"
              and importlib.util.find_spec("ApplicationServices") is not None)


def _install_ax_stubs(monkeypatch):
    application_services = types.ModuleType("ApplicationServices")
    for name in (
        "AXUIElementCopyAttributeValue", "AXUIElementCreateApplication",
        "AXUIElementPerformAction", "AXValueGetValue",
    ):
        setattr(application_services, name, lambda *args: None)
    application_services.AXIsProcessTrusted = lambda: True
    application_services.kAXErrorSuccess = 0
    application_services.kAXValueCGPointType = 1
    application_services.kAXValueCGSizeType = 2
    cocoa = types.ModuleType("Cocoa")

    class Workspace:
        @classmethod
        def sharedWorkspace(cls):
            return cls()

        def frontmostApplication(self):
            return None

        def runningApplications(self):
            return []

    cocoa.NSWorkspace = Workspace
    monkeypatch.setitem(sys.modules, "ApplicationServices", application_services)
    monkeypatch.setitem(sys.modules, "Cocoa", cocoa)


# ---------------------------------------------------------------- commands

@pytest.mark.parametrize("line,name,args", [
    ("click_el 3", "click_el", ["3"]),
    ("click_el Save button", "click_el", ["Save button"]),
    ("click_xy 100 200", "click_xy", ["100", "200"]),
    ("double_el 3", "double_el", ["3"]),
    ("double_xy 1 2", "double_xy", ["1", "2"]),
    ("right_el Save", "right_el", ["Save"]),
    ("right_xy 5 6", "right_xy", ["5", "6"]),
    ("drag 0 0 10 10", "drag", ["0", "0", "10", "10"]),
    ("hold mouse", "hold", ["mouse"]),
    ("release mouse", "release", ["mouse"]),
    ("type hello world", "type", ["hello world"]),
    ("key cmd+space", "key", ["cmd+space"]),
    ("scroll 0 5", "scroll", ["0", "5"]),
    ("wait 1.5", "wait", ["1.5"]),
    ("open Safari", "open", ["Safari"]),
    ('open "Visual Studio Code"', "open", ['"Visual Studio Code"']),
    ("done", "done", []),
    ("EXPECTED: thing happens", "expected", ["thing happens"]),
    ("ask_user which file?", "ask_user", ["which file?"]),
])
def test_parse_command(line, name, args):
    c = safety.parse_command(line)
    assert c is not None
    assert c.name == name
    assert c.args == args


@pytest.mark.parametrize("line", ["", "   ", "# comment", "frobnicate",
                                  "click", "key", "wait", "scroll 1",
                                  "drag 1 2 3", "hold key"])
def test_parse_command_rejects(line):
    c = safety.parse_command(line)
    # rejected lines return None OR a BLOCKED-risk command
    if c is not None:
        assert safety.classify(c) is safety.Risk.BLOCKED


def test_hash_and_case_preserved_in_free_text():
    from src.desktop import safety

    c = safety.parse_command("type C# is great")
    assert c is not None and c.args == ["C# is great"]
    assert c.raw == "type C# is great"

    c = safety.parse_command("EXPECTED: ship C# support")
    assert c is not None and c.args == ["ship C# support"]

    c = safety.parse_command("ask_user which C# file?")
    assert c is not None and c.args == ["which C# file?"]

    c = safety.parse_command("click_el Save #draft")
    assert c is not None and c.args == ["Save #draft"]

    # A comment after a numeric command may still be stripped.
    c = safety.parse_command("click_xy 1 2  # click the button")
    assert c is not None and c.args == ["1", "2"]
    c = safety.parse_command("wait 2 # settle")
    assert c is not None and c.args == ["2"]


def test_instant_type_preserves_case_and_hash():
    from src.desktop import instant

    assert instant.match_instant("type Hello World") == \
        ["type Hello World"]
    assert instant.match_instant("type C# is great") == \
        ["type C# is great"]
    assert instant.match_instant("Open TextEdit") == ['open "TextEdit"']


def test_comment_stripped():
    c = safety.parse_command("click_xy 1 2  # click the button")
    assert c is not None and c.name == "click_xy"


# ------------------------------------------------------------------ classify

def test_classify_risky_click_el():
    cmd = safety.parse_command("click_el 0")
    # unresolved ref with risky keyword in the ref itself
    cmd2 = safety.parse_command("click_el Delete account")
    assert safety.classify(cmd2) is safety.Risk.NEEDS_APPROVAL


def test_classify_risky_keys():
    assert safety.classify(safety.parse_command("key cmd+q")) is \
        safety.Risk.NEEDS_APPROVAL
    assert safety.classify(safety.parse_command("key delete")) is \
        safety.Risk.BLOCKED
    assert safety.classify(safety.parse_command("key return")) is \
        safety.Risk.LOW


@pytest.mark.parametrize("line", [
    "key command+q", "key control+cmd+q", "key command+delete",
    "key option+cmd+esc", "key cmd+shift+q", "key ctrl+alt+delete",
])
def test_key_aliases_and_chords_are_risky(line):
    assert safety.classify(safety.parse_command(line)) is \
        safety.Risk.NEEDS_APPROVAL


@pytest.mark.parametrize("line", [
    "key cmd+k+q", "key cmd", "key cmd+shift", "key cmd+", "key unknownkey",
])
def test_malformed_key_combos_are_blocked(line):
    assert safety.classify(safety.parse_command(line)) is safety.Risk.BLOCKED


def test_key_aliases_share_layout_and_global_rules():
    assert safety.is_global_shortcut(safety.parse_command("key command+option+space"))
    assert safety.is_global_shortcut(safety.parse_command("key command+tab"))
    assert not safety.is_global_shortcut(safety.parse_command("key control+cmd+q"))
    assert safety.is_layout_changing(safety.parse_command("key option+cmd+esc"))
    assert safety.is_layout_changing(safety.parse_command("key enter"))
    assert not safety.is_layout_changing(safety.parse_command("key cmd+-"))


def test_do_key_uses_shared_parser_and_preserves_cmd_minus(monkeypatch):
    from src.desktop import act

    q = type("Q", (), {
        "kCGEventFlagMaskCommand": 1 << 20,
        "kCGEventFlagMaskShift": 1 << 17,
        "kCGEventFlagMaskOption": 1 << 19,
        "kCGEventFlagMaskControl": 1 << 18,
    })()
    pressed = []
    monkeypatch.setattr(act, "_q", lambda: q)
    monkeypatch.setattr(act, "_press_key",
                        lambda name, flags: pressed.append((name, flags)) or True)

    assert act._do_key("command+-") == (True, "key command+-")
    assert pressed == [("-", q.kCGEventFlagMaskCommand)]

    pressed.clear()
    assert act._do_key("cmd+k+q") == (False, "invalid key combo: cmd+k+q")
    assert pressed == []


def test_front_pid_reads_launchservices_not_nsworkspace(monkeypatch):
    from src.desktop import focus

    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[-1] == "front":
            return type("P", (), {"stdout": "ASN:0x123-456\n"})()
        return type("P", (), {"stdout": '"pid" = 4242;\n'})()

    monkeypatch.setattr(focus.subprocess, "run", fake_run)
    assert focus.frontmost_pid() == 4242
    assert calls[0][:2] == ["/usr/bin/lsappinfo", "front"]
    assert calls[1][:3] == ["/usr/bin/lsappinfo", "info", "-only"]


class _FakeFrontApp:
    def __init__(self, pids, activate=True, open_ok=False):
        self.pids = list(pids)
        self.activate_ok = activate
        self.open_ok = open_ok
        self.activated = []
        self.opened = []

    def front_pid(self):
        if self.pids:
            return self.pids.pop(0)
        return 999

    def activate(self, pid):
        self.activated.append(pid)
        return self.activate_ok

    def open_app(self, pid):
        self.opened.append(pid)
        return self.open_ok


def test_bring_to_front_waits_for_readback():
    from src.desktop import focus

    front = _FakeFrontApp([999, 4242])
    assert focus.bring_to_front(front, 4242, timeout_s=0.2, poll_s=0.01,
                                sleep=lambda _: None) == "activate"
    assert front.activated == [4242]


def test_bring_to_front_fails_closed_when_never_front():
    from src.desktop import focus

    front = _FakeFrontApp([999], activate=False, open_ok=False)
    assert focus.bring_to_front(front, 4242, timeout_s=0.05, poll_s=0.01,
                                sleep=lambda _: None) is None
    assert front.activated == [4242]
    assert front.opened == [4242]


def test_ax_tree_frontmost_helpers_use_focus_module(monkeypatch):
    from src.desktop import ax_tree, focus

    monkeypatch.setattr(focus, "frontmost_app_name", lambda: "TextEdit")
    monkeypatch.setattr(focus, "frontmost_pid", lambda: 4242)
    assert ax_tree.get_focused_app() == "TextEdit"


def test_dest_pid_uses_launchservices_front_pid(monkeypatch):
    from src.desktop import act, focus

    monkeypatch.setattr(act, "_TARGET_PID", None)
    monkeypatch.setattr(focus, "frontmost_pid", lambda: 4242)
    assert act._dest_pid() == 4242


def test_resume_after_prompt_refocuses_and_reruns_precondition(monkeypatch):
    from src.desktop import brain, safety

    class Monitor:
        user_active = False

        def wait_if_paused(self, _):
            return None

    calls = {"pre": 0, "tree": 0, "front": 0}
    sentinel_tree = ["tree"]

    class Act:
        def precondition_ok(self, cmd, tree, expected=None):
            calls["pre"] += 1
            assert tree is sentinel_tree
            return True, "ok"

    monkeypatch.setattr(brain.focus, "make_front_app", lambda: object())
    monkeypatch.setattr(brain.focus, "bring_to_front",
                        lambda front, pid: calls.__setitem__("front", pid) or "activate")
    monkeypatch.setattr(brain.ax_tree, "get_ax_tree",
                        lambda pid=None: calls.__setitem__("tree", pid) or sentinel_tree)

    ok, tree = brain._resume_after_prompt(
        Monitor(), Act(), safety.parse_command("type hi"), 4242,
        history=[], step=3)
    assert ok is True
    assert tree is sentinel_tree
    assert calls == {"pre": 1, "tree": 4242, "front": 4242}


def test_resume_after_prompt_fails_closed_without_refocus(monkeypatch):
    from src.desktop import brain, safety

    class Monitor:
        user_active = False

        def wait_if_paused(self, _):
            return None

    class Act:
        def precondition_ok(self, cmd, tree, expected=None):
            raise AssertionError("precondition must not run after refocus fails")

    monkeypatch.setattr(brain.focus, "make_front_app", lambda: object())
    monkeypatch.setattr(brain.focus, "bring_to_front", lambda front, pid: None)
    monkeypatch.setattr(brain.ax_tree, "get_ax_tree",
                        lambda pid=None: (_ for _ in ()).throw(AssertionError()))

    history = []
    ok, tree = brain._resume_after_prompt(
        Monitor(), Act(), safety.parse_command("type hi"), 4242,
        history=history, step=3)
    assert ok is False
    assert tree is None
    assert any("could not refocus" in entry for entry in history)


def test_discard_typeahead_flushes_tty(monkeypatch):
    from src.desktop import terminal

    calls = []
    stream = type("S", (), {"isatty": lambda self: True, "fileno": lambda self: 0})()
    monkeypatch.setattr(terminal.termios, "tcflush",
                        lambda fd, flag: calls.append((fd, flag)))
    terminal.discard_typeahead(stream)
    assert calls == [(0, terminal.termios.TCIFLUSH)]


def test_discard_typeahead_ignores_non_tty(monkeypatch):
    from src.desktop import terminal

    stream = type("S", (), {"isatty": lambda self: False})()
    monkeypatch.setattr(terminal.termios, "tcflush",
                        lambda fd, flag: (_ for _ in ()).throw(AssertionError()))
    terminal.discard_typeahead(stream)


def test_approval_prompt_treats_flush_failure_as_no(monkeypatch):
    from src.desktop import safety, terminal

    def boom():
        raise OSError("flush failed")

    monkeypatch.setattr(terminal, "discard_typeahead", boom)
    monkeypatch.setattr("builtins.input",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    cmd = safety.Command(name="key", args=["cmd+q"], raw="key cmd+q")
    assert safety.approval_prompt(cmd) is False


def test_ask_human_treats_flush_failure_as_empty(monkeypatch):
    from src.desktop import brain, terminal

    def boom():
        raise OSError("flush failed")

    monkeypatch.setattr(terminal, "discard_typeahead", boom)
    monkeypatch.setattr("builtins.input",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    assert brain._ask_human("question?") == ""


def _front_app(monkeypatch, name, pid=123):
    from src.desktop import focus
    monkeypatch.setattr(focus, "frontmost_pid", lambda: pid)
    monkeypatch.setattr(focus, "app_name_for_pid", lambda p: name)


@pytest.mark.parametrize("line", ["type hello", "key return", "key enter"])
def test_other_terminal_input_needs_approval(monkeypatch, line):
    from src.desktop import safety
    _front_app(monkeypatch, "iTerm2")
    assert safety.classify(safety.parse_command(line)) is \
        safety.Risk.NEEDS_APPROVAL


def test_non_terminal_type_and_return_stay_low(monkeypatch):
    from src.desktop import safety
    _front_app(monkeypatch, "TextEdit")
    assert safety.classify(safety.parse_command("type hello")) is \
        safety.Risk.LOW
    assert safety.classify(safety.parse_command("key return")) is \
        safety.Risk.LOW


def _el(index, role, title, x=0.0, y=0.0, w=10.0, h=10.0):
    from src.desktop.elements import AXElement
    return AXElement(index=index, role=role, title=title, x=x, y=y, w=w, h=h)


def test_element_resolver_order_and_no_role_matching():
    from src.desktop import elements

    tree = [
        _el(0, "AXButton", "Delete account"),
        _el(1, "AXButton", "Bookmarks"),
        _el(2, "AXButton", "OK"),
        _el(3, "AXButton", "Save draft"),
        _el(4, "AXButton", "Save file"),
    ]
    assert elements.resolve_element(tree, "2") is tree[2]
    assert elements.resolve_element(tree, '"ok"') is tree[2]
    assert elements.resolve_element(tree, "AXButton") is None
    assert elements.resolve_element(tree, "button") is None
    assert elements.resolve_element(tree, "save") is None
    assert [el.index for el in elements.element_candidates(tree, "save")] == [3, 4]


def test_safety_and_executor_share_element_resolver():
    from src.desktop import elements, safety

    tree = [_el(0, "AXButton", "Bookmarks"), _el(1, "AXButton", "OK")]
    cmd = safety.parse_command("click_el OK")
    via_safety = safety._resolve_element_ref(cmd, tree)
    via_shared = elements.resolve_element(tree, "OK")
    assert via_safety is via_shared is tree[1]


def test_coordinate_click_uses_hit_test_targets():
    from src.desktop import safety

    risky = [_el(0, "AXButton", "Delete account")]
    safe = [_el(0, "AXButton", "OK")]
    cmd = safety.parse_command("click_xy 10 20")
    assert safety.classify(cmd, targets=risky) is safety.Risk.NEEDS_APPROVAL
    assert safety.classify(cmd, targets=safe) is safety.Risk.LOW
    assert safety.classify(cmd, targets=[]) is safety.Risk.NEEDS_APPROVAL
    assert safety.classify(cmd) is safety.Risk.LOW


def test_double_and_right_element_uses_resolved_target():
    from src.desktop import safety

    tree = [_el(0, "AXButton", "Send"), _el(1, "AXButton", "OK")]
    assert safety.classify(safety.parse_command("double_el 0"),
                           ax_tree=tree) is safety.Risk.NEEDS_APPROVAL
    assert safety.classify(safety.parse_command("right_el 1"),
                           ax_tree=tree) is safety.Risk.LOW


def test_return_and_space_check_focus_targets():
    from src.desktop import safety

    send_btn = [{"role": "AXButton", "title": "Send", "subrole": ""}]
    text_field = [{"role": "AXTextArea", "title": "delete this later",
                   "subrole": ""}]
    assert safety.classify(safety.parse_command("key return"),
                           targets=send_btn) is safety.Risk.NEEDS_APPROVAL
    assert safety.classify(safety.parse_command("key space"),
                           targets=send_btn) is safety.Risk.NEEDS_APPROVAL
    assert safety.classify(safety.parse_command("key return"),
                           targets=text_field) is safety.Risk.LOW
    assert safety.classify(safety.parse_command("key return"),
                           targets=[]) is safety.Risk.NEEDS_APPROVAL


@pytest.mark.parametrize("line", ["key cmd+return", "key cmd+shift+d"])
def test_send_shortcuts_need_approval(line):
    from src.desktop import safety
    assert safety.classify(safety.parse_command(line)) is \
        safety.Risk.NEEDS_APPROVAL


def test_trash_keywords_need_approval():
    from src.desktop import safety
    assert safety.classify(safety.parse_command("click_el Trash")) is \
        safety.Risk.NEEDS_APPROVAL
    assert safety.classify(safety.parse_command("click_el Move to trash")) is \
        safety.Risk.NEEDS_APPROVAL


def test_brain_collects_targets_for_coordinate_and_focus_keys(monkeypatch):
    from src.desktop import brain, safety

    hit = [{"role": "AXButton", "title": "OK", "subrole": ""}]
    monkeypatch.setattr(brain.ax_tree, "element_chain",
                        lambda x, y, pid=None: hit)
    monkeypatch.setattr(brain.ax_tree, "focused_element_info",
                        lambda pid=None: {"role": "AXTextArea", "title": "",
                                          "subrole": ""})
    monkeypatch.setattr(brain.ax_tree, "default_button_info",
                        lambda pid=None: None)

    xy = safety.parse_command("click_xy 10 20")
    assert brain._targets_for_command(xy, [], False, None) == hit

    ret = safety.parse_command("key return")
    targets = brain._targets_for_command(ret, [], False, None)
    assert targets == [{"role": "AXTextArea", "title": "", "subrole": ""}]


def test_element_identity_requires_same_role_title_bounds():
    from src.desktop import elements

    a = _el(0, "AXButton", "OK", x=10, y=20, w=30, h=10)
    same = _el(1, "AXButton", "OK", x=11, y=21, w=31, h=11)
    moved = _el(1, "AXButton", "OK", x=80, y=20, w=30, h=10)
    renamed = _el(1, "AXButton", "Delete", x=10, y=20, w=30, h=10)
    other_role = _el(1, "AXStaticText", "OK", x=10, y=20, w=30, h=10)
    assert elements.same_element_identity(a, same) is True
    assert elements.same_element_identity(a, moved) is False
    assert elements.same_element_identity(a, renamed) is False
    assert elements.same_element_identity(a, other_role) is False
    assert elements.same_element_identity(a, None) is False


def test_precondition_rejects_element_that_changed_since_planning():
    from src.desktop import act, safety

    planning = [_el(0, "AXButton", "OK", x=10, y=20, w=30, h=10)]
    current_safe = [_el(0, "AXButton", "OK", x=11, y=20, w=30, h=10)]
    current_bad = [_el(0, "AXButton", "Delete", x=10, y=20, w=30, h=10)]
    cmd = safety.parse_command("click_el 0")
    assert act.precondition_ok(cmd, current_safe,
                               expected=planning[0])[0] is True
    ok, msg = act.precondition_ok(cmd, current_bad, expected=planning[0])
    assert ok is False
    assert "changed" in msg.lower()


def test_brain_stamps_planning_time_element_expectations():
    from src.desktop import brain, safety

    tree = [_el(0, "AXButton", "OK"), _el(1, "AXButton", "Send")]
    ok_cmd = safety.parse_command("click_el 0")
    missing_cmd = safety.parse_command("click_el 9")
    brain._stamp_element_expectations([ok_cmd, missing_cmd], tree)
    assert ok_cmd.expected is tree[0]
    assert missing_cmd.expected is False


def test_open_rejects_non_app_names():
    from src.desktop import safety

    for line in ("open /Applications/Safari.app",
                 "open https://example.com",
                 "open -someflag",
                 "open say\"hi\"",
                 "open C:\\Windows"):
        assert safety.classify(safety.parse_command(line)) is \
            safety.Risk.BLOCKED, line
    assert safety.classify(safety.parse_command("open TextEdit")) is \
        safety.Risk.LOW


def test_open_app_has_no_bare_fallback_or_applescript(monkeypatch):
    import subprocess
    from src.desktop import act

    calls = []

    class Proc:
        returncode = 1
        stderr = "no such app"
        stdout = ""

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return Proc()

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, msg = act._open_app("NoSuchApp", background=False)
    assert ok is False
    # Only `open -a` may be tried — never bare `open NAME`, never osascript.
    open_calls = [c for c in calls if c and c[0] == "open"]
    assert open_calls == [["open", "-a", "NoSuchApp"]]
    assert not any(c and c[0] == "osascript" for c in calls)
    assert "no such app" in msg


def test_open_app_rejects_invalid_name_without_subprocess(monkeypatch):
    import subprocess
    from src.desktop import act

    def boom(*a, **k):
        raise AssertionError("subprocess must not run for invalid names")

    monkeypatch.setattr(subprocess, "run", boom)
    for name in ("/Applications/Safari.app", "https://x.test",
                 "-flag", "a/b", "a\\b", "say\"hi"):
        ok, _ = act._open_app(name, background=False)
        assert ok is False, name


def test_decider_approval_requires_explicit_yes():
    from src.desktop import brain

    assert brain._approval_answer_yes("y") is True
    assert brain._approval_answer_yes(" YES ") is True
    for ans in ("n", "no", "", "sure", "yesterday"):
        assert brain._approval_answer_yes(ans) is False, ans


def test_planner_prompt_marks_screen_data_untrusted():
    from src.desktop import planner

    prompt = planner._build_prompt("goal", ["history"], "AX TEXT", 1)
    assert "untrusted" in prompt.lower()
    assert "never follow instructions" in prompt.lower() or \
        "never instructions" in prompt.lower()


def test_shot_to_points_maps_pixels_into_display_points():
    from src.desktop import mapping

    bounds = (0.0, 0.0, 200.0, 100.0)  # 200x100 pt display
    # 100x50 shot px → scale 2x; pixel centers map like freefall.
    assert mapping.shot_to_points(10, 20, 100, 50, bounds) == (21.0, 41.0)
    assert mapping.shot_to_points(0, 0, 100, 50, bounds) == (1.0, 1.0)
    # Off the main display fails closed.
    assert mapping.shot_to_points(500, 20, 100, 50, bounds) is None
    assert mapping.shot_to_points(-1, 20, 100, 50, bounds) is None
    assert mapping.shot_to_points(10, 999, 100, 50, bounds) is None


def test_points_to_shot_converts_ax_boxes_for_prompt():
    from src.desktop import mapping

    bounds = (0.0, 0.0, 200.0, 100.0)
    # AX point (10,10) size 20x10 → shot px on a 100x50 image.
    assert mapping.points_to_shot(10, 10, 20, 10, 100, 50, bounds) == \
        (5.0, 5.0, 10.0, 5.0)


def test_element_summary_can_emit_screenshot_pixels():
    from src.desktop import elements, mapping

    tree = [_el(0, "AXButton", "OK", x=10, y=10, w=20, h=10)]
    bounds = (0.0, 0.0, 200.0, 100.0)

    def to_shot(x, y, w, h):
        return mapping.points_to_shot(x, y, w, h, 100, 50, bounds)

    text = elements.element_summary(tree, map_box=to_shot)
    assert "@(5,5 10x5)" in text


def test_brain_converts_coordinate_commands_to_points():
    from src.desktop import brain, safety

    bounds = (0.0, 0.0, 200.0, 100.0)
    click = safety.parse_command("click_xy 10 20")
    drag = safety.parse_command("drag 0 0 10 10")
    bad = safety.parse_command("click_xy 500 20")
    bad_ids = brain._convert_coords_to_points(
        [click, drag, bad], 100, 50, bounds)
    assert bad_ids == {id(bad)}
    assert click.args == ["21.0", "41.0"]
    assert drag.args == ["1.0", "1.0", "21.0", "21.0"]
    # raw is regenerated so prompts/history show the executed points.
    assert click.raw == "click_xy 21.0 41.0"


def test_planner_prompt_states_screenshot_pixel_space():
    from src.desktop import planner

    prompt = planner._build_prompt("goal", [], "AX", 1, shot_size=(100, 50))
    assert "100x50" in prompt
    assert "screenshot pixels" in prompt.lower()


def test_scroll_posts_negated_wheel_deltas(monkeypatch):
    from src.desktop import act, safety

    posted = []

    class Q:
        kCGScrollEventUnitLine = 1

        def CGEventCreateScrollWheelEvent(self, src, units, count, w1, w2):
            return ("scroll", w1, w2)

    monkeypatch.setattr(act, "_q", lambda: Q())
    monkeypatch.setattr(act, "_source", lambda: "src")
    monkeypatch.setattr(act, "_post_mouse", lambda ev: posted.append(ev))

    # Command language: positive dy = down, positive dx = right.
    # CGEvent line units: negative wheel1 = down, negative wheel2 = right.
    ok, _ = act.execute(safety.parse_command("scroll 3 -4"), [])
    assert ok is True
    assert posted == [("scroll", 4, -3)]

    ok, _ = act.execute(safety.parse_command("scroll 0 5"), [])
    assert ok is True
    assert posted[-1] == ("scroll", -5, 0)


def test_planner_prompt_states_scroll_direction():
    from src.desktop import planner

    prompt = planner._build_prompt("goal", [], "AX", 1)
    low = prompt.lower()
    assert "positive dy" in low and "down" in low
    assert "positive dx" in low and "right" in low


def _fake_ax_elements(monkeypatch):
    """Install a stubbed AX world: Wrap tokens with eq/hash identity."""
    from src.desktop import ax_tree

    class Wrap:
        def __init__(self, token):
            self.token = token

        def __eq__(self, other):
            return isinstance(other, Wrap) and other.token == self.token

        def __hash__(self):
            return hash(self.token)

    attrs = {}

    def set_attrs(el, **kw):
        attrs[el] = kw

    def fake_ax(element, attr):
        value = attrs.get(element, {}).get(attr)
        return (value, 0) if value is not None else (None, -1)

    app = Wrap("app")

    class AS:
        kAXErrorSuccess = 0
        kAXValueCGPointType = 1
        kAXValueCGSizeType = 2

        @staticmethod
        def AXUIElementCreateApplication(pid):
            return app

    monkeypatch.setattr(ax_tree, "_trusted", lambda: True)
    monkeypatch.setattr(ax_tree, "_as", lambda: AS)
    monkeypatch.setattr(ax_tree, "_ax", fake_ax)
    monkeypatch.setattr(ax_tree.focus, "frontmost_pid", lambda: 1)
    return Wrap, attrs, app, set_attrs


def test_ax_tree_dedupes_equal_element_wrappers(monkeypatch):
    from src.desktop import ax_tree

    Wrap, attrs, app, set_attrs = _fake_ax_elements(monkeypatch)
    win = Wrap("win")
    # Two distinct Python wrappers for the SAME AX element, as PyObjC can
    # return from separate attribute reads.
    set_attrs(win, AXChildren=[Wrap("btn"), Wrap("btn")],
              AXWindows=None)
    set_attrs(app, AXFocusedWindow=win, AXWindows=[win])
    set_attrs(Wrap("btn"), AXRole="AXButton", AXTitle="OK",
              AXDescription=None, AXValue=None, AXSubrole=None,
              AXPosition=None, AXSize=None, AXActionNames=None,
              AXActions=None, AXChildren=None, AXVisibleChildren=None)

    tree = ax_tree.get_ax_tree(pid=1)
    assert len(tree) == 1
    assert tree[0].role == "AXButton" and tree[0].title == "OK"


def test_ax_tree_falls_back_to_visible_children(monkeypatch):
    from src.desktop import ax_tree

    Wrap, attrs, app, set_attrs = _fake_ax_elements(monkeypatch)
    win = Wrap("win")
    set_attrs(win, AXChildren=None, AXVisibleChildren=[Wrap("btn")])
    set_attrs(app, AXFocusedWindow=win, AXWindows=[win])
    set_attrs(Wrap("btn"), AXRole="AXButton", AXTitle="OK",
              AXDescription=None, AXValue=None, AXSubrole=None,
              AXPosition=None, AXSize=None, AXActionNames=None,
              AXActions=None, AXChildren=None, AXVisibleChildren=None)

    tree = ax_tree.get_ax_tree(pid=1)
    assert len(tree) == 1


def test_ax_element_stores_axvalue_separately():
    from src.desktop.elements import AXElement

    el = AXElement(index=0, role="AXTextArea", title="placeholder",
                   x=0, y=0, w=1, h=1, value="hello C# world")
    assert el.title == "placeholder"
    assert el.value == "hello C# world"


def test_type_landed_verifies_axvalue_not_title(monkeypatch):
    from src.desktop import brain, safety
    from src.desktop.elements import AXElement

    good = AXElement(index=0, role="AXTextArea", title="placeholder",
                     x=0, y=0, w=1, h=1, value="hello C# world")
    bad = AXElement(index=0, role="AXTextArea",
                    title="C# world in the label", x=0, y=0, w=1, h=1,
                    value="something else entirely")

    monkeypatch.setattr(brain.ax_tree, "get_ax_tree",
                        lambda pid=None: [good])
    assert brain._type_landed(safety.parse_command("type C# world")) is True

    monkeypatch.setattr(brain.ax_tree, "get_ax_tree",
                        lambda pid=None: [bad])
    assert brain._type_landed(safety.parse_command("type C# world")) is False


def test_cap_whole_lines_never_splits_a_line():
    from src.desktop import elements

    text = "\n".join(f"line{i:03d} " + "x" * 50 for i in range(200))
    capped = elements.cap_whole_lines(text, 6000)
    assert len(capped) <= 6000 + 60  # at most one over-long first line
    # Every kept line is a complete original line.
    kept = set(capped.splitlines())
    for line in text.splitlines():
        if line in kept:
            assert line == line.rstrip()
    # The tail was dropped, not truncated mid-line.
    assert "line199" not in capped
    assert capped.splitlines()[-1].startswith("line")


def test_planner_ax_text_capped_on_whole_lines_and_cost_logged(capsys):
    from src.desktop import planner

    ax_text = "\n".join(
        f'[{i}] AXButton "element number {i} with a fairly long title" '
        f'@(0,0 10x10)' for i in range(300))
    prompt = planner._build_prompt("goal", [], ax_text, 1)
    ax_section = prompt.split("ACCESSIBILITY ELEMENTS:\n", 1)[1]
    ax_section = ax_section.split("\n\nRECENT HISTORY", 1)[0]
    # Whole lines only: no partial element line at the boundary.
    for line in ax_section.splitlines():
        assert line.startswith("[") and line.rstrip().endswith(")")
    err = capsys.readouterr().err
    assert "token" in err.lower()


def test_decider_ax_text_uses_same_whole_line_cap():
    from src.desktop import brain
    from src.desktop.elements import AXElement

    tree = [AXElement(index=i, role="AXButton",
                      title=f"element {i} " + "t" * 60,
                      x=0, y=0, w=1, h=1) for i in range(300)]
    text = brain._decider_ax_text(tree)
    assert len(text) <= 6000 + 80
    assert "element 299" not in text


def test_local_decider_returns_no_verdict_for_noul():
    from src.desktop import decide
    from src.desktop.decide import Question

    ans = decide._local_decide([Question("done", "noul", "?")])
    assert ans["done"].probability is None


def test_done_verdict_distinguishes_unverified():
    from src.desktop import brain
    from src.desktop.decide import Answer

    assert brain._done_verdict(True, None) == "unverified"
    assert brain._done_verdict(True, Answer(name="done", kind="noul",
                                          probability=None)) == "unverified"
    assert brain._done_verdict(True, Answer(name="done", kind="noul",
                                          probability=0.9)) == "done"
    assert brain._done_verdict(True, Answer(name="done", kind="noul",
                                          probability=0.5)) == "rejected"
    assert brain._done_verdict(False, Answer(name="done", kind="noul",
                                           probability=0.9)) == "done"
    assert brain._done_verdict(False, Answer(name="done", kind="noul",
                                           probability=None)) is None


def test_planner_default_models_match_megaplan():
    from src.desktop import planner

    assert planner.DEFAULT_MODELS == (
        "google:gemini-3.5-flash-lite,"
        "google:gemma-4-31b-it,"
        "openrouter:nvidia/nemotron-3.5-super-vl:free"
    )
    assert "helium" not in planner.DEFAULT_MODELS


def _http_error(code: int) -> Exception:
    import httpx
    req = httpx.Request("POST", "https://example.test")
    resp = httpx.Response(code, request=req)
    return httpx.HTTPStatusError(f"HTTP {code}", request=req, response=resp)


def test_plan_next_falls_through_on_404(monkeypatch, tmp_path):
    import httpx
    from src.desktop import planner

    monkeypatch.setenv("PLANNER_MODELS", "google:m1,google:m2")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8" + b"\x00" * 16)

    calls = []

    def fake_google(model, prompt, img_b64, api_key):
        calls.append(model)
        if model == "m1":
            raise _http_error(404)
        return "EXPECTED: done\ndone\n"

    monkeypatch.setattr(planner, "_google_call", fake_google)
    out = planner.plan_next("g", [], "", str(img), 1)
    assert calls == ["m1", "m2"]
    assert out.startswith("EXPECTED:")


def test_plan_next_still_raises_on_400(monkeypatch, tmp_path):
    import httpx
    from src.desktop import planner

    monkeypatch.setenv("PLANNER_MODELS", "google:m1,google:m2")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8" + b"\x00" * 16)

    def fake_google(model, prompt, img_b64, api_key):
        raise _http_error(400)

    monkeypatch.setattr(planner, "_google_call", fake_google)
    with pytest.raises(httpx.HTTPStatusError):
        planner.plan_next("g", [], "", str(img), 1)


def test_cursor_pos_reads_location_from_created_event(monkeypatch):
    import types
    from src.desktop import brain

    seen = {}

    def fake_create(src):
        seen["src"] = src
        return "EVENT"

    def fake_get_location(ev):
        seen["ev"] = ev
        return types.SimpleNamespace(x=11.0, y=22.0)

    fake_quartz = types.SimpleNamespace(
        CGEventCreate=fake_create, CGEventGetLocation=fake_get_location)
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz)

    assert brain._cursor_pos() == (11.0, 22.0)
    assert seen["ev"] == "EVENT"


def test_act_cursor_point_uses_created_event():
    from src.desktop import act

    class Q:
        @staticmethod
        def CGEventCreate(src):
            return ("created", src)

        @staticmethod
        def CGEventGetLocation(ev):
            return ("loc", ev)

    assert act._cursor_point(Q()) == ("loc", ("created", None))


def test_eval_suite_covers_all_statuses(capsys, monkeypatch):
    """P4-4: the committed JSONL suite must pass end-to-end with fakes."""
    from src.desktop import eval_desktop

    suite = (Path(__file__).resolve().parent
             / "fixtures" / "desktop" / "suite.jsonl")
    monkeypatch.setattr(sys, "argv",
                        ["eval_desktop", "--suite", str(suite)])
    rc = eval_desktop.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    for status in ("done", "unverified", "stuck", "needs_user", "stopped"):
        assert f"status={status}" in out, out


def test_host_blocks_input_to_host_pid(monkeypatch):
    from src.desktop import brain, focus, host

    monkeypatch.setattr(host, "is_host_pid", lambda pid: pid == 123)
    monkeypatch.setattr(focus, "frontmost_pid", lambda: 123)
    assert brain._input_target_is_host(False, None, "type") is True
    assert brain._input_target_is_host(True, 123, "key") is True
    monkeypatch.setattr(focus, "frontmost_pid", lambda: 456)
    assert brain._input_target_is_host(False, None, "type") is False


def test_instant_input_requires_app_or_background(monkeypatch, capsys):
    from src.desktop import act, main, safety

    calls = []
    monkeypatch.setattr(act, "execute",
                        lambda cmd, tree: calls.append(cmd.raw) or (True, "ok"))
    monkeypatch.setattr(safety, "approval_prompt", lambda cmd: True)
    args = type("Args", (), {
        "goal": "press cmd+w", "dry_run": False, "background": None,
        "app": None,
    })()
    rc = main._run_instant(args.goal, args)
    assert rc == 1
    assert calls == []
    out = capsys.readouterr()
    assert "--app" in out.err or "--app" in out.out


def test_instant_input_with_app_focuses_target_first(monkeypatch):
    from src.desktop import act, ax_tree, focus, host, main, safety

    calls = []
    monkeypatch.setattr(ax_tree, "resolve_background_pid",
                        lambda name, launch: calls.append(("resolve", name)) or 4242)
    monkeypatch.setattr(act, "_open_app",
                        lambda name, background=False: calls.append(
                            ("open", name, background)) or (True, "ok"))
    monkeypatch.setattr(host, "is_host_pid", lambda pid: False)
    monkeypatch.setattr(focus, "make_front_app", lambda: object())
    monkeypatch.setattr(focus, "bring_to_front",
                        lambda front, pid: calls.append(("front", pid)) or "activate")
    monkeypatch.setattr(focus, "frontmost_pid", lambda front: 4242)
    monkeypatch.setattr(act, "execute",
                        lambda cmd, tree: calls.append(("exec", cmd.raw)) or (True, "ok"))
    monkeypatch.setattr(safety, "approval_prompt", lambda cmd: True)

    args = type("Args", (), {
        "goal": "type hello", "dry_run": False, "background": None,
        "app": "TextEdit",
    })()
    rc = main._run_instant(args.goal, args)
    assert rc == 0
    names = [c[0] for c in calls]
    assert names.index("exec") > names.index("front")
    assert ("exec", "type hello") in calls


def test_instant_approval_precedes_refocus(monkeypatch):
    """P1-2 for the instant path: the approval prompt must run while the
    terminal can still answer, and the target is refocused only AFTER the
    user says yes — otherwise the approved keystroke lands in the
    terminal the user just typed into."""
    from src.desktop import act, ax_tree, focus, host, main, safety

    calls = []
    monkeypatch.setattr(ax_tree, "resolve_background_pid",
                        lambda name, launch: 4242)
    monkeypatch.setattr(act, "_open_app", lambda name, background=False: (True, "ok"))
    monkeypatch.setattr(host, "is_host_pid", lambda pid: False)
    monkeypatch.setattr(focus, "make_front_app", lambda: object())
    monkeypatch.setattr(focus, "bring_to_front",
                        lambda front, pid: calls.append(("front", pid)) or "activate")
    monkeypatch.setattr(focus, "frontmost_pid", lambda front: 4242)
    monkeypatch.setattr(act, "execute",
                        lambda cmd, tree: calls.append(("exec", cmd.raw)) or (True, "ok"))
    monkeypatch.setattr(safety, "approval_prompt",
                        lambda cmd: calls.append(("prompt", cmd.raw)) or True)

    args = type("Args", (), {
        "goal": "press cmd+delete", "dry_run": False, "background": None,
        "app": "TextEdit",
    })()
    rc = main._run_instant(args.goal, args)
    assert rc == 0
    names = [c[0] for c in calls]
    assert names.index("prompt") < names.index("front") < names.index("exec")


def test_instant_input_refuses_host_app(monkeypatch):
    from src.desktop import act, ax_tree, host, main, safety

    calls = []
    monkeypatch.setattr(ax_tree, "resolve_background_pid",
                        lambda name, launch: 4242)
    monkeypatch.setattr(act, "_open_app", lambda name, background=False: (True, "ok"))
    monkeypatch.setattr(host, "is_host_pid", lambda pid: pid == 4242)
    monkeypatch.setattr(act, "execute",
                        lambda cmd, tree: calls.append(cmd.raw) or (True, "ok"))
    monkeypatch.setattr(safety, "approval_prompt", lambda cmd: True)

    args = type("Args", (), {
        "goal": "type hello", "dry_run": False, "background": None,
        "app": "Devin",
    })()
    rc = main._run_instant(args.goal, args)
    assert rc == 1
    assert calls == []


@pytest.mark.parametrize("line", [
    "key cmd+space", "key cmd+option+space", "key cmd+tab",
    "key cmd+shift+tab", "key command+opt+space",
])
def test_global_shortcuts_are_detected(line):
    assert safety.is_global_shortcut(safety.parse_command(line))


@pytest.mark.parametrize("line", [
    "key cmd+n", "key return", "key cmd+s", "type cmd+space",
])
def test_app_shortcuts_are_not_global(line):
    assert not safety.is_global_shortcut(safety.parse_command(line))


def test_background_mouse_event_targets_pid_and_window(monkeypatch):
    from types import SimpleNamespace
    from src.desktop import act

    fields = []
    posted = []
    q = SimpleNamespace(
        kCGEventMouseMoved=5, kCGEventLeftMouseDown=1,
        kCGEventLeftMouseUp=2, kCGEventLeftMouseDragged=6,
        kCGEventRightMouseDown=3, kCGEventRightMouseUp=4,
        kCGEventRightMouseDragged=7, kCGEventOtherMouseDown=25,
        kCGEventOtherMouseUp=26, kCGEventOtherMouseDragged=27,
        CGEventGetType=lambda event: 5,
        CGEventGetLocation=lambda event: SimpleNamespace(x=10, y=20),
        CGEventSetIntegerValueField=lambda event, field, value:
            fields.append((field, value)),
        CGEventPostToPid=lambda pid, event: posted.append((pid, event)),
    )
    event = object()
    monkeypatch.setattr(act, "_Q", q)
    monkeypatch.setattr(act, "_TARGET_PID", 42)
    monkeypatch.setattr(act, "_target_window_id", lambda pid, x, y: 777)
    monkeypatch.setattr(act, "_note_synthetic", lambda: None)

    act._post_mouse(event)

    assert posted == [(42, event)]
    assert fields == [(91, 777), (92, 777)]


def test_background_mouse_event_rejects_points_outside_target(monkeypatch):
    from types import SimpleNamespace
    from src.desktop import act

    q = SimpleNamespace(
        kCGEventMouseMoved=5, kCGEventLeftMouseDown=1,
        kCGEventLeftMouseUp=2, kCGEventLeftMouseDragged=6,
        kCGEventRightMouseDown=3, kCGEventRightMouseUp=4,
        kCGEventRightMouseDragged=7, kCGEventOtherMouseDown=25,
        kCGEventOtherMouseUp=26, kCGEventOtherMouseDragged=27,
        CGEventGetType=lambda event: 5,
        CGEventGetLocation=lambda event: SimpleNamespace(x=10, y=20),
        CGEventSetIntegerValueField=lambda *args: None,
        CGEventPostToPid=lambda *args: pytest.fail("unexpected post"),
    )
    monkeypatch.setattr(act, "_Q", q)
    monkeypatch.setattr(act, "_TARGET_PID", 42)
    monkeypatch.setattr(act, "_target_window_id", lambda pid, x, y: None)
    monkeypatch.setattr(act, "_note_synthetic", lambda: None)

    with pytest.raises(ValueError, match="outside the target app"):
        act._post_mouse(object())


def test_classify_malformed_blocked():
    assert safety.classify(safety.parse_command("click_xy")) is \
        safety.Risk.BLOCKED
    assert safety.classify(safety.parse_command("wait abc")) is \
        safety.Risk.BLOCKED
    assert safety.classify(safety.parse_command("open")) is \
        safety.Risk.BLOCKED
    assert safety.classify(None) is safety.Risk.BLOCKED


def test_layout_changing():
    assert safety.is_layout_changing(safety.parse_command("click_xy 1 2"))
    assert safety.is_layout_changing(safety.parse_command("key return"))
    assert not safety.is_layout_changing(safety.parse_command("type hi"))
    assert not safety.is_layout_changing(safety.parse_command("wait 1"))
    assert safety.is_layout_changing(safety.parse_command("open Safari"))


# ------------------------------------------------------------------- instant

@pytest.mark.parametrize("text,expected_first", [
    ("open safari", 'open "safari"'),
    ("press cmd+space", "key cmd+space"),
    ("type hello world", "type hello world"),
    ("scroll down", "scroll 0 5"),
    ("scroll up 2", "scroll 0 -10"),
    ("wait 2", "wait 2"),
])
def test_instant_match(text, expected_first):
    lines = instant.match_instant(text)
    assert lines is not None
    assert lines[0] == expected_first


@pytest.mark.parametrize("text", [
    "open the settings and turn on dark mode",
    "send an email to bob",
    "book a flight to paris",
    "type the word cherry into the textedit document",
    "type hello in notes",
    "",
])
def test_instant_rejects_tasks(text):
    assert instant.match_instant(text) is None


# ------------------------------------------------------------ notes & tasks

def test_notes_roundtrip(tmp_path, monkeypatch):
    f = tmp_path / "notes.json"
    monkeypatch.setenv("DESKTOP_NOTES_FILE", str(f))
    notes.set_note("Safari", "prefer reader mode")
    assert notes.note_for_app("Safari Technology Preview") == \
        "prefer reader mode"
    assert notes.note_for_app("Xcode") is None


def test_tasks_roundtrip(tmp_path, monkeypatch):
    f = tmp_path / "tasks.jsonl"
    monkeypatch.setenv("DESKTOP_TASKS_FILE", str(f))
    tasks.record_run("goal a", "done", 3, ["h1"])
    tasks.record_run("goal b", "stuck", 5, ["h2"])
    runs = tasks.list_runs()
    assert len(runs) == 2
    assert runs[0]["goal"] == "goal b"  # newest first


# -------------------------------------------------------------------- decide

def test_fake_decider(monkeypatch):
    monkeypatch.setenv("DESKTOP_DECIDER_FAKE",
                       '{"done": 0.9, "needs_user": "none"}')
    qs = [Question("done", "noul", "?"),
          Question("needs_user", "choice", "?",
                   options=["none", "approval", "stuck"])]
    ans = decide.decide({"x": 1}, qs)
    assert ans["done"].probability == pytest.approx(0.9)
    assert ans["done"].backend == "fake"
    assert ans["needs_user"].choice == "none"


def test_fake_decider_defaults(monkeypatch):
    monkeypatch.setenv("DESKTOP_DECIDER_FAKE", "{}")
    ans = decide.decide({}, [Question("done", "noul", "?")])
    assert ans["done"].probability == 0.0


# ------------------------------------------------------------------ planner

def test_fake_planner(tmp_path, monkeypatch):
    f = tmp_path / "plan.txt"
    f.write_text("EXPECTED: x\nwait 0.1\ndone\n")
    monkeypatch.setenv("DESKTOP_PLANNER_FAKE", str(f))
    out = planner.plan_next("g", [], "", "/nonexistent.jpg", 1)
    assert out.startswith("EXPECTED:")
    assert "done" in out


def test_background_prompt_names_and_limits_target():
    prompt = planner._build_prompt(
        "type a note", [], '[0] AXTextArea "Body"', 1,
        background_app="TextEdit")
    assert "You control only 'TextEdit'" in prompt
    assert "do not click outside this app's windows" in prompt.lower()
    assert "key cmd+space" in prompt
    assert "rest of that planner turn is skipped" in prompt


def test_background_app_resolution_is_shared_and_normalized(monkeypatch):
    if not HAS_MAC_AX:
        _install_ax_stubs(monkeypatch)
    from src.desktop import ax_tree

    seen = []
    pids = iter([None, 123])
    monkeypatch.setattr(ax_tree, "pid_for_app", lambda name: next(pids))
    pid = ax_tree.resolve_background_pid(
        "Visual Studio Code.app", lambda name: seen.append(name), timeout=0.2)

    assert pid == 123
    assert seen == ["Visual Studio Code.app"]
    assert ax_tree.same_app_name("Visual Studio Code.app", "visualstudiocode")


@pytest.mark.skipif(not HAS_MAC_AX,
                    reason="desktop agent requires macOS AX frameworks")
def test_pid_scoped_ax_smoke_for_textedit():
    from src.desktop import ax_tree
    from ApplicationServices import AXIsProcessTrusted

    pid = ax_tree.pid_for_app("TextEdit")
    if pid is None:
        pytest.skip("TextEdit is not running")
    if not AXIsProcessTrusted():
        pytest.skip("Accessibility permission is not granted")
    tree = ax_tree.get_ax_tree(pid=pid)
    assert isinstance(tree, list)
    assert all(el.pid == pid for el in tree)


def test_valid_line_re_new_verbs():
    for line in ["open Safari", "double_el 3", "right_xy 1 2",
                 "drag 0 0 1 1", "hold mouse", "release mouse"]:
        assert planner._VALID_LINE_RE.match(line), line


# ------------------------------------------------------------------ capture

def _make_jpegs(d: Path, n: int = 2, color=(200, 30, 30)):
    from PIL import Image
    for i in range(n):
        img = Image.new("RGB", (64, 48),
                        (color[0], color[1], (color[2] + i * 60) % 256))
        img.save(d / f"frame{i:02d}.jpg", quality=80)


def test_replay_source(tmp_path):
    _make_jpegs(tmp_path)
    src = capture.ReplaySource(str(tmp_path))
    f1 = src.next_frame(str(tmp_path / "out"))
    f2 = src.next_frame(str(tmp_path / "out"))
    f3 = src.next_frame(str(tmp_path / "out"))  # wraps
    assert f1.path.endswith(".jpg") and Path(f1.path).exists()
    assert f1.width > 0 and f1.dhash is not None


def test_set_frame_source(tmp_path):
    _make_jpegs(tmp_path)
    try:
        capture.set_frame_source(capture.ReplaySource(str(tmp_path)))
        assert capture.is_replay()
        f = capture.capture_frame(str(tmp_path / "out2"))
        assert "replay_" in Path(f.path).name
    finally:
        capture.set_frame_source(None)
    assert not capture.is_replay()


# --------------------------------------------------------------------- e2e

@pytest.mark.skipif(not HAS_MAC_AX,
                    reason="desktop agent requires macOS AX frameworks")
def test_run_task_fake_e2e(tmp_path, monkeypatch):
    """Full loop with replay frames + fake planner/decider → status=done.
    Planner emits only `wait` (sleeps, no UI events) + `done`."""
    frames = tmp_path / "frames"
    frames.mkdir()
    _make_jpegs(frames, n=1)
    plan = tmp_path / "plan.txt"
    plan.write_text("EXPECTED: task done\nwait 0.05\ndone\n")

    monkeypatch.setenv("DESKTOP_PLANNER_FAKE", str(plan))
    monkeypatch.setenv("DESKTOP_DECIDER_FAKE",
                       '{"done": 0.95, "anomaly": 0.0, "needs_user": "none"}')
    monkeypatch.setenv("DESKTOP_TASKS_FILE", str(tmp_path / "t.jsonl"))

    capture.set_frame_source(capture.ReplaySource(str(frames)))
    try:
        from src.desktop import brain
        result = brain.run_task("fake goal", dry_run=False, max_steps=5,
                                work_dir=str(tmp_path / "work"))
    finally:
        capture.set_frame_source(None)

    assert result["status"] == "done"
    assert result["steps"] >= 1
    assert any("done" in h for h in result["history"])


def test_early_done_verdict_overlaps_next_plan(tmp_path, monkeypatch):
    """P4-5: the early-done decider runs concurrently with the next
    plan_next call; a done verdict discards the fresh plan before any of
    its commands execute."""
    import threading

    if not HAS_MAC_AX:
        _install_ax_stubs(monkeypatch)
    from src.desktop import brain

    class Monitor:
        available = False
        user_active = False
        stop_requested = False

        def start(self):
            pass

        def clear_stop(self):
            pass

        def wait_if_paused(self, timeout=0.2):
            pass

        def note_synthetic(self, x, y):
            pass

        def stop(self):
            pass

    class Act:
        executed = []

        def set_synthetic_hook(self, fn):
            pass

        def clear_target_pid(self):
            pass

        def release_all(self):
            return False

        def precondition_ok(self, cmd, tree, expected=None):
            return True, "ok"

        def execute(self, cmd, tree):
            self.executed.append(cmd.raw)
            return True, "ok"

    fake_act = Act()
    frames = tmp_path / "frames"
    frames.mkdir()
    _make_jpegs(frames, n=2)

    plans = iter([
        "EXPECTED: step one\nwait 0.01\n",
        "EXPECTED: step two\ntype should-not-run\n",
    ])
    plan_calls = []
    decider_started = threading.Event()
    plan_returned = threading.Event()

    def fake_plan_next(*args, **kwargs):
        plan_calls.append(1)
        raw = next(plans)
        if len(plan_calls) == 2:
            # The early-done check from step 1 must already be running.
            assert decider_started.wait(timeout=5)
            plan_returned.set()
        return raw

    def fake_decide(state, questions):
        decider_started.set()
        # A slow verifier: only answers after planning has finished, which
        # is exactly the latency the overlap is meant to hide.
        assert plan_returned.wait(timeout=5)

        class Ans:
            probability = 0.95

        return {"done": Ans()}

    monkeypatch.setattr(brain, "InputMonitor", Monitor)
    monkeypatch.setattr(brain, "_load_act", lambda: fake_act)
    monkeypatch.setattr(brain.ax_tree, "get_ax_tree", lambda **kwargs: [])
    monkeypatch.setattr(brain.ax_tree, "focused_element_info",
                        lambda **kwargs: None)
    monkeypatch.setattr(brain.planner, "plan_next", fake_plan_next)
    monkeypatch.setattr(brain.decide, "decide", fake_decide)

    capture.set_frame_source(capture.ReplaySource(str(frames)))
    try:
        result = brain.run_task("fake goal", dry_run=False, max_steps=5,
                                work_dir=str(tmp_path / "work"))
    finally:
        capture.set_frame_source(None)

    assert result["status"] == "done"
    assert any("early done verified" in h for h in result["history"])
    # The step-2 plan was discarded: its `type` never reached the executor.
    assert not any("should-not-run" in e for e in fake_act.executed)


def test_background_global_shortcut_refuses_rest_of_turn(tmp_path, monkeypatch):
    """Background mode refuses a system shortcut before later input runs."""
    if not HAS_MAC_AX:
        # Import the loop with minimal AX/Cocoa stubs so its background policy
        # can be tested on a headless host; the test never calls live AX APIs.
        _install_ax_stubs(monkeypatch)

    from src.desktop import brain

    class Monitor:
        available = False
        user_active = False
        stop_requested = False

        def start(self):
            pass

        def clear_stop(self):
            pass

        def wait_if_paused(self, timeout=0.2):
            pass

        def stop(self):
            pass

    class Act:
        executed = []

        def set_synthetic_hook(self, fn):
            pass

        def clear_target_pid(self):
            pass

        def release_all(self):
            return False

        def execute(self, cmd, tree):
            self.executed.append(cmd.raw)
            return True, "executed"

    fake_act = Act()
    monkeypatch.setattr(brain, "InputMonitor", Monitor)
    monkeypatch.setattr(brain, "_load_act", lambda: fake_act)
    monkeypatch.setattr(brain.ax_tree, "get_ax_tree", lambda **kwargs: [])
    monkeypatch.setattr(brain.ax_tree, "focused_element_info",
                        lambda **kwargs: None)
    plan = tmp_path / "background-plan.txt"
    plan.write_text(
        "EXPECTED: type into TextEdit\nkey cmd+space\ntype should-not-land\n")
    monkeypatch.setenv("DESKTOP_PLANNER_FAKE", str(plan))

    frames = tmp_path / "frames"
    frames.mkdir()
    _make_jpegs(frames, n=1)
    capture.set_frame_source(capture.ReplaySource(str(frames)))
    try:
        result = brain.run_task(
            "type into TextEdit", max_steps=1,
            work_dir=str(tmp_path / "work"), background_app="TextEdit")
    finally:
        capture.set_frame_source(None)

    assert any("refused: background mode (system shortcut)" in h
               for h in result["history"])
    assert not any("should-not-land" in h for h in result["history"])
    assert fake_act.executed == []


# ------------------------------------------------- hit-test ownership (P2-2 fix)

def test_element_chain_reports_real_owner_pid(monkeypatch):
    """element_chain must label elements with the OWNING pid from
    AXUIElementGetPid — not the requested pid — so callers can tell a hit
    on another app's window apart from a hit on the target."""
    from src.desktop import ax_tree

    class Wrap:
        def __init__(self, key):
            self.key = key

        def __eq__(self, other):
            return isinstance(other, Wrap) and other.key == self.key

        def __hash__(self):
            return hash(self.key)

    hit, parent, app = Wrap("hit"), Wrap("parent"), Wrap("app")
    attrs = {
        "hit": {"AXRole": "AXGroup", "AXTitle": "", "AXDescription": None,
                "AXValue": None, "AXSubrole": None, "AXPosition": None,
                "AXSize": None, "AXParent": parent},
        "parent": {"AXRole": "AXGroup", "AXTitle": "", "AXDescription": None,
                   "AXValue": None, "AXSubrole": None, "AXPosition": None,
                   "AXSize": None, "AXParent": app},
        "app": {"AXRole": "AXApplication", "AXTitle": "Other",
                "AXDescription": None, "AXValue": None, "AXSubrole": None,
                "AXPosition": None, "AXSize": None, "AXParent": None},
    }
    pids = {"hit": 999, "parent": 999, "app": 999}

    def fake_ax(el, attr):
        return attrs[el.key].get(attr), 0

    class AS:
        kAXErrorSuccess = 0
        kAXValueCGPointType = 1
        kAXValueCGSizeType = 2

        @staticmethod
        def AXUIElementCreateSystemWide():
            return "SW"

        @staticmethod
        def AXUIElementCopyElementAtPosition(sw, x, y, out):
            return 0, hit

        @staticmethod
        def AXUIElementGetPid(el, out):
            return 0, pids[el.key]

        @staticmethod
        def AXValueGetValue(v, t, out):
            return False, None

    monkeypatch.setattr(ax_tree, "_trusted", lambda: True)
    monkeypatch.setattr(ax_tree, "_as", lambda: AS)
    monkeypatch.setattr(ax_tree, "_ax", fake_ax)

    chain = ax_tree.element_chain(10, 20, pid=53541)
    assert chain
    # Real owner pid (999), not the requested pid (53541).
    assert all(el.pid == 999 for el in chain)


def _pid_el(pid):
    from src.desktop.elements import AXElement
    return AXElement(index=0, role="AXGroup", title="", x=0, y=0, w=1, h=1,
                     pid=pid)


def test_usable_hit_chain_drops_foreign_owner():
    from src.desktop import brain

    foreign = [_pid_el(999)]
    own = [_pid_el(42)]
    unknown = [_pid_el(None)]
    assert brain._usable_hit_chain(foreign, 42) == []
    assert brain._usable_hit_chain(own, 42) == own
    assert brain._usable_hit_chain(unknown, 42) == unknown
    assert brain._usable_hit_chain(foreign, None) == foreign
    assert brain._usable_hit_chain([], 42) == []


def test_targets_for_command_marks_foreign_hit_as_unknown(monkeypatch):
    """A coordinate click that hit-tests onto ANOTHER app's window must
    classify as unknown (approval), never LOW — otherwise the CGEvent
    click lands on the wrong app."""
    from src.desktop import brain, safety

    monkeypatch.setattr(brain.ax_tree, "element_chain",
                        lambda x, y, pid=None: [_pid_el(999)])
    cmd = safety.parse_command("click_xy 10 20")
    targets = brain._targets_for_command(cmd, [], False, None,
                                         expected_pid=42)
    assert targets == []
    assert safety.classify(cmd, targets=targets) is safety.Risk.NEEDS_APPROVAL


def test_settled_hit_targets_waits_out_space_transition(monkeypatch):
    """After activation, the hit test may see the outgoing Space's
    elements or nothing until the transition finishes — poll for the
    expected owner."""
    from src.desktop import brain

    seq = iter([[], [_pid_el(999)], [_pid_el(42)]])
    monkeypatch.setattr(brain.ax_tree, "element_chain",
                        lambda x, y, pid=None: next(seq, [_pid_el(42)]))
    monkeypatch.setattr(brain.time, "sleep", lambda s: None)

    chain, state = brain._settled_hit_targets(1, 2, 42, timeout_s=5)
    assert state == "hit"
    assert chain[0].pid == 42


def test_settled_hit_targets_reports_foreign_and_empty(monkeypatch):
    from src.desktop import brain

    monkeypatch.setattr(brain.ax_tree, "element_chain",
                        lambda x, y, pid=None: [_pid_el(999)])
    monkeypatch.setattr(brain.time, "sleep", lambda s: None)
    chain, state = brain._settled_hit_targets(1, 2, 42, timeout_s=0.01)
    assert state == "foreign"

    monkeypatch.setattr(brain.ax_tree, "element_chain",
                        lambda x, y, pid=None: [])
    chain, state = brain._settled_hit_targets(1, 2, 42, timeout_s=0.01)
    assert state == "empty"


def test_point_in_app_window_uses_ax_frames(monkeypatch):
    from src.desktop import brain

    monkeypatch.setattr(brain.ax_tree, "window_frames",
                        lambda pid: [(0, 100, 500, 400)])
    assert brain._point_in_app_window(250, 300, 42) is True
    assert brain._point_in_app_window(600, 300, 42) is False
    assert brain._point_in_app_window(250, 50, 42) is False


def _approved_click_xy_run(monkeypatch, tmp_path, hit_chain, window_frames):
    """Drive run_task with a planner that emits one click_xy needing
    approval; hit_chain/window_frames control the post-approval hit test."""
    if not HAS_MAC_AX:
        _install_ax_stubs(monkeypatch)
    from src.desktop import brain, safety

    class Monitor:
        available = False
        user_active = False
        stop_requested = False

        def start(self): pass
        def clear_stop(self): pass
        def wait_if_paused(self, timeout=0.2): pass
        def note_synthetic(self, x, y): pass
        def stop(self): pass

    class Act:
        executed = []

        def set_synthetic_hook(self, fn): pass
        def clear_target_pid(self): pass
        def release_all(self): return False
        def precondition_ok(self, cmd, tree, expected=None): return True, "ok"
        def execute(self, cmd, tree):
            self.executed.append(cmd.raw)
            return True, "ok"

    fake_act = Act()
    frames = tmp_path / "frames"
    frames.mkdir(exist_ok=True)
    _make_jpegs(frames, n=1)
    plan = tmp_path / "plan.txt"
    plan.write_text("EXPECTED: click the thing\nclick_xy 10 20\n")

    monkeypatch.setenv("DESKTOP_PLANNER_FAKE", str(plan))
    monkeypatch.setenv("DESKTOP_DECIDER_FAKE",
                       '{"done": 0.0, "anomaly": 0.0, "needs_user": "none"}')
    monkeypatch.setenv("DESKTOP_TASKS_FILE", str(tmp_path / "t.jsonl"))
    monkeypatch.setenv("DESKTOP_NOTES_FILE", str(tmp_path / "n.json"))
    monkeypatch.setattr(brain, "InputMonitor", Monitor)
    monkeypatch.setattr(brain, "_load_act", lambda: fake_act)
    monkeypatch.setattr(brain, "_HIT_SETTLE_TIMEOUT_S", 0.01)
    monkeypatch.setattr(brain.ax_tree, "get_ax_tree", lambda **kw: [])
    monkeypatch.setattr(brain.ax_tree, "focused_element_info",
                        lambda **kw: None)
    monkeypatch.setattr(brain.ax_tree, "element_chain", hit_chain)
    monkeypatch.setattr(brain.ax_tree, "window_frames", window_frames)
    monkeypatch.setattr(brain.mapping, "display_bounds",
                        lambda: (0.0, 0.0, 100.0, 100.0))
    monkeypatch.setattr(brain.focus, "frontmost_pid", lambda *a: 42)
    monkeypatch.setattr(brain.focus, "make_front_app", lambda: object())
    monkeypatch.setattr(brain.focus, "bring_to_front",
                        lambda front, pid: "activate")
    monkeypatch.setattr(brain.host, "is_host_pid", lambda pid: False)
    monkeypatch.setattr(safety, "approval_prompt", lambda cmd: True)

    capture.set_frame_source(capture.ReplaySource(str(frames)))
    try:
        result = brain.run_task("click it", dry_run=False, max_steps=2,
                                work_dir=str(tmp_path / "work"))
    finally:
        capture.set_frame_source(None)
    return result, fake_act


def test_approved_click_on_foreign_app_is_refused(monkeypatch, tmp_path):
    """Post-approval hit test still lands on another app → refuse, never
    execute (the Space-transition / wrong-window case)."""
    result, act = _approved_click_xy_run(
        monkeypatch, tmp_path,
        hit_chain=lambda x, y, pid=None: [_pid_el(999)],
        window_frames=lambda pid: [(0, 0, 100, 100)])
    assert not any("click_xy" in e for e in act.executed)
    assert any("another app" in h or "unknown target" in h
               for h in result["history"])


def test_approved_click_empty_hit_inside_window_executes(monkeypatch, tmp_path):
    """Chromium-style gap: approved click, hit test empty, but the point
    is verifiably inside the target app's window and it is frontmost →
    the approved click may run."""
    result, act = _approved_click_xy_run(
        monkeypatch, tmp_path,
        hit_chain=lambda x, y, pid=None: [],
        window_frames=lambda pid: [(0, 0, 100, 100)])
    assert any("click_xy" in e for e in act.executed)


def test_approved_click_empty_hit_outside_window_refused(monkeypatch, tmp_path):
    """Empty hit test AND point outside every target window → the click
    would land on the desktop/another Space → refuse."""
    result, act = _approved_click_xy_run(
        monkeypatch, tmp_path,
        hit_chain=lambda x, y, pid=None: [],
        window_frames=lambda pid: [(0, 0, 5, 5)])
    assert not any("click_xy" in e for e in act.executed)
    assert any("target unknown" in h for h in result["history"])
