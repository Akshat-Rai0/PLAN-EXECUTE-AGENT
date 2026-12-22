# Desktop command functionalities

This documents the implemented planner/instant command language in `src/desktop/`. All rules below describe current behavior after the P1–P4 safety/parity fixes and the hit-test ownership work.

Common rules:

- One command per line; blank lines and full-line `#` comments are ignored. `#` inside arguments is preserved (`type C# is great` types literally).
- `EXPECTED:` must be the first meaningful planner line.
- At most five action commands execute per batch.
- Layout-changing commands end the batch after execution.
- `BLOCKED` never executes. `NEEDS_APPROVAL` executes only after an explicit `y`/`yes`.
- Keyboard/pointer input must never target the terminal/app that launched the agent; the host app is detected at launch and refused.
- Coordinate arguments are screenshot pixels; conversion to display points happens once, before hit-testing and execution. Points outside the main display are refused.

| Command | Arguments | Risk rule | Precondition | Failure mode |
|---|---|---|---|---|
| `EXPECTED:` | free text outcome | LOW/control | none | Malformed planner batches are rejected before execution |
| `click_el` | element index, exact title, or unique whole-word title | `NEEDS_APPROVAL` if resolved element title/role matches risky keywords; ambiguous ref fails | Planning-time element identity (role/title/bounds) re-verified against fresh AX state | Wrong/ambiguous element → batch aborts; never falls back to role matching |
| `click_xy` | `x y` | Hit-test chain screened for risky targets; foreign-owned or unknown target after approval → refused | Coordinates convert inside the main display | Off-display refused; post-approval hit test polls up to 1.5s for the approved app (Space transitions); empty hit allowed only inside the target's AX window frames with verified frontmost (Chromium web content) |
| `double_el` | element index or title ref | Same as `click_el` | Same element-identity check | Same as `click_el` |
| `double_xy` | `x y` | Same as `click_xy` | Same | Same as `click_xy` |
| `right_el` | element index or title ref | Same as `click_el` | Same | Same as `click_el` |
| `right_xy` | `x y` | Same as `click_xy` | Same | Same as `click_xy` |
| `drag` | `x1 y1 x2 y2` | Destination hit-test screened like `click_xy` | Numeric endpoints inside display | Same coordinate rules as `click_xy` |
| `hold` | `mouse` only | Hit-test at hold position screened | Position inside display | Same as `click_xy` |
| `release` | `mouse` only | Hit-test at release position screened | Position inside display | Same as `click_xy`; cleanup release remains best-effort |
| `type` | free text, may contain spaces | `BLOCKED` into a focused secure field; `NEEDS_APPROVAL` when the target is the host terminal | Secure-field check via `focused_element_info`; typed text verified against `AXValue` | Secure field never typed; host-terminal input refused; case and `#` preserved |
| `key` | combo such as `cmd+s`, `return`, `cmd+-` | Risky families (`cmd+q`, `cmd+w`, `cmd+delete`, `cmd+option+esc`, `ctrl+option+delete`, `cmd+return`, `cmd+shift+d`) → `NEEDS_APPROVAL`; bare `delete` → `BLOCKED`; malformed combos → `BLOCKED`; `return`/`space` screened against focused element and default button; `return` into terminal → `NEEDS_APPROVAL` | Combo parses to zero/one non-modifier key | Global shortcuts (`cmd+space`, `cmd+tab`, `cmd+shift+tab`) refused in background mode |
| `scroll` | `dx dy` | LOW after numeric parse | Numeric args only | Positive `dy` scrolls down, positive `dx` scrolls right (negated when posting CGEvent wheel values) |
| `wait` | seconds, 0–300 | LOW | Numeric, nonnegative, ≤300 | Executor caps the sleep at 30s |
| `open` | app name, may be quoted | LOW if valid app name | `valid_app_name` rejects paths, URLs, quotes, leading `-` | No bare `open NAME` fallback; background mode refuses non-target apps; activation does not interpolate the name into script source |
| `done` | none | LOW/control | none | Requires a usable decider verdict; planner-claimed done with no verdict → `unverified` |
| `done_batch` | none | LOW/control | none | Ends batch only |
| `ask_user` | question text | LOW/control | none | Answer recorded; non-approval semantics end `needs_user` where required |

## Key-combo rules (`keymap.py`)

One parser normalizes:

- `cmd` / `command`
- `ctrl` / `control`
- `opt` / `option` / `alt`
- `return` / `enter`
- `esc` / `escape`
- `delete` / `backspace` / `del` per macOS key semantics

Rules:

- Zero non-modifier keys: `BLOCKED`.
- More than one non-modifier key: `BLOCKED`.
- `cmd+-` remains valid.
- Quit/close combos need approval (subset match, so `cmd+shift+q`, `ctrl+cmd+q` stay risky).
- Delete-file combos need approval.
- Send combos need approval.
- Return/Enter/Space are screened against the focused element and window default button.
- Global shortcuts are refused in background mode.

## Instant command rules

Foreground instant commands that produce keyboard/pointer input require either `--app NAME` (activates and verifies the target) or `--background APP`. Without one, the command is refused rather than typing into whatever app is frontmost. Instant text preserves case and `#` exactly.
