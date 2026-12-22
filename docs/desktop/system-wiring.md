# Desktop agent system wiring

## Module map

| Module | Responsibility | macOS boundary |
|---|---|---|
| `main.py` | CLI parsing, `--doctor`, replay/background setup, instant-command entry, run summary | Calls macOS helpers indirectly |
| `brain.py` | Core loop orchestration, batch execution, decider conditions, status result | Imports `ax_tree` at module import time today — must become safe for Linux tests |
| `planner.py` | Vision planner provider chain and prompt construction | HTTP only; imports cleanly off macOS |
| `decide.py` | Typed decision provider chain and local heuristic floor | HTTP only; imports cleanly off macOS |
| `safety.py` | Command parsing, risk classification, approval prompt, layout heuristic | Mostly pure; currently imports `ax_tree` lazily for focused element checks |
| `act.py` | CGEvent/AX action executor, background pid targeting, held input | Quartz/Cocoa/AppKit imports are lazy; module imports off macOS |
| `ax_tree.py` | AX tree walk, focused app/pid resolution, element summary/resolution/hash | **Currently imports `ApplicationServices` and `Cocoa` at module scope** |
| `capture.py` | `screencapture`/`sips` frames, dhash, replay source | Uses external macOS commands at runtime; imports PIL at module scope |
| `input_monitor.py` | CGEventTap pause-on-input and F13 stop | Quartz imported lazily inside monitor thread; module imports off macOS |
| `instant.py` | Pre-model command grammar | Pure Python |
| `notes.py` | Per-app JSON notes | Pure Python/filesystem |
| `tasks.py` | Append-only JSONL run history | Pure Python/filesystem |
| `eval_desktop.py` | JSONL suite runner over replay/fakes | Imports `brain`/`capture` inside `run_case` |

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
    BatchRules --> Precondition["fresh AX tree + act.precondition_ok"]
    Precondition --> Classify["safety.classify + target-aware hit tests"]
    Classify -- BLOCKED --> Skip["skip command"]
    Classify -- NEEDS_APPROVAL --> Prompt["flush stdin, record target, ask y/N, refocus + verify"]
    Prompt -- denied/refocus failed --> Skip
    Prompt -- approved --> Execute["act.execute"]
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
    Verdict --> Status["brain result status"]
    Decider -- no --> EarlyDone{"early done check due?"}
    EarlyDone -- yes --> Decide
    EarlyDone -- no --> Loop["next planner step"]
    Loop --> Capture
```

## Important boundaries

1. **Pure logic boundary.** `safety`, `instant`, `notes`, `tasks`, `planner`, `decide`, and the future shared AX-element module must import on Linux. `ax_tree`, `act`, `input_monitor`, and `capture` may use macOS APIs only behind lazy/runtime boundaries.
2. **Element boundary.** One pure module should own `AXElement`, resolution, summary, and snapshot hash. `ax_tree.py` should only wrap macOS AX calls.
3. **Coordinate boundary.** Planner commands use screenshot pixels. AX geometry and CGEvent use display points. Conversion must happen once, before hit-testing/execution.
4. **Prompt boundary.** `approval_prompt`, `ask_user`, and decider `needs_user` prompts all need type-ahead flushing and target refocus verification.
5. **Terminal boundary.** The host terminal/app must be identified at launch and excluded from keyboard/pointer injection.
6. **Test boundary.** `ReplaySource`, `DESKTOP_PLANNER_FAKE`, `DESKTOP_DECIDER_FAKE`, `DESKTOP_NOTES_FILE`, and `DESKTOP_TASKS_FILE` are the deterministic seams; `test_run_task_fake_e2e` must use them without macOS frameworks.

## Current architectural hazards

- `brain.py` cannot be imported on Linux today because it imports `ax_tree`, which imports pyobjc frameworks at module scope.
- Safety and executor can resolve the same `click_el` ref differently.
- Safety, layout detection, and executor parse key combos differently.
- Screenshot pixels, AX points, and CGEvent points are currently conflated.
- Module-global state (`_FRAME_SOURCE`, `_TARGET_PID`, held mouse state, env-configured fakes) needs explicit reset paths in tests.
