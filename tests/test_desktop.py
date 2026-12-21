"""Tests for src/desktop — the distilled freefall agent.

Safe by design: replay frames + fake planner/decider mean no live screen,
no LLM calls, and no synthetic input events (fixtures only emit `wait`,
which sleeps)."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.desktop import (capture, decide, instant, notes, planner,  # noqa: E402
                         safety, tasks)
from src.desktop.decide import Question  # noqa: E402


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

@pytest.mark.skipif(sys.platform != "darwin",
                    reason="desktop agent requires macOS frameworks")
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
