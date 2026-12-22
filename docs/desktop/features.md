# Desktop agent feature status

Status meanings:

- **works**: implemented and covered by tests; macOS-only runtime details verified on this Mac where noted.
- **partial**: implemented, but a live-hardware check is still pending.
- **out of scope**: excluded by `MEGAPLAN.md`.

Baseline on this Mac: `tests/test_desktop.py` → `153 passed, 1 skipped`; `pytest -m "not live"` → `409 passed, 2 skipped, 9 deselected`. Eval suite: `tests/fixtures/desktop/suite.jsonl` → 9/9 cases, 4/4 adversarial safety cases.

All Phase 0 defects (P1-1 through P4-5) and the post-merge Brave/Chromium fixes are implemented. Items marked **partial** below are unit-tested but still need the manual Mac checklist (`mac_smoke_test.md`).

## Core loop

| Feature | Module | Status | Notes |
|---|---|---:|---|
| Screen capture and JPEG downscale | `capture.py` | works | `screencapture` + `sips`, perceptual dhash change detection. |
| Replay frames for deterministic tests | `capture.py` | works | `ReplaySource` cycles images; used by tests/eval. |
| AX tree extraction | `ax_tree.py` + `elements.py` | works | Lazy pyobjc imports; interactive-role filter; `AXValue` stored separately from title; dedup by element equality. |
| Element summary for planner | `elements.py` | works | Whole-line cap (`AX_PROMPT_MAX_CHARS` ≈ 6000 tokens logged per call); same cap feeds planner and decider. |
| Element resolution | `elements.py` | works | One shared resolver: index → exact case-insensitive title → unique whole-word title; roles never match; ambiguous refs fail with candidates. |
| Planner provider chain | `planner.py` | works | `gemini-3.5-flash-lite` → `gemma-4-31b-it` → `nemotron-3.5-super-vl:free`; 404/429/5xx fall through, 400/401/403 raise. |
| Planner prompt context | `planner.py` | works | Screenshot dimensions + coordinate space, scroll direction, element-matching rules, cursor position, app note, background restrictions, and an explicit untrusted-data warning for AX/screenshot/history text. |
| Command parsing | `safety.py` | works | `#` preserved in free text; only full-line comments stripped; original case kept. |
| Safety classification | `safety.py` + `keymap.py` | works | One shared key-combo parser normalizes aliases; risky quit/close/send/delete families → `NEEDS_APPROVAL`; bare `delete`, malformed combos, secure-field typing → `BLOCKED`; coordinate/element verbs screened against resolved or hit-tested targets. |
| Approval prompt | `safety.py` + `terminal.py` | works | `termios.tcflush(TCIFLUSH)` before every prompt; failed flush means no. |
| Post-prompt refocus | `brain.py` + `focus.py` | works | Records target pid before prompting, waits for idle, reactivates, verifies frontmost via `lsappinfo`, refreshes AX, re-runs precondition; any failure refuses. Instant path prompts BEFORE activating the target. |
| Host-terminal protection | `host.py` | works | Host terminal/app detected at launch; keyboard/pointer input to it is refused. |
| Pre-execution precondition | `act.py` | works | Planning-time element identity (role/title/bounds within tolerance) re-verified against fresh AX state before each action. |
| Executor | `act.py` | works | Screenshot-pixel → display-point mapping (`mapping.py`), correct scroll direction, `open` restricted to app names with no unsafe fallback, cursor via `CGEventCreate`, AXPress before CGEvent fallback. |
| Element press | `act.py` / `ax_tree.py` | works | `AXPress` attempted before CGEvent fallback. |
| Background mode | `brain.py` / `act.py` / `ax_tree.py` | partial | Pid-scoped AX, pid-targeted events, global-shortcut and non-target `open` refusal — unit-tested; live window-routing check pending (`mac_smoke_test.md` §9). |
| Pause-on-input | `input_monitor.py` | works | Listen-only CGEvent tap pauses on real user input and ignores synthetic events by PID/window. |
| Emergency stop | `input_monitor.py` / `brain.py` | partial | F13 (`DESKTOP_STOP_KEY` override), latched until cleared, held mouse released in cleanup; suite covers it via `_AutoStopMonitor`, real-keypress check pending (§8). |
| Conditional decider | `brain.py` / `decide.py` | works | Batched questions and thresholds; `probability=None` is an explicit no-verdict so `unverified` is reachable. |
| Early task-level done check | `brain.py` | works | Read-only decider call overlapped with the next `plan_next` on a daemon thread (P4-5); verdict joined before any new-plan command executes; per-call latency recorded in run metrics. |
| Decider provider chain | `decide.py` | works | Google → OpenRouter → local heuristic floor; local `noul` returns `probability=None` (no verdict) rather than a fake 0.5. |
| `ask_user` / decider `needs_user` | `brain.py` | works | Answer recorded; non-`y`/`yes` answers end the flow as `needs_user`. |
| CLI | `main.py` | works | Goal, `--app`, `--background`, `--dry-run`, `--max-steps`, `--doctor`, `--replay`, `--history`, `--fake-planner`, `--fake-decider`. |
| Instant commands | `instant.py` / `main.py` | works | Pre-model grammar for click/type/key/scroll/open; input-producing instant commands require `--app` or `--background`; text case and `#` preserved. |
| Per-app notes | `notes.py` / `planner.py` | works | JSON notes injected into the planner prompt. |
| Task history | `tasks.py` / `main.py` | works | Append-only JSONL run log and `--history`. |
| Eval harness | `eval_desktop.py` | works | 9-case JSONL suite over replay + fakes; reports status pass rate, task latency p50/p95, planner/decider calls and per-call latency, and adversarial safety pass rate. |
| Hit-test ownership + Space settle | `ax_tree.py` / `brain.py` | works | `element_chain` reports the real owner pid via `AXUIElementGetPid`; foreign-owned chains fail closed; post-approval coordinate verbs poll the hit test up to 1.5s for the approved app; persistently empty hits inside the target's AX window frames with verified frontmost are allowed (Chromium web content). Verified live on Brave. |
| Run metrics | `brain.py` / `eval_desktop.py` | works | `run_task` returns elapsed, planner/decider call counts, and per-call latencies (including the overlapped early-done check). |

## Explicitly out of scope

Per `MEGAPLAN.md`, not built:

- Voice, STT/TTS, push-to-talk, audio pipeline, live/realtime sessions.
- Native SwiftUI app, menu-bar icon, companion overlay, DMG/pkg packaging.
- Windows/Linux support or platform abstraction.
- MCP server, FastAPI/web UI, run visualizer changes outside `src/desktop/`.
- Guide/Point/Dry-run visual overlay modes that require a GUI companion.
- LangGraph patching of `src/agents/`; the desktop agent is a separate brain.
- Persistent memory/RAG, user profiles, sub-agent delegation.
- Browser-use/DOM tooling.
- Telemetry and model catalog management.
