# MEGAPLAN — Freefall Distillation (macOS, text-only)

> **Status: implemented and merged to `main`.** All core-loop and Phase 2
> features shipped, plus the P1–P4 safety/parity hardening in
> `docs/desktop/implementationplan.md` and the hit-test ownership work in
> `docs/desktop/mac_smoke_test.md` §10. This document remains the original
> spec; `docs/desktop/features.md` tracks current per-feature status.

Distill the core loop of [freefall](https://github.com/walidboulanouar/freefall) —
voice+screen computer-use agent — into a macOS-only, **text-in/text-out CLI**
agent living in `src/desktop/`. No voice, no app shell, no cross-platform.

## Features we WILL have

| # | Feature | Module |
|---|---------|--------|
| 1 | Screen capture: full screenshot + downscaled JPEG for vision, perceptual change-gating | `capture.py` |
| 2 | Accessibility tree: focused-app AXUIElement walk → compact interactive-element list | `ax_tree.py` |
| 3 | Executor: `click_el` (AXPress → CGEvent fallback), `click_xy`, `type`, `key`, `scroll`, `wait` | `act.py` |
| 4 | Precondition recheck: re-resolve target element before every action; abort batch on mismatch | `act.py` |
| 5 | Planner brain: emits `EXPECTED:` line + 3–5 commands, one per line; batches abort on layout change | `brain.py` |
| 6 | Planner providers w/ fallback: `gemini-3.5-flash-lite` (Google, confirmed vision) → `gemma-4-31b-it` (Google) → `nvidia/nemotron-3.5-super-vl:free` (OpenRouter) | `planner.py` |
| 7 | Decider: typed `noul`/`choice`/`score` questions via Decisions API; conditional invocation only | `decide.py` |
| 8 | Decider providers: `gemini-decision-1` (Google, 10K/day) → `pplx-decider-v1.3:free` → `pplx-decider-flash-v1.3:free` → `nemotron-3.5-decision-8b:free` (OpenRouter) → local heuristic | `decide.py` |
| 9 | Local safety rules: send/delete/pay/credentials/quit-close patterns → approval gate; fail-closed | `safety.py` |
| 10 | Pause-on-input: any real user mouse/keyboard activity pauses agent until resumed | `input_monitor.py` |
| 11 | Conditional decider verification: only on final batch, local-detected anomaly, or `needs_user` | `brain.py` |
| 12 | CLI: `python -m src.desktop.main "task"`, `--dry-run`, `--doctor`, `--max-steps` | `main.py` |
| 13 | macOS permission preflight (Screen Recording + Accessibility) with plain-language fixes | `main.py`/`doctor` |

## Features we will NOT have

- Voice/STT/TTS, push-to-talk, audio pipeline (`freefall/audio/`)
- Native SwiftUI app, menu-bar icon, companion overlay, DMG/pkg packaging
- Windows/Linux support or platform abstraction layers
- MCP server, FastAPI/web UI, run visualizer (existing `src/api/` stays untouched)
- Guide/Point/Dry-run visual modes, `live/`, `tasks/`, `point/` modules
- LangGraph plan-execute nodes — this is a **new brain**, not a patch of `src/agents/`
- Persistent memory, user profiles, app notes
- Sub-agent delegation / recursive language model tricks
- Browser-use/DOM tooling (AX tree + screenshots cover it)

## Core loop (locked spec)

```
planner call: goal + history + AX tree text + latest screenshot (every call)
  → emits: EXPECTED: <outcome>  then 3–5 commands, one per line
per command, BEFORE acting:
  → re-verify precondition vs CURRENT AX state (element exists, same role/bounds)
  → local rules gate (send/delete/pay/creds/quit → CLI approval)
  → batch aborts on: precondition fail, refusal, or layout-changing action
executor runs surviving commands
  → decider call ONLY IF: planner marked final | local anomaly
    (frame unchanged after click, unexpected dialog/login wall in AX diff)
    | needs_user decision required
  → questions batched in ONE call: done (noul), anomaly (noul),
    needs_user (choice: none|approval|login/captcha|stuck)
  → 429 after fallback chain → default "incomplete", next planner call
```

Invariants: fail-closed everywhere; ~2 LLM calls per batch max; decider quota
(Google 10K/day) is abundant, OpenRouter 50/day pool reserved for planner.

## Planner command language

```
EXPECTED: <one-line expected outcome for this batch>
click_el <index|title-substring>     # AXPress, fallback click center
click_xy <x> <y>
type <text>
key <combo>                           # e.g. "cmd+s", "return", "esc"
scroll <dx> <dy>
wait <seconds>
done                                  # task complete
done_batch                            # batch boundary marker (optional)
ask_user <question>                   # pause for human answer
```

## Module interfaces (agents MUST code against these)

### `src/desktop/capture.py`
```python
@dataclass
class Frame:
    path: str            # JPEG path on disk
    width: int
    height: int
    timestamp: float
    dhash: int           # difference hash for change detection

def capture_frame(work_dir: str) -> Frame
    # `screencapture -x` → sips downscale to <=1280px JPEG q70 → dhash
def frames_differ(a: Frame, b: Frame) -> bool  # hamming distance > threshold
```

### `src/desktop/ax_tree.py`
```python
@dataclass
class AXElement:
    index: int
    role: str            # AXButton, AXTextField, ...
    title: str           # AXTitle/AXDescription/AXValue summary
    x: float; y: float; w: float; h: float
    actions: list[str]   # e.g. ["AXPress"]
    pid: int | None

def get_focused_app() -> str
def get_ax_tree(max_nodes: int = 80) -> list[AXElement]   # interactive only
def element_summary(tree: list[AXElement]) -> str        # prompt-ready text
def resolve_element(tree, ref: str) -> AXElement | None  # by index or substring
def snapshot_hash(tree) -> str                           # for AX diff anomaly check
```
Uses `pyobjc-framework-ApplicationServices` (AXUIElementCopyAttributeValue on
the system-wide element → focused app → windows → children). Interactive =
roles in {button, link, textfield, checkbox, radio, popup, menuitem, slider,
combobox, searchfield, tab, cell, row, switch, incrementor, decrementor} or
has AXPress action.

### `src/desktop/safety.py`
```python
@dataclass
class Command:
    name: str            # click_el, type, key, ...
    args: list[str]
    raw: str

class Risk(Enum): LOW / NEEDS_APPROVAL / BLOCKED

def parse_command(line: str) -> Command | None
def classify(cmd: Command, ax_tree) -> Risk
    # BLOCKED: typing into AXSecureTextField role; shell metachars in type args
def approval_prompt(cmd: Command) -> bool   # CLI y/n, default no
def is_layout_changing(cmd: Command) -> bool
```

### `src/desktop/input_monitor.py`
```python
class InputMonitor:
    def __init__(self): ...
    def start(self) -> None    # NSEvent global monitor → sets self.paused
    def stop(self) -> None
    @property
    def user_active(self) -> bool  # True while real input detected recently
    def wait_if_paused(self, timeout: float = 0.2) -> None
```
Any CGEvent/NSEvent mouse-or-key event → pause agent ~1.5s after last event.

### `src/desktop/act.py`
```python
def precondition_ok(cmd: Command, tree: list[AXElement]) -> tuple[bool, str]
    # click_el: re-resolve element, verify role+bounds within tolerance
def execute(cmd: Command, tree: list[AXElement]) -> tuple[bool, str]
    # AXPress first for click_el; CGEvent (Quartz) fallback for xy/type/key/scroll
    # returns (success, observation string for history)
```
Quartz via `pyobjc-framework-Quartz` (CGEventCreateMouseEvent, CGEventCreateKeyboardEvent,
CGEventPost). `type` uses CGEventKeyboardSetUnicodeString per char.

### `src/desktop/decide.py`
```python
@dataclass
class Question:
    name: str                       # done | anomaly | needs_user
    kind: Literal["noul","choice","score"]
    instructions: str
    options: list[str] | None = None   # choice only
    levels: list[str] | None = None    # score rubric

@dataclass
class Answer:
    name: str
    kind: str
    probability: float | None = None
    choice: str | None = None
    probabilities: dict[str, float] | None = None   # choice: per-option probs
    score: float | None = None
    confidence: float | None = None
    backend: str = ""

def decide(state: dict, questions: list[Question]) -> dict[str, Answer]
    # tries providers in DECIDER_FALLBACK order; MalformedDecision → next;
    # all fail → local heuristic answers; returns answers keyed by name
```
Provider chain (env `DECIDER_MODELS`, default order):
`google:gemini-decision-1` → `openrouter:perplexity/pplx-decider-v1.3:free` →
`openrouter:perplexity/pplx-decider-flash-v1.3:free` →
`openrouter:nvidia/nemotron-3.5-decision-8b:free` → `local`
OpenRouter Decisions API: `POST https://openrouter.ai/api/v1/decisions`,
body `{model, state, questions:{name:{type,instructions,criteria}}}`.
Google Decisions API shape: probe `gemini-decision-1` — if it mirrors the same
contract use it, else skip to OpenRouter providers (decide.py must not crash).
`local` heuristic: keyword/regex floor — never raises.

### `src/desktop/planner.py`
```python
def plan_next(goal: str, history: list[str], ax_text: str,
              screenshot_path: str, step: int) -> str
    # returns raw planner text (EXPECTED: + command lines)
    # provider chain env PLANNER_MODELS default:
    #   google:gemini-3.5-flash-lite → google:gemma-4-31b-it
    #   → openrouter:nvidia/nemotron-3.5-super-vl:free
    # Google: POST /v1beta/models/{m}:generateContent?key=$GEMINI_API_KEY
    #   parts: [text, inline_data jpeg b64]
    # OpenRouter: POST /api/v1/chat/completions, image_url data URL
    # On 503/429/5xx → next provider; all fail → raise PlannerExhausted
```

### `src/desktop/brain.py`
```python
def run_task(goal: str, *, dry_run: bool = False,
             max_steps: int = 25, work_dir: str | None = None) -> dict
    # orchestrates: capture → ax_tree → planner → parse → safety →
    # precondition → execute → conditional decider → repeat
    # returns {"status": "done"|"stuck"|"aborted"|"needs_user",
    #          "steps": int, "history": [...]}
```

### `src/desktop/main.py`
```
python -m src.desktop.main "task" [--dry-run] [--max-steps N] [--doctor]
```
`--doctor`: check GEMINI_API_KEY/OPENROUTER_API_KEY present, Screen Recording +
Accessibility permissions (CGPreflightScreenCaptureAccess /
AXIsProcessTrustedWithOptions), print fixes. No LLM calls.

## Dependencies

`pyobjc-framework-ApplicationServices`, `pyobjc-framework-Quartz`,
`pyobjc-framework-Cocoa` — **already pip-installed** into `.venv` and present
in `requirements.txt` (added by orchestrator). Do not reinstall.

## Verified API shapes (probed live 2026-12-21)

**Google Decisions API** — `POST https://generativelanguage.googleapis.com/v1beta/decisions`,
header `x-goog-api-key: $GEMINI_API_KEY` (or `?key=`). Body:
```json
{"model": "gemini-decision-1",
 "input": "<string|content blocks>",
 "questions": {"done": {"type": "noul", "instructions": "..."},
               "next":  {"type": "choice", "instructions": "...",
                         "criteria": {"none": "...", "stuck": "..."}}}}
```
Response: `{"answers": {"done": {"type":"noul","noul":0.79,"confidence":0.79},
"next": {"type":"choice","choice":"none","probabilities":{...},"confidence":0.8}},
"usage": {...}}` — verified live, HTTP 200. `score` type uses `criteria` as a
list of rubric levels (per Google docs); normalize defensively.

**OpenRouter Decisions API** — `POST https://openrouter.ai/api/v1/decisions`,
header `Authorization: Bearer $OPENROUTER_API_KEY`. Body uses `state` (not
`input`) and `questions` with `type` ∈ {noul, choice, score}, `instructions`,
`criteria` (object for choice, list for score). Response shape per OpenRouter
docs returns typed answers per question; normalize both providers' responses
into the `Answer` dataclass and treat unexpected shapes as MalformedDecision.

**Google generateContent** (planner) — `POST /v1beta/models/{model}:generateContent`,
body `contents: [{parts: [{text}, {inline_data: {mime_type: "image/jpeg",
data: <b64>}}]}]`. Verified: `gemini-3.5-flash-lite` accepts images (HTTP 200).
`gemma-4-31b-it` returned 503 high-demand in probes — keep as fallback only.

**OpenRouter chat completions** (planner fallback) —
`POST https://openrouter.ai/api/v1/chat/completions`, image as
`{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,..."}}`.
Free models currently return 429/503 under load — last resort only.

---

# PHASE 2 — Freefall feature import (high-level parity)

Goal: close the remaining *agent-capability* gap with freefall, then run the
test suite. Product surface (voice app, MCP server, web UI, packaged DMG)
stays out — this is still a CLI agent.

## P2a — Loop parity (brain.py / act.py / planner.py)

| # | Feature | Source in freefall | Effort |
|---|---------|--------------------|--------|
| 1 | **Settle before observe** — wait for screen to react after a batch (frame-change poll, ~1.5s cap) before next planner/decider call | `brain/loop.py` `_settle`, `app_response_timeout_s` | S |
| 2 | **needs_replan watch** — if the screen changes unexpectedly *during* the planner call (user did something, dialog popped), abort the stale batch and replan | `brain/loop.py` `_replan_watch` | M |
| 3 | **Richer planner context** — cursor position, held modifiers, confirmed-commands list and feedback as separate channels (not just history_tail) | `brain/prompt.py` `build_context` | S |
| 4 | **`open "App Name"`** command — launch/focus apps by name via NSWorkspace/AppleScript | `commands.py` `open`, prompt.py | S |
| 5 | **Mouse verbs** — `double`/`right` click variants, `drag x1 y1 x2 y2`, `hold mouse`/`release mouse` | `commands.py`, `act/events.py` | M |
| 6 | **AXPress for click_el** — try `AXUIElementPerformAction(el, kAXPressAction)` first, CGEvent center-click fallback (original spec promised this; currently center-click only) | `act/ax.py` `press()` | S |
| 7 | **Task-level done question** — done verification asks "is the user's GOAL achieved" with screenshot, not just batch expected_outcome | `loop.py` `_verify_done`/`step_done` | S |
| 8 | **Unverified status** — distinguish `done` (decider-confirmed) from `unverified` (planner said done, decider unreachable/failed) | `RunResult.status` values | S |

## P2b — Safety & testability

| # | Feature | Source | Effort |
|---|---------|--------|--------|
| 9 | **Risk floor rule** — element/dialog whose own name matches risky words (Delete, Send, Pay, Submit) forces approval regardless of any score; catches decider variance | `safety/gate.py` `floor()` | S |
| 10 | **Emergency stop** — dedicated hotkey (e.g. F13 or ctrl+cmd+.) kills the run instantly, releases held input | `safety/killswitch.py` | S |
| 11 | **`--replay DIR` fake-screen mode** — feed recorded JPEG frames instead of live capture; enables deterministic E2E tests of the whole loop | `capture/backends.py` + freefall `replay` CLI | M |
| 12 | **Scripted decider/planner fakes** — env-var hooks (`DESKTOP_PLANNER_FAKE`, `DESKTOP_DECIDER_FAKE`) returning canned responses for tests | `decide/fake.py`, `providers/fake.py` | S |
| 13 | **Eval harness** — JSONL task suite (goal + expected status) runnable via replay mode; success-rate report | `bench_live.py` concept | M |

## P2c — Convenience (quota savers)

| # | Feature | Source | Effort |
|---|---------|--------|--------|
| 14 | **Instant commands** — small grammar matched *before* any model call: "click", "type X", "scroll down", "press cmd+space", "again"; saves planner calls entirely | `instant.py` | M |
| 15 | **Per-app notes** — `~/.config/desktop-agent/notes.json` {"Safari": "prefer reader mode"} injected into planner prompt for the frontmost app | `app_notes.py` | S |
| 16) **Task store** — JSON file of runs (goal, status, steps, history) for `--history` review; no SQLite | `tasks/` concept, simplified | S |

