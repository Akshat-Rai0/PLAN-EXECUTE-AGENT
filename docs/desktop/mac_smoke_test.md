# macOS smoke test

Run these on a real Mac after the safety/parity fixes. Use a throwaway TextEdit document and do not save it. Start with the safest checks and stop if anything targets the terminal instead of TextEdit.

## 0. Prepare TextEdit

1. Open TextEdit.
2. Create a new untitled document.
3. Enable `View > Show Toolbar` so the Bold/Italic buttons are visible.
4. Click once inside the document so the text area has focus.
5. Leave the Terminal/iTerm window visible but do not interact with it during the tests.

## 1. Doctor

```bash
cd "/path/to/plan-execute-agent-scaffold"
.venv/bin/python -m src.desktop.main --doctor
```

Expected:

- API key checks pass if `.env` or the environment has `GEMINI_API_KEY` and `OPENROUTER_API_KEY`.
- Screen Recording, Accessibility, and input monitor checks pass.
- No agent commands run.

## 2. Dry run

```bash
.venv/bin/python -m src.desktop.main --dry-run "type C# Test"
```

Expected:

- The instant path prints the parsed command, or the planner path prints dry-run steps.
- Nothing is typed into TextEdit or the terminal.
- The displayed command preserves `C# Test` exactly, including case and `#`.

## 3. Type exact text

```bash
.venv/bin/python -m src.desktop.main --app TextEdit "type C# Test"
```

Expected:

- TextEdit contains exactly `C# Test`.
- The terminal does not receive the text.
- If AX verification is inconclusive, the result should not claim a false "typed N chars" success without noting verification status.

## 4. Scroll down

With enough text in the document that scrolling is visible:

```bash
.venv/bin/python -m src.desktop.main --app TextEdit "scroll down"
```

Expected:

- The document scrolls down.
- It does not scroll up.

## 5. `click_xy` hits a known button

1. Run a dry-run planner task such as:

   ```bash
   .venv/bin/python -m src.desktop.main --dry-run "click the Italic button in the TextEdit toolbar"
   ```

2. Note the `click_xy` coordinates the planner emits. These are screenshot pixels, not macOS points.
3. Put those coordinates into a fake planner file:

   ```bash
   cat > /tmp/desktop-click-plan.txt <<'EOF'
   EXPECTED: toggle italic
   click_xy <X> <Y>
   done
   EOF
   ```

4. Execute it:

   ```bash
   .venv/bin/python -m src.desktop.main --app TextEdit \
     --fake-planner /tmp/desktop-click-plan.txt \
     --fake-decider '{"done":0.95,"anomaly":0.0,"needs_user":"none"}' \
     --max-steps 2 "toggle italic"
   ```

Expected:

- The Italic toolbar button is clicked.
- The click does not land in the terminal or outside TextEdit.
- If the hit-test target is ambiguous or risky, the command asks for approval instead of clicking blindly.

## 6. Approval returns input to TextEdit

First type a word into TextEdit:

```bash
.venv/bin/python -m src.desktop.main --app TextEdit "type hello"
```

Then trigger an approval-required key combo:

```bash
.venv/bin/python -m src.desktop.main --app TextEdit "press cmd+delete"
```

Expected:

- The agent asks `[agent] approval required`.
- Bring the terminal forward and answer `y`.
- Before the key is sent, the agent waits for idle, reactivates TextEdit, verifies TextEdit is frontmost, refreshes AX, and re-checks the precondition.
- `cmd+delete` deletes text in the TextEdit document, not in the terminal prompt.
- If refocus or verification fails, the command is refused and nothing is typed.
- The same ordering applies to instant commands: `--app TextEdit "press cmd+delete"` must show the approval prompt BEFORE TextEdit is activated, then refocus TextEdit after `y`. While the prompt waits, the frontmost app must not be TextEdit.

## 7. Deny stops the action

Repeat the approval command and answer `n`:

```bash
.venv/bin/python -m src.desktop.main --app TextEdit "press cmd+delete"
```

Expected:

- No deletion occurs in TextEdit or the terminal.
- The command is denied/skipped and the CLI exits nonzero for the instant path, or returns `needs_user`/`stuck` for a planner-decider path as appropriate.

## 8. Emergency stop

Create a fake planner that keeps the agent busy:

```bash
cat > /tmp/desktop-wait-plan.txt <<'EOF'
EXPECTED: wait safely
wait 1
wait 1
wait 1
wait 1
EOF
```

Start:

```bash
.venv/bin/python -m src.desktop.main --app TextEdit \
  --fake-planner /tmp/desktop-wait-plan.txt --max-steps 10 "wait safely"
```

Press `F13`.

Expected:

- The run prints an emergency-stop message.
- Final status is `stopped`.
- Any held mouse button is released during cleanup.

## 9. Background mode

With the cursor already inside the TextEdit document:

```bash
.venv/bin/python -m src.desktop.main --background TextEdit "type background test"
```

Expected:

- `background test` appears in the TextEdit document.
- The terminal remains usable/frontmost as appropriate for background mode.
- `cmd+space`, `cmd+tab`, and `open` for another app are refused.
- Mouse input is limited to visible TextEdit windows.

## 10. Multi-Space and Chromium notes

Observed live on a multi-display, multi-Space Mac:

- Activating an app that lives on another Space switches desktops asynchronously. The agent now polls the AX hit test after refocus until it reflects the approved app, so a `click_xy` approved while a Space transition is still animating no longer fails with "target unknown after refocus" in a loop.
- If the hit test keeps landing on another app's window, the command is refused rather than executed — the click would have hit the wrong app.
- Chromium apps (Brave, Chrome) expose browser chrome to AX but not web page content. A `click_xy` over page content can therefore produce an empty hit chain; after approval it is allowed only when the point is inside the target app's window and the app is verified frontmost. Element verbs (`click_el`) still cannot address web content — prefer `click_xy` or the address bar for browser tasks.
- Answering an approval prompt requires the terminal to be frontmost, which means leaving the target app's Space. Expect one Space switch per approval; that is the designed trade-off, not a bug.

## 11. Regression checks

```bash
.venv/bin/python -m pytest tests/test_desktop.py -q
.venv/bin/python -m pytest -m "not live" -q
```

Expected: both commands pass locally (Python 3.11–3.13 compatible; the suite is fully stubbed and needs no macOS permissions).
