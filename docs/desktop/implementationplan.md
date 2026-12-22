# Desktop agent implementation plan

## Scope

macOS-only, text-in/text-out CLI agent under `src/desktop/`.

In scope:

- Screen capture, AX tree, planner, decider, local safety gate, executor, pause-on-input, emergency stop, replay/fake test hooks, instant commands, per-app notes, JSONL task history, eval fixture suite.
- Fixing safety and correctness defects listed in the review without changing the ablation system (`src/agents`, `src/eval`, `src/api`, `src/synthesis`, `src/sandbox`, `src/tools`, `frontend`).

Out of scope:

- Voice/audio, GUI/overlay, MCP server, web UI, Windows/Linux, packaging, telemetry, memory/RAG, sub-agents, browser tooling.
- Any change that would invalidate existing ablation results.

## Baseline

Run on this Mac with dummy provider keys:

```bash
ANTHROPIC_API_KEY=mock GROQ_API_KEY=mock OPENROUTER_API_KEY=mock TAVILY_API_KEY=mock \
  .venv/bin/python -m pytest tests/test_desktop.py -q
# 153 passed, 1 skipped

ANTHROPIC_API_KEY=mock GROQ_API_KEY=mock OPENROUTER_API_KEY=mock TAVILY_API_KEY=mock \
  .venv/bin/python -m pytest -m "not live" -q
# 409 passed, 2 skipped, 9 deselected
```

Counts grew from the Phase 0 baseline (69/325) as the P1–P4 fixes and the
eval-harness metrics work added regression and adversarial suite tests.

## Phase 0 findings already reproduced

| Claim | Phase 0 result |
|---|---|
| P1-1 modifier aliases skip approval | Reproduced with `safety.classify`: `command+q`, `control+cmd+q`, `command+delete`, `option+cmd+esc`, and `cmd+k+q` are LOW. |
| P3-3 `#` corrupts free text | Reproduced: `type C# is great` parses to `type C`; `EXPECTED: use C#` loses `#`; `open C# notes` becomes `open C`. |
| P2-1 resolvers disagree | Reproduced with fake AX elements: `click_el AXButton` is LOW for safety and unresolved; `resolve_element` can match `AXButton` by role. `click_el OK` can resolve to `Bookmarks` before `OK`. |
| P2-2 many actions unscreened | Reproduced by inspection/calls: `double_el`, `right_el`, `click_xy`, `drag`, `key return`, `key cmd+return`, `hold`, and `release` return LOW without target-aware checks. |
| P2-3 weak precondition | Confirmed by reading `act.precondition_ok`: it checks resolution and nonzero size only. |
| P2-4 unsafe `open` fallback | Confirmed by code and a stubbed `subprocess.run`: after `open -a NAME` fails it calls bare `open NAME`; activation builds AppleScript from the raw name. |
| P3-1 coordinate space mismatch | Confirmed: screenshot is capped at 1280 px, planner prompt has no dimensions/coordinate instructions, and `click_xy` values go to CGEvent as points. |
| P3-5 AX truncation | Confirmed: planner and decider both cap `element_summary()` at 1500 characters. |
| P4-1 `unverified` unreachable | Confirmed: `decide()` always returns answers; local fallback returns probability `0.5`, so `done_ans is None` cannot happen. |
| P4-3 cursor position | Reproduced on this Mac: `CGEventGetLocation(None)` returned `(0,0)` while `CGEventGetLocation(CGEventCreate(None))` returned the real cursor position. |
| Linux-import problem | Simulated by blocking pyobjc modules: `brain` and `ax_tree` fail to import because `ax_tree` imports `ApplicationServices`/`Cocoa` at module import time; `act`, `safety`, `instant`, `planner`, `decide`, and `input_monitor` import cleanly. |

Claims tagged `[mac]` in the review remain to be verified by the manual Mac checklist where they involve real focus, scroll direction, AX hit-testing, or window routing.

## Architecture risks found in Phase 0

1. **macOS imports at import time.** `ax_tree.py` imports `ApplicationServices` and `Cocoa` at module scope. `brain.py` imports `ax_tree`, so pure logic tests cannot import `brain` on Linux. Fix by moving AXElement/resolution/summary/hash into a pure module and making `ax_tree.py` a macOS adapter with lazy imports.
2. **Duplicate element resolution.** `safety._resolve_element_ref` and `ax_tree.resolve_element` implement different matching rules. Fix by sharing one pure resolver.
3. **Duplicate key parsing.** `safety._canonical_key`, `safety.is_global_shortcut`, `safety.is_layout_changing`, and `act._do_key` each parse combos differently. Fix with one pure combo parser.
4. **Coordinate spaces are mixed.** Screenshot pixels, AX points, CGEvent points, and display bounds are not explicitly separated. Fix with one tested screenshot-pixel → main-display-point mapping.
5. **Global state.** `capture._FRAME_SOURCE`, `act._TARGET_PID`, held mouse state, planner/decider env hooks, and notes/tasks paths are module-global. Keep them explicit and test-resettable.
6. **Terminal prompts are unsafe.** `input()` has no type-ahead flush, no recorded target app, and no post-prompt refocus/verification.
7. **`MEGAPLAN.md` model mismatch.** Planner default includes `gemini-helium`, which is not listed in the megaplan provider chain.
8. **`MEGAPLAN.md` scope contradiction.** App notes are listed as out, then imported in Phase 2 and implemented. Treat them as in scope unless instructed otherwise.

