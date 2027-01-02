# On macOS: grants, symptoms, and the traps that look like bugs

Everything macOS-specific in one place, symptom first. The install steps and
the authoritative grant table live in
[install.md](install.md#on-macos); this page is for the day something
*behaves* strangely — because on a Mac nearly every strange behavior is one
of three privacy grants, the identity a grant was recorded against, or a
machine that is locked.

Every claim here was measured on a real Mac and is recorded in
[validation.md](validation.md); nothing is transcribed from documentation.

## Symptom to cause

| Symptom | Cause, and what to do |
|---|---|
| Element queries come back empty, and nothing raises | The **Accessibility** grant is missing. AX answers an untrusted process with empty results rather than an error, so pyguitest withdraws the element capabilities and `supports()` is the honest check. `pyguitest doctor` names the missing grant |
| Windows are listed, measured and activated fine, but `move_window`, `resize_window`, `minimize_window` or `close_window` refuse | Those four are the AX-backed window *writes*, and they are exactly what **Accessibility** gates — the reads come from the Window Server and need no grant at all |
| `move_mouse()`, `click()` or `type_text()` raise `CapabilityUnsupported` | The **PostEvent** grant is missing (it lives in the Accessibility pane, as its own row), so `macquartz` withdraws every input capability rather than posting events the OS would silently drop |
| `screenshot()` raises `PermissionRequired` naming `screencapture` | The **Screen Recording** grant is missing. Without the refusal, `screencapture` would exit 0 and write a black image — pyguitest checks first so you get a name instead of a black file |
| Everything works from Terminal and nothing works from an IDE | A grant is recorded against the application that launched Python, not against you. Grant the IDE (or its launcher) too, and look for **both** rows in the pane — see [the lifecycle below](#how-a-grant-behaves) |
| `windows()` lists real windows with pids, while every element lookup fails and a run finds zero controls | **The machine is locked or asleep**, which looks exactly like a broken driver: Quartz keeps answering while the AX tree returns nothing, and the Accessibility grant still reads as trusted throughout, so nothing names the real cause. Check `pmset -g powerstate IODisplayWrangler` (state 0 of 4 is a sleeping display), wake it, and a lone `Login` window in `gui.elements(role="window")` means someone has to unlock it |
| Window titles are empty while the windows themselves list fine | Titles reach pyguitest through Accessibility — on a Mac with only that grant, AX is the *only* source of another application's title. **Screen Recording** adds the Window Server's own copy, nothing more |

## How a grant behaves

- **It is recorded against a binary identity**, usually the app that
  launched Python (Terminal, iTerm, an IDE), sometimes the signed
  interpreter itself. If a grant seems to have no effect, look for a second
  row naming the other identity.
- **It does not travel** — not in a repository, not in a container, and not
  reliably across a recreated virtualenv, because the identity changed.
- **Nothing supported can grant one from code.** Each is switched on by
  hand under **System Settings › Privacy & Security**; `tccutil reset
  <service>` is the one scriptable direction, and it only *withdraws* an
  earlier answer.
- **Over SSH, grants attach to `sshd-keygen-wrapper`** — so switching them
  on for an SSH session means *anything* reaching that machine over SSH
  inherits Accessibility, event posting and input monitoring until the row
  is turned off again. Measured, with the session details, in
  [validation.md](validation.md); treat it as the security decision it is.

## Input, and how it differs

A plain `connect()` composes `macquartz` alongside `macos`: it *preflights*
the PostEvent grant rather than asking for it, so an ungranted Mac is
refused clearly and no dialog ever appears by surprise. Grant it by hand in
System Settings > Privacy & Security > Accessibility. Connecting with
`connect(backend="macquartz", backend_options={"request": True})` makes the
request explicitly, but macOS showed no dialog for it when measured (26.7),
so do not wait for one. The split is
[install.md's Connecting with input](install.md#connecting-with-input), and
the design behind it is
[ADR 004](developers/adr-004-macos.md).

Typing goes through `CGEventKeyboardSetUnicodeString`, so it is keymap-safe
by construction — no daemon, no group membership, no layout trap. What does
differ is the key vocabulary: a Mac names keys by the legend printed on
them, and one name collides with X11's
(`Delete`/`delete`) — the table is in
[input.md](input.md#on-macos-key-legends-and-one-collision).

## Launching and capturing

`start_app()` launches a `.app` bundle *as* that application — real pid,
working lifecycle, `wait_for_window(pid=...)` — rather than through
`open -a`, which hands back its launcher's pid and reactivates an already
running copy instead of starting one. The measurements are validation.md's
2026-11-05 TextEdit entry; the call is
[api.md's `start_app`](api.md#start_app).

Window capture is `screencapture -l`: the window's *own* pixels, so an
occluded window comes back whole and the drop shadow is excluded — and it
needs the Screen Recording grant, which pyguitest checks before spawning
the tool. Whole-screen capture and `locate_image` ride the same grant.

## Where the rest lives

- [install.md › On macOS](install.md#on-macos) — the install line, the
  grant table, and `pyguitest doctor`, which names whichever grants are
  missing
- [input.md › On macOS](input.md#on-macos-key-legends-and-one-collision) —
  the key legends and the one collision
- [troubleshooting.md](troubleshooting.md) — the same symptoms among every
  other platform's
- [ADR 004](developers/adr-004-macos.md) — why the backends are shaped this
  way, and what TCC makes impossible
- [validation.md](validation.md) — the live runs behind every claim above
