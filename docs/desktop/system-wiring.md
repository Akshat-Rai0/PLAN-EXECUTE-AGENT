# Desktop agent system wiring

## Module map

| Module | Responsibility | macOS boundary |
|---|---|---|
| `main.py` | CLI parsing, `--doctor`, `--app`/`--background`/`--replay` setup, instant-command entry, run summary + metrics print | Calls macOS helpers indirectly |
| `brain.py` | Core loop orchestration, batch execution, approval/refocus flow, hit-test settle polling, decider conditions, run metrics | Imports `ax_tree` (lazy pyobjc) and `focus` |
| `planner.py` | Vision planner provider chain and prompt construction | HTTP only; imports cleanly off macOS |
| `decide.py` | Typed decision provider chain and local heuristic floor | HTTP only; imports cleanly off macOS |
| `safety.py` | Command parsing, risk classification, approval prompt, layout heuristic | Pure logic; lazily imports `ax_tree`/`host` for focused-element and terminal checks |
| `keymap.py` | Single shared key-combo parser/normalizer used by safety, layout detection, and executor | Pure Python |
| `elements.py` | Pure `AXElement` model, resolution, summary, snapshot hash | Pure Python — no macOS imports |
| `ax_tree.py` | AX tree walk, focused/background pid resolution, `element_chain` hit-test with real owner pid, `window_frames` | `ApplicationServices`/`Cocoa` lazy-imported inside functions |
| `mapping.py` | Screenshot-pixel → display-point conversion and display bounds | Pure math + lazy CoreGraphics call |
| `act.py` | CGEvent/AX action executor, background pid targeting, held input, element preconditions | Quartz/Cocoa/AppKit lazy imports; module imports off macOS |
| `focus.py` | App activation, frontmost verification via `lsappinfo`, idle wait | `subprocess`/`AppKit` at runtime |
| `host.py` | Host terminal/app detection and exclusion from injected input | `subprocess`/env at runtime |
| `terminal.py` | `termios.tcflush` type-ahead flush before prompts | stdlib only |
| `capture.py` | `screencapture`/`sips` frames, dhash, replay source | External macOS commands at runtime; PIL at module scope |
| `input_monitor.py` | CGEventTap pause-on-input and F13 stop | Quartz imported lazily inside monitor thread |
| `instant.py` | Pre-model command grammar | Pure Python |
| `notes.py` | Per-app JSON notes | Pure Python/filesystem |
| `tasks.py` | Append-only JSONL run history | Pure Python/filesystem |
| `eval_desktop.py` | JSONL suite runner over replay/fakes; metrics + safety aggregation | Imports `brain`/`capture` inside `run_case` |

## Data flow

