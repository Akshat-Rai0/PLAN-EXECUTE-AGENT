# Desktop command functionalities

This documents the planner/instant command language. “Current” describes the code at the Phase 0 baseline; “target” is the safety contract to implement.

Common rules:

- One command per line; blank lines and full-line `#` comments are ignored.
- `EXPECTED:` must be the first meaningful planner line.
- At most five action commands execute per batch.
- Layout-changing commands end the batch after execution.
- `BLOCKED` never executes. `NEEDS_APPROVAL` executes only after an explicit `y`/`yes`.
- Keyboard/pointer input must never target the terminal/app that launched the agent.

| Command | Arguments | Current risk rule | Current precondition | Current failure mode | Target rule |
|---|---|---|---|---|---|
| `EXPECTED:` | free text outcome | LOW/control | none | Malformed planner batches are rejected before execution | LOW/control; `#` preserved in text |
| `click_el` | element index or title ref | LOW unless resolved/raw title has risky keyword | Ref resolves and has nonzero size | Wrong element can be clicked because safety and executor resolve differently; roles can match | Resolved target's role/title/bounds checked; risky target names need approval; ambiguous ref fails |
| `click_xy` | `x y` | LOW after numeric parse | Numeric/sane bounds only | Screenshot pixels are treated as screen points; blind click is unscreened | Coordinates are screenshot pixels converted to main-display points; AX hit-test target is screened; off-display fails |
| `double_el` | element index or title ref | LOW always | Ref resolves/nonzero size at execution | Never keyword/floor screened | Same as `click_el`, plus double-click target screening |
| `double_xy` | `x y` | LOW after numeric parse | Numeric/sane bounds only | Wrong coordinate space; unscreened | Same as `click_xy` |
| `right_el` | element index or title ref | LOW always | Ref resolves/nonzero size at execution | Context menu/action can hit risky controls unscreened | Same as `click_el`, plus right-click target screening |
| `right_xy` | `x y` | LOW after numeric parse | Numeric/sane bounds only | Wrong coordinate space; unscreened | Same as `click_xy` |
| `drag` | `x1 y1 x2 y2` | LOW after numeric parse | Numeric/sane endpoints only | Source and destination are unscreened; wrong coordinate space | Screen both endpoints/destination hit tests; convert coordinates before execution |
| `hold` | `mouse` only | LOW | none | Held click can later release over a risky element unscreened | Needs approval or target screening because release location determines the action |
| `release` | `mouse` only | LOW | none | Same as `hold` | Same as `hold`; cleanup release remains best-effort |
| `type` | free text, may contain spaces | LOW unless focused element is secure | Secure-field check via `focused_element_info` | `#` stripped by parser; post-type check searches `title`, not `AXValue`; instant path lowercases text | Preserve text/case; verify against `AXValue`; secure fields remain BLOCKED; terminal host input refused |
| `key` | combo such as `cmd+s`, `return`, `cmd+-` | LOW unless canonical exact match is risky; delete-only is BLOCKED | none beyond arg presence | Aliases and multi-key combos bypass risk checks; executor accepts multiple non-modifier keys | One parser normalizes aliases; zero/multiple non-modifier keys BLOCKED; risky/send/global/quit-close combos screened |
| `scroll` | `dx dy` | LOW after numeric parse | Numeric args only | Positive dy currently posts positive wheel value, which scrolls up | Positive dy means scroll down in command language; negate when posting; document in prompt |
| `wait` | seconds, 0–300 by classifier; executor caps at 30 | LOW | Numeric, nonnegative, ≤300 | Long waits possible up to classifier cap but executor sleeps max 30s | Keep bounded wait; document effective cap |
| `open` | app name, may be quoted | LOW if nonempty | none | `open -a` failure falls back to bare `open NAME`; name is interpolated into AppleScript | Apps only; reject `/`, `\`, quotes, `://`, leading `-`; no bare fallback; no script-source injection |
| `done` | none | LOW/control | none | Planner claim is verified by decider; unreachable-verdict bug remains | `done` only after usable decider verdict; no verdict → `unverified` |
| `done_batch` | none | LOW/control | none | Ends batch only | Same |
| `ask_user` | question text | LOW/control | none | Answer is logged but not enforced as approval semantics | Ask with flushed stdin; record answer; non-approval answers end `needs_user` where required |

## Key-combo target rules

The shared parser should normalize:

- `cmd` / `command`
- `ctrl` / `control`
- `opt` / `option` / `alt`
- `return` / `enter`
- `esc` / `escape`
- `delete` / `backspace` / `del` according to the intended macOS key semantics

Rules:

- Zero non-modifier keys: `BLOCKED`.
- More than one non-modifier key: `BLOCKED`.
- `cmd+-` remains valid.
- Quit/close combos (`cmd+q`, `cmd+w`, chords containing them) need approval.
- Delete-file combos (`cmd+delete`, `cmd+shift+delete`, `cmd+option+delete`) need approval.
- Send combos (`cmd+return`, `cmd+shift+d`) need approval.
- Return/Enter/Space are screened against focused element and window default button.
- Global shortcuts remain refused in background mode.

## Instant command additions needed

Foreground instant commands that produce keyboard/pointer input require either:

- `--app NAME` to focus/name the target first, or
- `--background APP` already active.

Without one of those, refuse with a clear message rather than typing into whatever app is frontmost.
