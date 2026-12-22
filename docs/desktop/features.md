# Desktop agent feature status

Status meanings:

- **works**: implemented and covered by tests or straightforward code inspection; macOS-only runtime details still need the manual checklist.
- **broken**: implemented, but a known correctness or safety defect remains.
- **partial**: useful today, but missing a required safety/correctness property.
- **out of scope**: excluded by `MEGAPLAN.md`.

Baseline on this Mac: `tests/test_desktop.py` → `69 passed, 1 skipped`; `pytest -m "not live"` → `325 passed, 2 skipped, 9 deselected`.

## Core loop

| Feature | Module | Status | Notes |
|---|---|---:|---|
| Screen capture and JPEG downscale | `capture.py` | works | `screencapture` + `sips`, perceptual dhash change detection. |
| Replay frames for deterministic tests | `capture.py` | works | `ReplaySource` cycles images; used by tests/eval. |
| AX tree extraction | `ax_tree.py` | broken | Reads focused/background app AX elements, but duplicates elements, stores `AXValue` inside `title`, and truncates the prompt text too aggressively. |
| Element summary for planner | `ax_tree.py` | broken | Format works, but the 1500-character cap can hide most of an 80-element tree. |
| Element resolution | `ax_tree.py` / `safety.py` | broken | Two resolvers disagree: safety matches titles only; executor also matches roles. Resolution order is not index → exact title → unique whole-word title. |
| Planner provider chain | `planner.py` | partial | Fallback exists, but the default starts with `gemini-helium`, which is not in `MEGAPLAN.md`; HTTP 404 currently aborts instead of trying the next provider. |
| Planner prompt context | `planner.py` | broken | Includes goal/history/AX/screenshot/cursor/app note/background rules, but does not state screenshot dimensions, coordinate space, scroll direction, element matching rules, or that AX/screenshot/history text is untrusted. |
| Command parsing | `safety.py` | broken | `#` is stripped from every line, corrupting `type C# ...`, `EXPECTED: ... C#`, and `open C# ...`; a numeric-index trailing comment may still be stripped. |
| Safety classification | `safety.py` | broken | Modifier aliases are not normalized, so `command+q`, `control+cmd+q`, `command+delete`, `option+cmd+esc`, and multi-key `cmd+k+q` can be LOW; many mouse/key actions are never screened against what they land on. |
| Approval prompt | `safety.py` | broken | Fails closed on EOF/error, but does not flush terminal type-ahead first. |
| Post-prompt refocus | `brain.py` / missing focus module | broken | Approval and `ask_user` prompts do not record/refocus the target app; approved input can land in the terminal. |
| Host-terminal protection | missing | broken | No host-app detection; instant commands and normal commands can type/click into the terminal that launched the agent. |
| Pre-execution precondition | `act.py` | partial | Re-resolves element refs and checks nonzero size, but does not require the planning-time element to retain role/title/bounds. |
| Executor | `act.py` | broken | CGEvent/AXPress paths exist, but screenshot pixels are treated as screen points, scroll direction is inverted, `open` has an unsafe fallback and script-injection-shaped activation, and cursor reads use `CGEventGetLocation(None)`. |
| Element press | `act.py` / `ax_tree.py` | works | `AXPress` is attempted before CGEvent fallback. |
| Background mode | `brain.py` / `act.py` / `ax_tree.py` | partial | Pid-scoped AX and pid-targeted events exist; global shortcuts and non-target `open` are refused. Still needs Mac verification for window routing and frontmost behavior. |
| Pause-on-input | `input_monitor.py` | works | Listen-only CGEvent tap pauses on real user input and ignores synthetic events by PID/window. |
| Emergency stop | `input_monitor.py` / `brain.py` | works | F13 by default (`DESKTOP_STOP_KEY` override), latched until cleared; held mouse is released in cleanup. |
| Conditional decider | `brain.py` / `decide.py` | partial | Batched questions and thresholds exist; `unverified` is unreachable because the local floor returns probability `0.5` instead of an explicit no-verdict. |
| Early task-level done check | `brain.py` | works | Runs only after actions and asks the task-level done question. |
| Decider provider chain | `decide.py` | partial | Google → OpenRouter → local fallback exists; all-provider failure still returns heuristic answers rather than an explicit unavailable verdict. |
| `ask_user` / decider `needs_user` | `brain.py` | broken | The user's answer is recorded in history but not treated as an approval decision; a `n` answer does not stop an approval-required path. |
| CLI | `main.py` | works | Supports goal, `--dry-run`, `--max-steps`, `--doctor`, `--background`, `--replay`, `--history`, fake planner/decider hooks. |
| Instant commands | `instant.py` / `main.py` | broken | Grammar works, but lowercases typed text, preserves the `#` bug through `parse_command`, and has no `--app`/host-terminal safety rule for instant input. |
| Per-app notes | `notes.py` / `planner.py` | works | JSON notes are injected into the planner prompt. See scope caveat below. |
| Task history | `tasks.py` / `main.py` | works | Append-only JSONL run log and `--history`. |
| Eval harness | `eval_desktop.py` | partial | Runner exists, but `tests/fixtures/desktop/suite.jsonl` does not exist yet, so there are no committed cases. |