## Explicitly still OUT (product surface, not agent capability)

- Voice/STT/TTS, push-to-talk, realtime live sessions (`audio/`, `live/`)
- MCP server, `serve`, web UI, run visualizer (`server/`, `mcp/`)
- Draw/point/guide overlay modes (need a GUI companion — `draw.py`, `point/`)
- Windows/Linux, platform abstraction
- Model catalog management, auto-update, telemetry
- Browser-use/DOM tooling, persistent memory/RAG

## Test plan (after import)

1. **Unit**: command parsing (new verbs), instant-command grammar, floor rule, repeat guard edge cases, replay-mode frame feeding.
2. **Replay E2E**: recorded frame sequences → assert status transitions without touching the screen.
3. **Live smoke** (manual, user-run): spotlight task, open-app task, type-into-field task — the three canonical flows.
4. **Regression**: re-run the exact failing scenarios from this session (cmd+space loop, 503 storm, decider done-rejection).

## Build order

Wave A (parallel): #1 settle, #4 open, #6 AXPress, #7 done-question, #9 floor, #10 kill switch, #12 fakes
Wave B: #2 replan watch, #3 context, #5 mouse verbs, #8 unverified, #11 replay, #14 instant, #15 notes, #16 task store
Wave C: #13 eval harness + full test pass