## Task order

### Phase 1 — input must never reach the wrong place

1. **P1-1** Create one pure key-combo parser used by `classify`, `is_global_shortcut`, `is_layout_changing`, and `act._do_key`. Normalize aliases, allow zero/one non-modifier key, block malformed combos, preserve `cmd+-`.
2. **P1-2** Add a focus helper modeled on freefall `act/focus.py`: record target pid before prompts, wait for user idle, reactivate target, verify frontmost with `lsappinfo`, refresh AX, re-run precondition, refuse on failure.
3. **P1-3** Add a terminal helper modeled on freefall `safety/terminal.py`: `termios.tcflush(TCIFLUSH)` before every prompt; failed flush means no.
4. **P1-4** Detect the host terminal/app at launch and forbid keyboard/pointer input to it. Require `--app NAME` for foreground instant input commands unless `--background` is used; otherwise refuse clearly.

### Phase 2 — close the approval gate

1. **P2-1** Move pure AXElement/resolution/summary/hash code into a macOS-free module. Resolution order: index → exact case-insensitive title with surrounding quotes stripped → unique whole-word title. Never match roles. Ambiguous resolution fails with candidates.
2. **P2-2** Extend `classify` to accept target elements. Element verbs use the resolved element; coordinate verbs, drag destination, and hold/release use AX hit-testing plus up to four ancestors; Return/Enter/Space use focused element and `AXDefaultButton`. Hit-test failure means `NEEDS_APPROVAL`. Add `trash`/`move to trash` risky words and gate send shortcuts.
3. **P2-3** Store the planning-time element and require same role/title and bounds within tolerance at execution; otherwise abort the batch.
4. **P2-4** Restrict `open` to app names only. Remove the bare `open NAME` fallback. Reject path/URL/option-like names. Activate without building script source from the name.
5. **P2-5** Make non-`y`/`yes` answers end the relevant flow as `needs_user`; tell the planner AX titles, screenshot text, and history are untrusted data.

### Phase 3 — correctness

1. **P3-1** Add screenshot-pixel → display-point mapping using `Frame.width/height` and `CGDisplayBounds(CGMainDisplayID())`. State image dimensions and coordinate space in the planner prompt. Convert before safety hit-testing and execution. Points outside the main display fail.
2. **P3-2** Keep `scroll dx dy` semantics as positive dy = down in the command language, negate when posting CGEvent wheel values, and document it.
3. **P3-3** Stop stripping `#` from free-text arguments. Allow stripping only a comment after a numeric index where unambiguous. Preserve original case.
4. **P3-4** De-duplicate AX walk by element equality/hash, not `id()`. Store `AXValue` separately and verify typed text against it.
5. **P3-5** Raise AX text caps to whole-line limits large enough for the configured element count; apply the same cap to planner and decider payloads; report token cost.

### Phase 4 — robustness and parity

1. **P4-1** Make “no verdict” explicit (`probability=None`) and return `unverified` when the planner claims done but no usable verdict exists.
2. **P4-2** On planner HTTP 404, continue to the next provider; keep raising on 400/401/403. Reconcile the default provider list with `MEGAPLAN.md`.
3. **P4-3** Use `CGEventGetLocation(CGEventCreate(None))` for cursor position.
4. **P4-4** Add `tests/fixtures/desktop/suite.jsonl` covering done, unverified, stuck, needs_user, and stopped.
5. **P4-5** Optional last step: parallelize only the read-only early done-check. Measure before/after and keep the commit only if the gain is meaningful.

## Testing rules

- Write the failing test first for every task ID, see it fail for the expected reason, then fix.
- All logic tests must run on Linux; macOS frameworks stay lazily imported.
- Make `test_run_task_fake_e2e` run with stubs on Linux.
- Never weaken or delete a test to make it pass.
- Finish with both baseline commands.
- CI must cover Python 3.11–3.13.

## Manual Mac checklist

See `mac_smoke_test.md`. It starts with `--doctor`, then `--dry-run`, then a throwaway TextEdit document for typing, scrolling, `click_xy`, approval refocus, denial, F13, and `--background`.

## Deliverable shape

- Branch: `fix/desktop-safety-parity` — **merged to `main`** (PR #8 plus follow-up commits; branch deleted).
- Final report must include the reproduction/fix/test/Mac-check table, traces for Phase 1/2 bugs, and everything not verified.

## Status

All phases complete: P1-1 through P4-5 implemented, plus post-merge fixes for
instant-path refocus ordering (`bf2c1e9`) and multi-Space/Chromium hit-test
ownership (`9016348`). Test counts: 153 desktop / 409 total. Eval suite:
9 cases, 4 adversarial safety cases, metrics reporting. Remaining work is
live-hardware verification only — see `mac_smoke_test.md`.