```mermaid
flowchart TD
    CLI["main.py CLI"] --> Instant{"instant.match_instant?"}
    Instant -- yes --> SafetyParse["safety.parse_command"]
    Instant -- no --> Brain["brain.run_task"]
    SafetyParse --> ActDirect["act.execute"]

    Brain --> Monitor["input_monitor.InputMonitor"]
    Brain --> Capture["capture.capture_frame"]
    Brain --> AX["ax_tree.get_ax_tree / element_summary"]
    Capture --> Frame[("Frame: JPEG path, width, height, dhash")]
    AX --> AXText[("AXElement list + prompt text")]
    Frame --> Planner["planner.plan_next"]
    AXText --> Planner
    Monitor --> Planner
    Planner --> RawPlan["EXPECTED + command lines"]
    RawPlan --> Parse["brain._parse_batch / safety.parse_command"]

    Parse --> Control{"control command?"}
    Control -- "done / done_batch / ask_user" --> ControlPath["batch boundary or human prompt"]
    Control -- action --> BatchRules["batch cap, background rules, repeat guard"]
    BatchRules --> Precondition["fresh AX tree + act.precondition_ok (element identity)"]
    Precondition --> Classify["safety.classify + target-aware hit tests"]
    Classify -- BLOCKED --> Skip["skip command"]
    Classify -- NEEDS_APPROVAL --> Prompt["flush stdin, record target, ask y/N"]
    Prompt -- denied --> Skip
    Prompt -- approved --> Refocus["focus: idle wait → reactivate → verify frontmost → fresh AX → recheck precondition"]
    Refocus -- failed --> Skip
    Refocus -- ok --> HitSettle["coordinate verbs: poll hit test ≤1.5s for approved app pid"]
    HitSettle -- foreign/unknown --> Skip
    HitSettle -- owned or verified-empty --> Execute["act.execute"]
    Classify -- LOW --> Execute
    Execute --> Observe["history observation + optional type verification"]
    Observe --> Layout{"layout-changing?"}
    Layout -- yes --> PostBatch["post-batch settle and decider checks"]
    Layout -- no --> NextCommand["next command in batch"]
    NextCommand --> Precondition

    PostBatch --> Settle["capture/AX settle"]
    Settle --> Decider{"decider required?"}
    Decider -- yes --> Decide["decide.decide batched questions"]
    Decide --> Verdict{"done / unverified / needs_user / continue"}
    Verdict --> Status["brain result status + metrics"]
    Decider -- no --> EarlyDone{"early done check due?"}
    EarlyDone -- yes --> Decide
    EarlyDone -- no --> Loop["next planner step"]
    Loop --> Capture
```

## Important boundaries

1. **Pure logic boundary.** `safety`, `keymap`, `elements`, `instant`, `notes`, `tasks`, `planner`, `decide`, and `mapping` import on Linux. `ax_tree`, `act`, `input_monitor`, `capture`, `focus`, and `host` use macOS APIs only behind lazy/runtime boundaries.
2. **Element boundary.** `elements.py` solely owns `AXElement`, resolution, summary, and snapshot hash; `ax_tree.py` only wraps macOS AX calls.
3. **Coordinate boundary.** Planner commands use screenshot pixels. AX geometry and CGEvent use display points. `mapping.py` converts once, before hit-testing/execution; off-display points are refused.
4. **Hit-test ownership boundary.** `AXUIElementCopyElementAtPosition` returns whatever app is physically at the point — `element_chain` verifies the real owner pid via `AXUIElementGetPid` and foreign chains collapse to "unknown". After approval, coordinate verbs poll the hit test until it reflects the approved app (Space transitions are asynchronous); a persistently empty hit is allowed only inside the target's AX window frames with verified frontmost (covers Chromium, which exposes no web-content AX).
5. **Prompt boundary.** `approval_prompt`, `ask_user`, and decider `needs_user` prompts all flush terminal type-ahead (`terminal.py`) and verify target refocus (`focus.py`) before approved input is sent.
6. **Terminal boundary.** `host.py` identifies the host terminal/app at launch and excludes it from keyboard/pointer injection.
7. **Test boundary.** `ReplaySource`, `DESKTOP_PLANNER_FAKE`, `DESKTOP_DECIDER_FAKE`, `DESKTOP_NOTES_FILE`, and `DESKTOP_TASKS_FILE` are the deterministic seams; the eval suite (`eval_desktop.py`) runs all five terminal statuses plus adversarial safety cases headlessly.

## Current architectural notes

- All P0 hazards are resolved: `ax_tree` lazy-imports pyobjc, one element resolver lives in `elements.py`, one key parser lives in `keymap.py`, and coordinate spaces are separated by `mapping.py`.
- Module-global state (`_FRAME_SOURCE`, `_TARGET_PID`, held mouse state, env-configured fakes) remains explicit and is reset between eval cases (`eval_desktop.run_case` clears fake env vars per case).
- `run_task` returns a `metrics` dict (elapsed, planner/decider calls and latencies) consumed by `eval_desktop` for suite-level p50/p95 reporting.
