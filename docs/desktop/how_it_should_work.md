# Desktop agent: how the loop works

This describes the implemented macOS text-in/text-out loop in `src/desktop/` after the P1–P4 safety/parity fixes and the hit-test ownership work. `features.md` tracks per-feature status; `functionalities.md` documents the command language.

## Startup

1. `python -m src.desktop.main` parses the goal and flags.
2. `--doctor` checks API keys, Screen Recording, Accessibility, the input monitor, and provider chains. It makes no agent run and no LLM call.
3. `--replay DIR` installs a `ReplaySource`, so `capture_frame()` returns recorded images instead of calling `screencapture`.
4. `--background APP` resolves or launches `APP` without activating it, records its pid in `act`, and scopes AX reads and pid-targeted input to that app.
5. `brain.run_task()` starts `InputMonitor`, wires `act.set_synthetic_hook()`, and records the host terminal/app that owns the CLI so keyboard and pointer input are never sent back to it.

## One planner step

For each step, up to `max_steps`:

1. **Stop check.** If F13 (or `DESKTOP_STOP_KEY`) was pressed, finish with `status="stopped"`.
2. **Pause-on-input.** Outside background mode, wait while the user is active. Background mode does not pause for input in other apps.
3. **Background target check.** If the requested background app exited or its pid changed, finish with `needs_user`.
4. **Capture.** Take the current screen frame. A capture failure is recorded and counted; more than three consecutive failures ends as `stuck`.
5. **AX snapshot.** Read the focused app's interactive AX elements, or the background app's elements when `--background` is active. AX failure does not stop the step, but the planner gets an empty tree and safety checks that need AX fail closed where required.
6. **Planner call.** Send the goal, bounded history, AX text, screenshot, cursor position, app note, and background restriction to the provider chain. Provider fallback is allowed only for transient/unavailable-model failures; auth and malformed-request failures must not be silently hidden.
7. **Stale-plan check.** If the screen or AX state changed while the planner was thinking and the agent did not cause it, discard the batch and replan, up to a small replan limit.
8. **Parse.** Split the response into `EXPECTED:` plus command lines. Invalid or empty batches count as a failed batch.

## Executing a batch

Commands run in order, with at most five action commands per batch.

Before each action:

1. Handle control commands:
   - `done` marks planner-claimed completion and stops the batch.
   - `done_batch` ends the batch without claiming task completion.
   - `ask_user` asks the human, records the answer, and replans.
2. Enforce the batch action cap.
3. In background mode, refuse system-wide shortcuts and `open` commands for apps other than the target.
4. Apply the repeated-action guard. A third identical run with no screen change is skipped; if every action in the batch was skipped as repeats, the run ends `stuck`.
5. Refresh the AX tree and re-check the command precondition. A failed precondition aborts the rest of the batch.
6. Classify risk with one shared command parser. `BLOCKED` commands never run. `NEEDS_APPROVAL` commands ask the user; only `y`/`yes` approves.
7. For terminal prompts, flush stdin type-ahead first. Before sending approved keyboard/pointer input, wait for the user to be idle, reactivate the recorded target app, verify it is frontmost, take a fresh AX tree, and re-run the precondition. Any failure refuses the command.
8. For coordinate verbs (`click_xy`, `double_xy`, `right_xy`, `drag`, `hold`, `release`), the approval path additionally polls the AX hit test for up to ~1.5s until it reflects the approved app — macOS Space transitions are asynchronous and `lsappinfo` reports frontmost before the switch finishes. The hit test must also verify element ownership (`AXUIElementGetPid`): a chain owned by a different app is refused, never executed. A persistently empty hit is allowed only when the point lies inside the target app's AX window frames and the app is verified frontmost (covers Chromium apps, which expose browser chrome but no web-content AX); otherwise the command is refused.
9. Execute through `act.execute()`.

After each command:

- Record success/failure and a short observation in bounded history.
- For `type`, verify the expected text in the correct AX value field when AX can prove it; inconclusive verification must not be reported as a definite failure.
- Stop the batch after a layout-changing command.
- Abort the batch on precondition failure, refusal, executor failure, or a changed background target.

## After the batch

1. If commands ran, settle until the screen responds or a short timeout expires.
2. Compare pre/post screen and AX state.
3. Mark an anomaly when a click produced no observable response.
4. Call the decider only when required: planner claimed done, anomaly detected, `ask_user` was emitted, or the early task-level done check is due.
5. `done` requires a decider probability above threshold. Planner-claimed done with no usable verdict is `unverified`, not silently trusted.
6. `needs_user` from the decider asks the human; only an explicit approval answer continues, and anything else ends `needs_user`.
7. If actions ran but the planner did not claim done, an early task-level done check may finish the run as `done`.
8. Update repeated-action and consecutive-failure bookkeeping, then loop or finish.

## Failure behavior

| Failure | Expected result |
|---|---|
| Screen capture fails | Record the error; continue until the consecutive-failure cap, then `stuck`. |
| AX read fails | Continue with an empty/degraded tree; safety checks that cannot prove safety fail closed. |
| All planner providers fail | Record `PlannerExhausted`; continue until the failure cap, then `stuck`. |
| Planner output is malformed | Treat the batch as failed and replan. |
| Screen changes during planning | Discard the stale batch and replan on a fresh frame. |
| Precondition fails | Abort the batch; do not execute later commands. |
| Safety returns `BLOCKED` | Skip the command; it never executes. |
| User denies approval or gives no answer | Skip/refuse the command; fail closed. |
| Refocus or frontmost verification fails | Refuse the approved input command. |
| Hit test lands on another app's elements after approval | Refuse — the click would hit the wrong app. |
| Hit test stays empty after approval and point is outside the target's windows | Refuse — target unknown. |
| Executor returns failure | Record it, abort the batch, and count it toward consecutive failures. |
| Decider is unavailable for planner-claimed done | Return `unverified`. |
| User answers anything other than `y`/`yes` to a required prompt | End as `needs_user` or skip the gated action according to prompt type. |
| F13 pressed | Release held input, clear background targeting, and return `stopped`. |
| `max_steps` reached | Return `stuck`. |