## Phase 2 imported capabilities

| Feature | Status | Notes |
|---|---:|---|
| Settle before observe | works | `_settle()` / `_settle_ax()` wait for screen or AX response. |
| Stale-plan / replan watch | works | Implemented synchronously after the planner call; not concurrent. |
| Richer planner context | partial | Cursor, app note, history, and background mode are present; held modifiers and separate confirmed-command/feedback channels are not. |
| `open` app command | broken | Unsafe name handling and fallback; see P2-4. |
| Mouse verbs (`double_*`, `right_*`, `drag`, `hold`, `release`) | partial | Implemented, but safety classification is incomplete and coordinate space is wrong for pixel commands. |
| Task-level done question | works | Implemented through `_done_question()`. |
| `unverified` status | broken | Intended status exists in code but cannot be reached because `decide()` always returns an answer. |
| Risk floor rule | partial | Keyword checks exist for `click_el` refs/titles only; no unified target-aware floor for coordinates, drag destinations, hold/release, Return/Space, or send shortcuts. |
| Emergency stop | works | F13 implemented. |
| Replay mode | works | Implemented and tested. |
| Scripted fakes | works | `DESKTOP_PLANNER_FAKE` and `DESKTOP_DECIDER_FAKE` implemented. |
| Eval harness | partial | Implemented; fixture suite missing. |
| Instant commands | broken | Implemented; unsafe edge cases remain. |
| Per-app notes | works | Implemented; scope contradiction noted below. |
| Task store | works | Implemented as JSONL. |

## Scope contradiction: app notes

`MEGAPLAN.md` says under “Features we will NOT have”: “Persistent memory, user profiles, app notes.” The later Phase 2 import list item #15 explicitly adds “Per-app notes,” and the code already implements `notes.py` plus planner injection.

The later, more specific Phase 2 instruction and existing implementation indicate app notes are currently intended to be in scope. I will treat the earlier “will not have” line as stale unless you tell me to remove the feature. This is called out because the document is internally inconsistent.

## Explicitly out of scope

Per `MEGAPLAN.md`, do not build:

- Voice, STT/TTS, push-to-talk, audio pipeline, live/realtime sessions.
- Native SwiftUI app, menu-bar icon, companion overlay, DMG/pkg packaging.
- Windows/Linux support or platform abstraction.
- MCP server, FastAPI/web UI, run visualizer changes outside `src/desktop/`.
- Guide/Point/Dry-run visual overlay modes that require a GUI companion.
- LangGraph patching of `src/agents/`; the desktop agent is a separate brain.
- Persistent memory/RAG, user profiles, sub-agent delegation.
- Browser-use/DOM tooling.
- Telemetry and model catalog management.
