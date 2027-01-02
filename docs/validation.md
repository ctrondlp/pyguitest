# What has actually been run

Most of this package has been exercised against real desktops rather than
only against its own tests. This file records which parts, on what, and —
more usefully — which parts have not, so nothing in the README has to be
read as a claim you cannot check.

## The states a claim can be in

"Tested" is not one thing, and this file is careful about which it means.
The ladder, weakest to strongest:

- **Implemented** — the code exists and type-checks. Says nothing about
  whether it runs.
- **Unit-tested** — covered by the suite, which uses fakes for every
  desktop. Proves the logic, not the platform: a wrong native constant or
  an OS quirk sails through, because the fake was written to the same
  understanding as the code.
- **Live-session tested** — run against a real desktop of that kind and
  observed to do the thing. The first state that can catch a wrong constant.
- **Non-vacuously proven** — run live *and* shown to fail when the fix is
  removed or the fault injected, so the pass is known to be load-bearing
  rather than incidental. Where an entry below arranges a control condition
  (neutralize the fix, kill the window out from under the handle, inject the
  no-reply), this is why.
- **Known limitation** / **Not yet verified** — stated as such, named, and
  not dressed as anything stronger. The honest end of the ladder, and a
  large part of what this file is for.

Entries below use these words deliberately. A green checkmark would collapse
all five into one, which is exactly the confusion this file exists to avoid.

## At a glance

What follows is in the order it happened, which is the right order for
reading how something was found and the wrong one for asking "has my desktop
been tried at all". The same record sorted that way instead:

- **Input and window state the desktop changes underneath a session** —
  [before and after](#input-and-window-state-the-desktop-changes-underneath-a-session-2027-01-01)
  on KWin, three X11 window managers, Windows 10, macOS, COSMIC and GNOME.
- **A fix is where the next defect lives** — [the second round on one pull
  request](#a-review-round-whose-own-subject-was-the-round-before-it-2026-12-09):
  three `wait_for_window` rechecks added to make a wait honest could each
  overrun the timeout they document, because skipping the check on a
  *spent* budget leaves the case where a little is left and the backend's
  full five- or ten-second ceiling still applies; a niri deadline was
  recomputed per line where one line costs several reads; and a scale
  solved from two rounded sizes lost the image's last column. Live on a
  two-screen `Xvfb` for the one finding that needed a real server —
  `WM_S0` was being asked about windows on other screens — and A/B'd
  there against the pre-fix build. The round also found nine test files
  running a fraction of their tests when executed directly, and several
  tests passing for reasons unrelated to their subject.
- **The unit two coordinate spaces share only at scale 1** — [the
  2026-12-07 review](#a-full-cross-platform-review-and-the-class-scale-1-had-been-hiding-2026-12-07):
  three capture paths mixed a compositor's logical units with its hardware
  pixels, which was invisible on every box in this file because all of them
  ran unscaled — until two were rescaled for that round and it was driven
  live, KWin at 150% and COSMIC at 200%. The X11 slice of the same round was
  live and non-vacuously proven too, nine findings deep, and Hyprland's
  rotated `screens()` was settled on Omarchy — the opposite answer to
  KScreen's, which is why both now rest on a reading. The one fix that round left
  **not yet verified** — COSMIC at a *fractional* scale — was closed by the
  third pass, which bound `zxdg_output_manager_v1` and measured it at an
  actual 150%.
- **A capability claimed with nothing to carry it out** — [the truthfulness
  pass](#a-capability-claimed-with-nothing-to-carry-it-out-on-six-desktops-2026-11-28):
  X11 declared four window operations that a *window manager* performs and
  that silently did nothing without one, and `uinput` declared `TEXT_ENTRY`
  while able to type only ASCII. Measured both ways — withheld on a bare X
  server, kept against four different window managers on six sessions — and
  it cleared two suspicions as well, since `macquartz` and `x11` both prove
  their claims at construction.
- **The errno a closed pipe reports is not the same on both platforms** --
  [a dead process's pipe](#a-dead-processs-pipe-does-not-report-the-same-errno-on-windows-as-on-posix-2026-11-07):
  Windows raises a bare `OSError`/`EINVAL` where POSIX raises
  `BrokenPipeError`/`EPIPE`, so the obvious guard cannot catch it there.
- **COSMIC and niri as a user actually has them** — [the window family picks
  the blind member](#cosmic-with-an-x-server-present-the-window-family-picks-the-blind-member-2026-11-07):
  a real session on either sets `DISPLAY`, which composes `x11` and changes
  which member lists windows. One fault fixed on the day, the other left for
  validation the Xfce box was down for — and closed below on 2026-11-29 —
  and the configuration every earlier COSMIC round here was driven in is not
  the one a person at the desktop gets.
- **The window family, asked whose answer to trust** — [the 2026-11-29
  round](#the-window-family-asked-whose-answer-to-trust-2026-11-29) that
  closed the half above: `_WINDOW_AUTHORITY` hands the window family to the
  member that knows the session's stacking order, measured on six boxes —
  `windows()` on COSMIC and niri went from empty to naming what is open.
  Validating it is also what caught [a window manager that had not agreed to
  the work](#a-running-window-manager-that-had-not-agreed-to-the-work-2026-11-29):
  X11 claimed placement a Wayland shim never honors, a move returned success
  and moved nothing, and the four EWMH operations are now withheld unless
  `_NET_SUPPORTED` advertises each one.
- **Seven desktops at once, recorded on two of them** — [the
  cross-platform replay matrix](#macos-input-in-automatic-composition-and-a-cross-platform-replay-matrix-2026-11-06):
  whether a script recorded on one desktop drives the same controls on
  another, judged by the application's own journal rather than by exit
  status. It is also what found macOS reporting no input capabilities at all
  from a plain `connect()`.
- **GNOME Shell 50.4, Wayland** — [the first full
  pass](#run-live-on-gnome-shell-504-wayland): the composite assembled live,
  AT-SPI elements, window control through the Shell extension, `eiinput` over
  libei, portal capture, and the XWayland side of all of it.
- **GNOME Shell 51.beta and 51.rc, Wayland** — [the Mutter 51
  round](#run-live-on-gnome-shell-51beta-wayland): a `WINDOW_CAPTURE`
  regression, the last failing tier-2 capability, `INPUT_SYNC`, the clipboard
  portal, and the same desktop [run unattended, headless, the way CI runs
  it](#run-unattended-in-a-headless-gnome-session).
- **KDE Plasma 6 / KWin, XWayland and genuinely native Wayland** —
  [both](#run-live-on-kde-plasma-6--kwin-xwayland): `kdotool` windows,
  `kwinevents`, uinput and libei input, spectacle capture, and the
  `toolkit-accessibility` step KDE needs that no package provides.
- **Ubuntu 24.04 LTS, GNOME Shell 46** — [the older-shell
  pass](#run-live-on-ubuntu-2404-lts-gnome-shell-46-wayland), which is where
  several "newer Mutter does this, older does not" answers come from.
- **Debian 13 and Pop!_OS/COSMIC, Wayland, with dogtail 2.1.0** — [three
  faults in one call path](#dogtail-210-and-a-broken-pyatspi-debian-13-and-cosmic-2026-10-13):
  a camelCase alias modern dogtail no longer has, a pyatspi whose own import
  fails, and an unversioned GI import that broke an unrelated backend.
- **Omarchy / Hyprland, Wayland** — [the first wlroots compositor run
  against](#omarchy--hyprland-the-first-wlroots-compositor-run-against-2026-10-13):
  every window capability served by `hyprland` against a real compositor, a
  full torture-test pass, and no library change needed. niri was the last
  supported desktop with no live run behind it, and the entry below closed it
  the next day.
- **niri on KaOS, Wayland** — [the last compositor, met at
  last](#niri-on-kaos-the-last-compositor-met-at-last-2026-10-14): the window
  backend exercised live and one wrong answer fixed, with widgets still out of
  reach on a distribution that packages no accessibility stack.
- **Replaying what the recorder writes** — [three bugs in one
  sitting](#replaying-a-recording-for-the-first-time-and-the-three-bugs-it-found-2026-10-14),
  none of which recording or regeneration could have found.
- **X11, properly** — [a real X11 session, Xfce under
  xfwm4, and Xvfb against GTK3 and GTK4](#run-live-on-a-real-x11-session):
  the whole API including tier 6, and the two caveats XWayland has that a
  real X11 session does not.
- **Windows 11, build 26200** — [the interactive-desktop
  pass](#run-live-on-windows-11-build-26200): the control set, capture
  through `PrintWindow`, `activate_window` against the real foreground lock,
  and five further Windows sections below it.
- **macOS 26 (Tahoe)** — [every grant denied, and then three of
  four](#macos-run-live-on-one-mac-every-grant-denied-and-then-three-of-four-2026-09-26):
  the AX read path, `macquartz` through a live event tap, the clipboard,
  `screencapture -l`, and `locate_image` against a real desktop.
- **Windows 11, macOS 26 and GNOME Shell 51, a bug review's findings** —
  [confirmed live and re-run
  fixed](#windows-11-and-macos-26-a-bug-reviews-findings-confirmed-live-and-re-run-fixed-2026-09-30):
  capture speed, regex flags, key scan codes, the clipboard terminator,
  `locate_image` coordinates and overhanging matches, and macOS window order,
  double-click, drag and tooltips.
- **macOS 26 (Tahoe)** — [`Element.text` and `value` read fresh after a
  write](#macos-elementtext-and-value-read-fresh-after-a-write-2026-10-02):
  `set_text` on a field answered `''` on read-back until the memoized read was
  swapped for a fresh one.
- **sway (wlroots), headless and genuinely pure Wayland** — window control
  and the IPC sockets, run with no display server to fall back on.
- **GhostBSD (X11), a genuinely hung AT-SPI call** — [`find_elements`
  against a `QTreeView` locked up completely, and `signal.alarm` could not
  rescue it](#ghostbsd-x11-a-genuinely-hung-at-spi-call-2026-10-11): why
  `BackendCallTimeout` exists and why it is a worker-thread join, not a
  signal handler.
- **macOS 26.7, two window bugs found by driving a Qt fixture** — [a modal
  dialog `windows()` could not see, and a window raised without its
  application being
  activated](#macos-267-two-window-bugs-found-by-driving-a-qt-fixture-2026-10-13):
  why "is my window focused" and "where will my keystrokes land" are
  different questions on a Mac.
- **The drag-release and region-rounding fixes, across ten real
  environments** — [one day's sweep](#the-drag-release-and-region-rounding-fixes-run-everywhere-2026-10-19):
  the covered-region policy through seven real capture pipelines, and the
  mid-drag release verified by the OS's own button state on X11 (three
  servers), Windows (two) and macOS — including the first runs ever on
  Windows 10 and on a Fedora 19 museum piece.
- **macOS 26.7 (Tahoe)** — [launching a native application as
  one](#launching-a-native-macos-application-as-one-textedit-end-to-end-2026-11-05):
  the two measured ways `start_app` failed on a `.app` bundle (the binary
  SIGKILLed at launch; `open -a` tracked by its launcher), and the bundle
  launch that replaces them verified end to end on real TextEdit — real
  pid, working lifecycle, `wait_for_window(pid=...)`, a typed round trip.
- **Windows 10 22H2** — [launching a packaged application as
  one](#launching-a-windows-packaged-application-as-one-calculator-end-to-end-2026-11-05):
  the measured `calc.exe` stub trap (the Windows twin of `open -a`), and
  the AUMID launch that replaces it verified end to end on the real
  Calculator — real pid, real exit codes off the process handle, both
  spellings, and the ApplicationFrameHost window-pid fact measured.
- **GNOME Shell / Mutter 48, Qt 6.12** — [what an accessible action opens
  arrives without an input
  serial](#gnomemutter-what-an-accessible-action-opens-arrives-without-an-input-serial-2026-11-18):
  a menu opened through `Show Menu` right after a chord is dismissed by the
  compositor, and a dialog opened through an action is left without
  keyboard focus while the same dialog opened by a key takes it four of four
  — compositor policy, measured, and what to do about it from a script.
- **Every desktop at once, role by role** — [cross-platform role coverage,
  driven on the
  fleet](#cross-platform-role-coverage-driven-on-the-fleet-2026-11-25):
  dialogs, password fields and toggle buttons found on Windows, outline rows
  and cells on a Mac, three at-spi2 versions agreeing on the one renamed
  role — and the managed-dialog read that had to come from below UIA, with
  the one case no API can answer named as such.
- **[Not run live](#not-run-live)** is the half worth reading first: it is
  what stops anything above being a promise about your desktop.

## Run live on GNOME Shell 50.4 (Wayland)

- **`eiinput` after its negotiation moved into python-libei** (2026-09-01,
  python-libei 0.3.0, driven by `examples/_eiinput_portal_validate.py`,
  18/18). The whole reason for the run: `LibeiBackend` no longer speaks
  D-Bus itself, it calls `libei.portal.RemoteDesktopSession.negotiate()`,
  and the GNOME and KDE results below exercised the old in-tree copy. End
  to end on this host, with nothing stubbed:
  - **Fresh negotiation** raised a real consent dialog and completed in
    5.76s once answered (4.73s on a second run), offering all five input
    capabilities the backend can serve -- `KEY_EVENT`, `TEXT_ENTRY`,
    `POINTER_MOVE`, `POINTER_BUTTON`, `POINTER_SCROLL` -- and issuing a
    22-character `restore_token`.
  - **Typed text reached a native Wayland client and was read back**
    through AT-SPI from a GTK4 `gnome-text-editor`: not "nothing raised",
    the characters were found in the document. The marker is unique per
    run and the editor's text is read *before* typing too, because
    GNOME Text Editor restores unsaved drafts and an earlier version of
    the script would have passed on the previous run's text without
    injecting anything.
  - **`close()` released the portal session** -- the `Session.Close()`
    that nothing sent before this change.
  - **Restore presenting the token took 0.37s with no dialog** (0.45s on
    the second run), and answered with the *same* token both times, which
    matches what `eiinput.py`'s own docstring records for this portal and
    is still that portal's behaviour rather than a guarantee.
  - **Cross-process restore** (2026-09-02, `--token` in a second terminal)
    closed the one gap the runs above left open: every restore before this
    was still same-process -- negotiate, then restore, in the one
    interpreter -- where the actual use case for `persist_mode`/
    `restore_token` is a token saved today and presented from a cold
    process tomorrow. A second, independent process that never negotiated
    anything itself presented the token and restored in 0.25s with no
    dialog, 9/9 checks. The token is not tied to the negotiating process
    or D-Bus connection in any way that would have broken this.

  `move_mouse`/`click`/`scroll` were commanded successfully but are not
  verified: this session has no `POINTER_QUERY` to read the pointer back
  with. Everything above went through the composed `gnomeshell+atspi+
  uinput+imagesearch` session for windows and elements, and the forced
  `eiinput` session for every injected event.

  **A bug the same 2026-09-02 run found, in the script, not the library:**
  `wait_for_new_window`/`new_frame` tracked "is this a new window/frame" by
  *title*/*name*, and this desktop's own terminal rewrites its window title
  live to the foreground process or cwd -- so between the `before` snapshot
  and the poll, the terminal's title changed, satisfied "wasn't there a
  moment ago", and got mistaken for the just-launched editor: activated
  (trivially "successful", since it already had focus) and typed into
  instead. The portal half of that same run was unaffected and clean --
  6.73s fresh negotiation, 0.38s same-process restore, no second dialog --
  this was purely a detection bug in the validation script. Fixed by
  tracking real identity instead of a label: `Window.__eq__` (by handle and
  backend, added this same week for exactly this reason) for the window
  path, and the underlying dogtail node for the AT-SPI frame path, since
  pyguitest's own `Element` wrapper has no equality of its own but the node
  it wraps does.
- **Input injection through XTest** (`X11Backend`'s input half, forced
  rather than composited), with a caveat worth reading before trusting the
  headline. A purpose-built probe -- an X11 window created with
  python-xlib, given X-level input focus via `XSetInputFocus`, with
  `press_key`/`type_text`/`send_keys` driven against it and its event
  queue read back to check exactly what arrived -- scored 2 of 21 checks.
  That was the probe's own design being wrong, not XTest: Mutter tracks
  compositor-level focus independently of the X server's, and delivers
  injected XTest events by *that*, the same as it would a real keyboard --
  so events aimed at a window holding only X focus, never compositor
  focus, went to whatever the compositor actually considered focused
  instead (the terminal running the script), silently, with neither side
  raising an error. `XSetInputFocus`/`wmctrl`/`xdotool windowactivate`
  all have the identical gap: none of them move Mutter's own idea of
  focus.
  That accident still produced a real, live result: every event landed in
  the terminal (Ptyxis, a native Wayland client, not an X11 one) verbatim
  in its scrollback as `apyguitestX`, in the exact order sent --
  `press_key`/`release_key("a")`, `type_text("pyguitest")`,
  `type_text("X")` (the upper-case, shift-holding path), then
  `send_keys("^(a)")`, whose Ctrl-A landed as the modifier combo readline
  reads it as -- jump to line start -- rather than a literal `a`, itself
  confirmation Control was delivered correctly and not just the keysym.
  So on Mutter, a raw XTest event is not filtered by client type at
  delivery: it reaches whatever currently holds compositor focus, native
  Wayland windows included. What this does *not* show, and what the
  probe's own failure demonstrates directly, is that `X11Backend` can
  *aim* such an event at a chosen Wayland window: its `windows()`/
  `activate_window()` only see and manipulate X11 clients ([x11.py:424,
  552](../src/pyguitest/backends/x11.py#L424)), so there is no path from
  "type into this specific Wayland app" to a result -- the terminal
  received the keystrokes only because it already held focus when the
  script ran, not because anything here put it there. The "XWayland:
  reaches X11 clients only" note this project states in several places
  (`session.py`, `tools.py`, `docs/input.md`, `docs/install.md`, the
  `09_gui_spy.py` docstring) is still the accurate practical claim for
  that reason -- `X11Backend` cannot select a Wayland target regardless of
  what a stray event happens to reach -- and is left as-is. It remains
  exactly true of *reading* input state (`POINTER_QUERY`/
  `INPUT_STATE_QUERY`, both genuinely X-scoped, see the caveat below).
  KWin and the wlroots compositors are unmeasured and may route XTest
  differently; this result is Mutter-specific.

- **`eiinput`** (opt-in) — pointer and keyboard injection over libei.
  Pointing at GNOME's Activities button and clicking it opens the overview,
  reliably, and the cursor moves.
- **`gnomeshell`** — window control passed 8 of 8 checks, and per-window
  capture through the Shell extension produced a real PNG. That extension
  is the only prompt-free way to screenshot on this desktop.
- **`gnomeshell`'s `WINDOW_EVENTS`** (extension `0.3.0-events`) — all
  three event kinds (`new`, `title`, `close`) confirmed over the real
  D-Bus signal. `wait_for_window`/`window_events` were exercised through
  this, not just constructed. `new`/`close` came from
  `validate-gnome-extension.sh` deliberately spawning and killing a
  throwaway `gnome-text-editor` at step 6 rather than depending on a
  person's timing; `title` came along for free as GNOME sets the window's
  title after creation. Three real bugs surfaced getting a clean run, all
  in the *script*, not the extension or the backend: two stale-window
  crashes in the read-only checks after a window closed during a listen
  (`geometry()`/`is_window_viewable()` on a handle that no longer
  existed), and a race where the kill happened only after the first
  listen's D-Bus subscription had already been torn down, so a `close`
  firing in that gap was lost — fixed by using one continuous subscription
  across spawn, kill, and close instead of two separate ones. A
  subsequent run passed all 9 checks clean.
- **`portalcapture`** (opt-in) — captured the whole screen correctly.
- **`X11Backend` under XWayland** — per-window capture, which produced a
  correct image of a real window through this package's own PNG encoder.
- **AT-SPI, and the CLI-tool input and capture backends.**
- **Per-widget keyboard focus is not published at all**, which is a
  negative result worth as much as the positive ones. **Superseded
  2026-09-21 — this conclusion was our own bug, not GNOME's**; see "Run live
  on GNOME Shell 51.rc" below. Two elements carry `FOCUSED` on that desktop,
  the shell's toplevel *and* the focused widget, and `focused()` returned
  whichever a root-first tree walk reached first, which is always the
  shell's. The reading below is what that method answered, not what the
  desktop published; it is left in place because the run happened and
  because the same reading is what `focus_tracking_works()` was built
  around. Everything else in this section stands. AT-SPI's FOCUSED
  state is what `focused()`, `assert_focused()` and `assert_tab_order()`
  read. Asked across the whole desktop, the answer was always the same
  single element — GNOME Shell's own `Main stage` toplevel — and never a
  widget, across three separate toolkits (Ptyxis/VTE,
  gnome-text-editor/GTK4, zenity/GTK3), whichever window was active and
  whether or not it had been activated first. What was not noticed is that
  this is what a query returning the *first* match would say either way,
  which is why it took a second machine and an explicit count of everything
  carrying the state to tell "only the shell publishes focus" apart from
  "the shell is merely found first". `active_window()` was
  unaffected and stayed correct throughout: it reads STATE_ACTIVE on
  frames, a different mechanism, and it correctly named the real active
  window while the focus query went on answering with the shell. So the three focus
  methods are exercised only by their unit tests; on this desktop they
  cannot match a real widget however the application behaves, and
  `Session.focus_tracking_works()` exists to say so at runtime rather
  than leaving a caller to read it as a test failure. `pyguitest debug`
  reports the same probe's answer.
- **`window_element()` cannot see an Electron window** that `windows()`
  can. Found while investigating the above: `window_element("Visual Studio
  Code")` raised WindowNotFound for a window that was open, active, and
  listed by `windows()`.

  **Root-caused 2026-09-05, and the original diagnosis here was wrong.**
  This was recorded as "the two AT-SPI traversal paths disagree for
  Chromium/Electron clients". They do not. A read-only probe of a session
  with Google Chrome and VS Code both open found *neither application in
  the accessibility tree at all* — no application node, so no frames to
  disagree about. The tree held gnome-shell, ibus, two portal helpers and
  the terminal, and nothing else.

  The cause is `org.a11y.Status.IsEnabled`, which was `false`. Chromium
  builds no accessibility tree until something announces an assistive
  technology, and until then never registers with AT-SPI. `windows()` is
  unaffected because it comes from the compositor, which has no opinion
  about accessibility. Two ways round it: set that property true (every
  Chromium app then publishes, at a real performance cost to them), or
  launch the application with `--force-renderer-accessibility`, which is
  the better option for a test that starts the application itself.

  `pyguitest debug` reports the property now, on a `chromium a11y` line,
  because an empty element tree for an application that is plainly running
  is otherwise indistinguishable from a bug in this package.
- **`windows()` and the accessibility tree disagree about *titles* too**,
  not only about membership (2026-09-01, GNOME Shell, `gnomeshell+atspi+
  uinput` composed session). Writing the `eiinput` re-validation script
  turned this up twice in one run. `windows()` is served by `gnomeshell`
  (priority 93, above `atspi`), and after `gnome-text-editor` renamed its
  own window from "New Document (Draft) - Text Editor" to the first line of
  the text just typed into it, `windows()` still reported the *old* title
  while the AT-SPI frame carried the new one. A `window_element()` lookup
  keyed on a title from `windows()` therefore searched for a name that no
  longer existed — and the miss is expensive rather than quick, because the
  lookup walks every window role on the desktop before raising. The same
  run also had the `Window` handle itself go stale: `geometry(window)`
  raised "no window with id 106" for a window the list had just returned.
  The lesson for a caller is a general one, and worth stating plainly:
  **a title from `windows()` is not a key into the element tree**, and a
  `Window` is a snapshot rather than a live handle.
  `examples/_eiinput_portal_validate.py` was written against that the hard
  way, and the API has since grown the pieces it was missing:
  `Session.refresh_window(window)` exchanges a handle held across time for
  the current one — or `None` if it has closed — and `Session.
  is_window_open(window)` answers the same question directly. `Window`
  now compares by handle-and-backend rather than by identity, so
  `window in gui.windows()` means what it looks like.

  What none of that fixes is the *cross-source* half: `windows()` and the
  accessibility tree are still two different views, and no amount of window
  identity bridges them. Track a window within one source — re-scan
  `elements(role="frame")` for the frame that was not there before, which is
  what that script does — rather than looking a title from one up in the
  other.

## Run live on GNOME Shell 51.beta (Wayland)

- **`gnomeshell`'s `WINDOW_CAPTURE`, repaired for a Mutter 51 regression**
  (2026-09-02, `scripts/validate-gnome-extension.sh`'s capture check, added
  this session). `Meta.WindowActor.get_image` — the only capture API the
  extension had ever used, and the one the 50.4 section above validates —
  is gone as of Mutter 51 with no drop-in replacement; the id-0 capability
  probe correctly reported `WINDOW_CAPTURE` unsupported rather than failing
  silently, but that left no capture at all on Shell ≥51. The replacement,
  `paint_to_content()` + `Shell.Screenshot.composite_to_stream()`, mirrors
  the pattern gnome-shell's own screenshot service uses internally, and
  needed a version fork in the extension (`_captureLegacy` for Shell ≤50,
  `_captureModern` for ≥51) since both APIs coexist across the supported
  shell-version range.

  The first live run surfaced a real bug that writing the replacement from
  typelib introspection alone could not have caught: the composited image
  came back 989×587 against a 939×537 window — +50px on *both* axes, not a
  scale factor (989/939=1.053 vs 587/537=1.093, inconsistent ratios).
  `paint_to_content()` renders the actor's whole allocation, shadow margin
  included, not just the visible frame. Fixed by cropping with
  `Meta.Window.get_buffer_rect()` (full allocation) against
  `get_frame_rect()` (visible window), scaled by texture-pixels-per-
  buffer-pixel so it stays correct on a HiDPI/fractional-scale monitor
  too. A second live run after the fix landed produced a 921×1035 PNG
  against a 921×1035 window exactly — "captured size tracks frame
  geometry uniformly" — 9 of 9 checks clean.

  One wrinkle worth recording for its own sake: an intermediate run, made
  without re-running `--install` first, still showed the old uncropped
  result even though the crop code had already been written to disk —
  GNOME Shell does not re-read extension JS on the next D-Bus call. The
  fix only took effect once `--install` copied the file and a subsequent
  logout/login actually reloaded the module, reconfirming that there is
  no way to hot-reload an extension on Wayland.

- **`gnomeshell`'s `SCREEN_INFO`** (2026-09-03) — the last failing tier-2
  line, and the only one that was ever a matter of not asking. Mutter's
  own `org.gnome.Mutter.DisplayConfig.GetCurrentState` answers any
  session-bus client with the full monitor, mode and scale list,
  unprompted: confirmed here by `gdbus call` before a line was written,
  and again through `gui.screens()` afterwards. Nothing about it needs the
  Shell extension — only this backend's *construction* does, which is the
  one caveat below.

  `screens()` returns `Screen(0, 1920x1080 'Virtual-1')` on this session,
  matching the connector and the `is-current` mode from the raw D-Bus
  reply. The cross-check that matters more is the coordinate space: a
  maximized window's `geometry()` came back `(0, 32, 1920, 1048)` from the
  extension, and 32 + 1048 = 1080 exactly. So `screens()` and `geometry()`
  agree, which is the whole reason this reads *logical* monitors and
  divides the panel's pixel mode by the scale rather than reporting the
  mode directly — get that wrong and the two disagree on precisely the
  fractional-scale desktops where a caller cannot spot it by eye.

  Unmeasured here, because this session has one unscaled, unrotated
  output: the fractional-scale divide, the physical-layout-mode branch
  that must *not* divide, the 90°/270° axis swap, and the mirrored-pair
  case. All four are unit-tested against shapes transcribed from this
  machine's real `GetCurrentState` reply, but none has been seen on a
  desktop actually configured that way.

  The caveat: `SCREEN_INFO` still rides on `GnomeShellBackend`, which
  refuses to construct without the `pyguitest-window-control` extension.
  So a plain GNOME session without it gets no `screens()` either, even
  though Mutter would answer. That is an artifact of where the method
  lives, not of what Mutter allows, and splitting it into its own
  extension-free backend is the fix if anyone wants outputs without window
  control.

- **`Capability.INPUT_SYNC`** (2026-09-04, `examples/_eiinput_validate.py`)
  — `sync()` returned `True` in **2.2ms**. That number is the point of the
  feature: it replaces the `time.sleep(0.3)` that sat after every injected
  event in this very script, so the guess it removes was roughly 130x
  longer than the answer it replaces — and unlike the sleep, it is a fact
  rather than a hope. libei's ping/pong cannot answer before EIS has read
  past everything queued ahead of the ping.

  Two things came free with the run. `INPUT_SYNC` appeared in the
  capabilities `eiinput` offered, so the libei-1.4 probe (which builds a
  throwaway `Ping` rather than reading a version, since the binding
  resolves the symbol lazily) works against a real library. And the call
  went through a **composite** — the session was `eiinput+gnomeshell` —
  so `CompositeBackend`'s `_DISPATCH` routed it to the one member that
  serves it. That is the same routing whose absence made the tier-6
  operations unreachable (see the caveat at the end of this file), now
  exercised live for a new operation rather than only unit-tested.

  **Measured 2026-09-05, and it corrects the 2.2ms above**
  (`examples/_sync_under_load_validate.py`, 50 samples per phase). One
  sample is not a latency: idle, the same round trip runs a **median of
  11.6ms, p95 43.8ms, max 61ms**. 2.2ms was the lucky end of that spread,
  and the honest comparison against the 0.3s sleep is roughly 26x at the
  median rather than 130x — still an enormous margin, and still a fact
  where the sleep was a hope.

  The load result is the interesting one, and it does **not** support the
  hypothesis it was built to test. With all 7 cores saturated the round
  trip did not degrade at all: median **6.8ms**, p95 23.4ms, max 71.2ms.
  Nothing exceeded 0.3s and nothing returned `False`. The median actually
  *improved* under load — almost certainly CPU frequency scaling, where an
  idle core has to wake from a low-power state and a loaded one is already
  boosted.

  So the claim "under load a fixed sleep is sometimes too short" remains
  unproven, and the reason is that **CPU saturation is the wrong lever**.
  The EIS round trip is IPC latency, not userspace CPU work, and Mutter is
  scheduled ahead of the load anyway. Testing the hypothesis properly needs
  the *compositor* busy — heavy damage and repaint, many windows, or a
  large batch of events queued ahead of the ping so the PONG has to wait
  for them. The script measures bare round trips and says so; that is a
  lower bound, and the queue is the part not yet measured.

  The run also confirmed `eiinput` composes with `gnomeshell` on GNOME at
  all — the script had only ever named `windows` alongside it, which is
  right on KDE and resolves to nothing on Mutter, so its first GNOME run
  failed with the registry's generic "cannot drive this session" before
  the consent dialog and looked like an `eiinput` fault. The script now
  picks the window member per compositor.

- **`Capability.CLIPBOARD` through the Clipboard portal** (2026-09-04,
  `examples/_portal_clipboard_validate.py`, run by the user). The one
  stage-1 item that had shipped without ever meeting a real desktop, and
  the one that least deserved the benefit of the doubt: `set_clipboard()`
  hands the portal no bytes at all — it declares ownership with
  `SetSelection` and then has to answer a `SelectionTransfer` signal once
  per paste, from a GLib loop on a daemon thread. Every unit test for it
  drives `_on_transfer` directly, so all twenty would still pass on a
  desktop where the signal never arrives, and the symptom there is not an
  exception but a clipboard that reads as **empty** to everything.

  **It works.** `xclip`, a separate process, pasted back exactly what
  `set_clipboard()` wrote — twice, and then the replacement value — with
  `SelectionTransfer` firing five times to produce them. The write path,
  the riskiest code in the stage, is confirmed.

  Three runs were needed, and each one corrected the last. Two failures
  came with the first, both real; fixing them exposed a third bug; and
  the third run then disproved the explanation given for the first:

  `get_clipboard()` raised `AttributeError` against a selection `xclip`
  owned. `SelectionRead` had answered with an ordinary `(h)` reply and
  **no file descriptor list at all**, so the code read `.get` off `None`.
  The first explanation was wrong, and a third run is what showed it.
  `xclip` advertises exactly `TARGETS` and `UTF8_STRING` — measured with
  `xclip -t TARGETS -o` — so the obvious reading was that asking for
  `text/plain;charset=utf-8` had asked for something the owner did not
  have, and a fallback list of four spellings went in on that basis. The
  third run then reported which spelling actually answered:
  **`text/plain;charset=utf-8`, first try, no refusals.** The type that
  failed in run one works. Mutter maps X11 target atoms onto MIME types
  on the way across, as it should, and the fallback list fixed nothing.

  What the failure most likely was, on the evidence: a **race**. The read
  came immediately after `xclip` claimed the selection, and a portal
  answering a hand-over still in flight replies with no descriptor. The
  script's own bug is what turned that into a reported failure — its
  retry loop broke out on the first exception instead of retrying to its
  deadline, so one transient refusal ended the phase. Both are fixed: the
  loop retries, and the typed error now says the condition is often
  transient and suggests retrying through `wait_until`.

  The fallback list stays, relabelled as defensive rather than
  load-bearing, since it costs nothing when the first type answers — but
  nothing here is evidence that any spelling below the first is ever
  needed.

  Phase 0 of the first run read the *shell's* own clipboard content
  perfectly, which is worth noting for its own sake: the read worked
  against a settled owner, and that is exactly how a hand-over race would
  survive a less careful check.

  **A third bug surfaced on the second run**, in the same few lines and
  invisible until the first two were out of the way: phase 0 raised
  `'NoneType' object has no attribute 'decode'`. The descriptor the
  portal hands back can be **non-blocking**, and `BufferedReader.read()`
  answers `None` rather than bytes when a non-blocking read has nothing
  ready yet — so `os.fdopen(fd).read()` was never safe here, and only
  ever worked because the owner had usually already written. Reading now
  waits on the descriptor with `select` and drains it to EOF, bounded at
  five seconds, because the writer is another application reached through
  the portal and a clipboard read that blocks forever inside a test run
  is the worst of the available failures. Three bugs in one code path,
  each hidden behind the one before it — this is the case for running the
  thing rather than reasoning about it.

  The clipboard also **survived `close()`** — `xclip` still pasted the
  marker afterwards, contradicting a documented claim. But the transfer
  counter did not move, so nothing was asked of this process: something
  downstream had cached the bytes, and on GNOME that is Mutter's
  XWayland selection bridge. The docstring said "a script that sets the
  clipboard and exits leaves nothing behind"; what it can honestly say is
  that the session stops *serving*, and that what a given application
  sees afterwards depends on caching it does not control. Corrected in
  `PortalBackend.set_clipboard`, and the script now separates the two
  cases with the counter instead of reporting a flat failure.

  `primary=True` was refused on both halves, as designed — the portal
  interface has no PRIMARY selection. The second run passed all seven
  checks.

  Still unmeasured: no *native Wayland* client has read a selection this
  backend owns. `wl-paste` cannot do it on Mutter, which is why the
  witness is `xclip` through XWayland — so every result above is really
  "as seen from X11".

## Run live on GNOME Shell 51.rc (Wayland), through XWayland and natively

**2026-09-21, the developer's own live desktop** — the session
`docs/developers/status.md` in pyguitest-recorder had listed as never run
against. Fedora 45, GNOME Shell 51.rc, Mutter, XWayland on `:0`, input through
in-process uinput. The point of the run was the one question a single-protocol
desktop cannot ask: an XWayland session carries **both** kinds of client at
once, and several answers here turn out to depend on which kind is in front.
Driven with `gedit` (the one GTK3 application on this machine, so the toolkit
that publishes widget positions at all) and `gnome-calculator` (GTK4), each
started twice — once with `GDK_BACKEND=x11` as an XWayland client and once
natively — so every measurement below has its own control.

**Input reaches native Wayland clients, and the doctor used to deny it.** A
unique marker typed with `Session.type_text()` into a *native Wayland* gedit
was read back out of the document through AT-SPI: not "nothing raised", the
characters were found. The transport was in-process uinput, which injects
below the compositor and so reaches every client on the seat. The report had
been printing `XWayland: synthetic input reaches X11 clients only, never
native Wayland ones` three lines under `input uinput (in-process)` — the note
fired on the session type, when the limitation belongs to XTest and the tools
built on it. It is now asked of the transport, and says which tool it means.

**`focused()` answered with the shell, on every GNOME desktop.** Exactly two
elements carry AT-SPI's `FOCUSED` state here at any moment: GNOME Shell's own
`Main stage` window, and the focused widget inside the active application.
Both are published; a walk from the tree root reaches the shell's first, and
`focused()` returned `found[0]`. So it answered `Element('window', 'Main
stage')` while gedit's text field held focus, `focus_tracking_works()`
answered `False` on a desktop that demonstrably publishes per-widget focus,
and this file itself recorded that as a property of GNOME. It is our own bug,
and it was costing time as well as correctness: the walk covered every
application on the desktop — 1829 nodes in gnome-shell alone — at **4.49s a
call**. Searching the active window's application first and preferring a
widget over a toplevel gives **0.33s** and the right element. Confirmed in
both toolkits and both protocols: GTK3 through XWayland and GTK4 natively
each answered with their own focused text field, and
`focus_tracking_works()` now answers `True`.

**`NO_AT_BRIDGE` was set, and nothing said so.** Every GTK3 application on
this session published nothing to the accessibility bus while GTK4 ones
published normally — because `NO_AT_BRIDGE=1` was exported into the
environment by the tool runner the session was driven from. GTK3 and Qt read
it at startup and skip registering entirely; GTK4 ignores it, which is what
made the gap look selective. `libatspi`, `dogtail` and the bus were all
healthy throughout, so `doctor` reported `Nothing missing` while a whole
toolkit was invisible. Unsetting it for the launched process, and nothing
else, made gedit appear in the tree immediately. `doctor` now names the
variable when it is set.

**A window is listed before it has a position.** `wait_for_window` returned a
native Wayland gedit whose `geometry()` read `(0, 0, 0, 0)` for about 0.3s
before settling to `(510, 183, 900, 747)`; the snapshot it handed back could
also carry an empty `app_id` and a `pid` of `None`. The same application
through XWayland never showed it — a frame rect was there from the first
observation. A zero rectangle is a well-formed answer, so arithmetic on it
produces a point at the screen origin rather than an error.
`focus_window()`'s existing wait covers it; it is in
[troubleshooting.md](troubleshooting.md) because nothing else says so.

**`app_id` is protocol-specific, and the same application has two.** gedit
reports `Gedit` through XWayland (the class half of `WM_CLASS`) and `gedit`
natively (the `xdg_toplevel` id); gnome-calculator reports
`gnome-calculator` and `org.gnome.Calculator`. `_app_id_match` has always
documented this and `find_windows` has always taken several ids for it — what
was missing was anything *saying* so at the point it bites. A recording made
through XWayland and replayed against the same application running natively
raised `WindowNotFound: no window matching app_id='Gedit'` on its first line;
changing that one line to `app_id=("Gedit", "gedit")` made the same script
replay clean, with the document reading back `Ada Lovelace`. The recorder now
writes that advice into any script it generates from an XWayland recording.

**A full record-and-replay round trip, twice.** `pyguitest-recorder` recorded
gedit as an XWayland client on this session — typed text, a click on the
`Open` button, the file chooser it raised, and the Escape that dismissed it —
and the generated script replayed into a fresh copy of the application with
the document read back through AT-SPI to confirm it, then into a *native
Wayland* copy with both app ids named. Four bugs in the recorder were found
and fixed along the way; they are recorded in that repository's
`docs/developers/status.md` rather than here.

**What this run did not settle.** Element geometry for native Wayland clients
is wrong rather than withheld, and is only documented rather than fixed —
see the caveat below. The lag that made the recorder's window identities
stale is much smaller but not gone. And nothing here was run on KDE, whose
XWayland is a different implementation of the same split.

## Run unattended in a headless GNOME session

New on 2026-09-04, and the first thing here that is a regression test
rather than a record of someone watching a screen. `scripts/headless-
session.sh` starts `gnome-shell --headless --virtual-monitor WxH` on its
own session bus, so it neither collides with a running shell nor shows
anything on the display, and runs a command inside it.

`./scripts/headless-session.sh ./scripts/validate-gnome-extension.sh` is
green end to end — on a Fedora desktop and, since 2026-09-05, on a GitHub
runner: 9 of 9 shell-level checks, and the whole
`GnomeShellBackend` battery under them — `move_window` leaving size
alone, `resize_window` leaving position alone, the two composing over six
rounds, a 600×400 PNG from `capture()` matching the window exactly, the
`new`/`title`/`close` window events, and `window_at()` hitting the right
window. Nobody clicked anything.

**Re-run 2026-09-08 (GNOME Shell 51.rc) after adding `app_id`.** The
extension's `ListWindows` gained a tenth field, `wm_class`, appended rather
than inserted so an older extension and a newer Python still agree on the
first nine — the validation script now checks for it two ways: the
introspected D-Bus signature (`a(uisiiiibbs)`) and, live, that a real window
actually carries a non-empty `app_id` (the spawned probe window answered
`'local.pyguitest.ProbeWindow'`). Both passed, and the whole battery around
them still did too — the same run is what caught that `GnomeShellBackend.
geometry()` had an exact 9-element tuple unpack that the new tenth field
would have broken outright; fixed to a trailing `*_rest` before this run,
confirmed by the geometry battery still passing with it in place. 10 of 10
shell-level checks; see `metadata.json`'s `"0.4.0-appid"`.

Two things it settles that the plan could only guess at. The headless
backend does **not** object to the seat situation — the open question that
decided whether pyguitest could have CI at all. And the GNOME Shell
extension loads and exports its D-Bus object in headless mode exactly as
it does in a real session, so the COMPOSITOR tier is testable without a
desktop.

`screens()` is worth its own line: it answers `Screen(0, 1280x720
'Meta-0')` against `--virtual-monitor 1280x720`. On a real monitor that
check can only confirm the number matches the compositor's own; here the
number was *chosen*, which is a stronger test of the same code.

Three findings came out of getting there, all now handled:

- **`connect()` aborted the process** on a session with no accessibility
  bus. Not an exception — libatspi answers an unreachable bus with
  `g_error()`, which is `abort()`, and `import dogtail.tree` reaches it at
  import time. No `try`/`except` can catch that, so `backends/atspi.py`
  now asks, before importing anything, the three questions libatspi asks in
  libatspi's own order — `$AT_SPI_BUS_ADDRESS`, then the `AT_SPI_BUS`
  property on the X11 root window, then `org.a11y.Bus.GetAddress` on the
  session bus — and connects to the address the first of them yields. This
  was reachable in any container or CI runner, not only here.
- **The shell takes its bus name about 4.4 seconds before its extensions
  are loaded.** A connect in that window fails with "Object does not exist
  at path" — the same error an extension that is not installed gives. The
  script waits for both.
- **A window can be listed before it has a size.** Mutter publishes a
  toplevel to `ListWindows` before the client's first configure round
  trip, so an unlucky first look gets a real window whose `frame_rect` is
  still 0×0. The validation script now waits for a sized window; a caller
  doing `wait_for_window()` then `geometry()` can see the same 0×0.

**The CI runner is GNOME Shell 46, not 51**, which turns out to be the
most useful thing about it. The two capture paths in the extension are
split by shell version -- `_captureLegacy` uses `Meta.WindowActor.
get_image()`, which Mutter 51 removed -- so a developer machine on 51 and
a runner on 46 exercise *different code*, and neither can run the other's.
That is how the legacy path's uncropped capture was finally caught after
months as an unconfirmed comment: nothing here could execute it. Read a
green CI run as covering Shell 46, and the desktop runs above as covering
51; they are complementary, not redundant.

What it does not cover: input injection reaching a client, anything
needing the portal's consent dialog (there is nobody to click it), and
every non-GNOME desktop.

## Run live on KDE Plasma 6 / KWin (XWayland)

- **`eiinput` after its negotiation moved into python-libei** (2026-09-01),
  the same `examples/_eiinput_portal_validate.py` run as the GNOME entry
  above, and it passed here too. Both portal implementations therefore
  behave the same through `libei.portal` as they did through the in-tree
  copy this package used to carry, which is what the cutover needed
  established and the last thing that was outstanding about it.
- **AT-SPI on KDE needs `toolkit-accessibility` turned on**, found while
  doing that run, and worth knowing because *nothing reports it*. GTK
  applications load their AT-SPI bridge only when the GNOME setting
  `org.gnome.desktop.interface toolkit-accessibility` is true. It is on by
  default in a GNOME session and off in a KDE one, and with it off the
  failure is silent in every direction: the packages are installed, `doctor`
  reports AT-SPI present, dogtail connects without complaint, and element
  queries just return nothing — indistinguishable from an application that
  genuinely has no widgets. `gsettings set org.gnome.desktop.interface
  toolkit-accessibility true` fixed it immediately. Written up in
  [install.md](install.md), and `doctor` now warns about it — but only on
  KWin. Measuring the same setting on the GNOME host above found it **off
  there too, with AT-SPI working perfectly**, so "off" is not by itself
  evidence of anything; the mechanism is unconfirmed (plausibly GNOME's
  session registers GTK applications with the accessibility bus regardless). The
  warning is therefore scoped to the one desktop where the failure was
  actually seen, and `pyguitest debug` reports the raw value everywhere,
  which is what would show it mattering somewhere else.
- **`KdotoolBackend`** — `windows()`, `geometry()`, `active_window()`,
  `activate_window()`, `move_window()`, `resize_window()`, `window_at()`
  (hit and miss), `minimize_window()`/restore, and `is_window_viewable()`'s
  deliberate `CapabilityUnsupported` refusal all confirmed against a real
  KWin, driven through `examples/_kdotool_validate.py` rather than only
  constructed. `resize_window()` needed a second pass: it first looked like
  a no-op against a `zenity` dialog, but running kdotool's own
  `windowsize` CLI directly against that same dialog showed the identical
  no-op, which pointed at the dialog (GTK message dialogs are not
  resizable) rather than the backend; switching the throwaway window to
  `gedit`, and to a target size guaranteed to differ from its default,
  confirmed the resize itself works.
- One real bug surfaced and was fixed: `geometry()` assumed
  `getwindowgeometry`'s position was always a plain integer pair and threw
  `ValueError` the moment it was not. A window mid-animation reported a
  genuinely fractional position live (`545,274.5403238932292`, from a
  `Konsole` window open at the time, not the window under test) —
  `_windows_with_geometry()` calls `geometry()` on every open window for a
  hit-test, so this crashed `window_at()` even though the window it was
  testing was unaffected. Fixed by parsing each component as `float` and
  rounding, covered by a regression test using that exact recorded value.
- **`UinputBackend`**, driven through the default composite (`atspi` +
  `uinput` + `capture:spectacle` + `imagesearch:compare`): `send_keys()`'s
  literal text, its `^(a)` (select-all) modifier notation, and `{BAC}`
  (backspace) all confirmed against a real `gedit` window.
- A real bug surfaced and was fixed: `CompositeBackend` never overrode
  `MODIFIER_KEYS`/`KEY_ALIASES`/`resolve_char_key`, so `send_keys()` (which
  reads them straight off `self.backend`) built key names in the base
  class's inherited X11-keysym vocabulary — `"Control_L"` for `^` — no
  matter which member actually presses them. On this session the
  composite's only `KEY_EVENT` provider is `UinputBackend`, which speaks
  evdev names (`"LEFTCTRL"`) and raised `ValueError: unknown key name
  'Control_L'` the moment `send_keys("^(a)")` ran — the first time any
  script had exercised modifier-key `send_keys()` through the default
  composite rather than a single forced backend. Fixed by routing all
  three to whichever member provides `Capability.KEY_EVENT`, the same way
  every other composite operation is dispatched — see `input.py`'s
  `ToolInputBackend`, which already did this per-tool and was the model for
  the fix. Not KWin-specific: the same crash would occur on any desktop
  where uinput ends up as the composite's key-event provider (for example,
  GNOME with no `xdotool`/`wtype` installed).
- A second, unrelated bug surfaced by the same run: the shipped
  `examples/07_keys_and_pointer.py` itself used `{BKSP}` for backspace,
  which is not one of `KEY_ALIASES`' abbreviations (only `BAC`/`BS`/`BKS`,
  or the unabbreviated `BackSpace`) — sent through to `press_key("BKSP")`
  unchanged and rejected by every backend. Fixed to `{BAC}`.
- **`ToolCaptureBackend` (`spectacle`)** — whole-screen capture confirmed
  against a real KWin, but not reliably: `spectacle -b -n -f -o path`
  intermittently exits 0 and leaves `path` at 0 bytes, interspersed with
  runs that produce a real 1920x1080 PNG, no code or environment change in
  between. Root cause confirmed with pyguitest entirely out of the loop --
  running plain `spectacle -b -n -f -o /tmp/test.png` directly in a
  terminal reproduced it with spectacle's own stdout explaining why:

      KWin screenshot request failed:
      The process is not authorized to take a screenshot
      - Method: CaptureScreen
      - Method specific arguments: "Virtual-1"

  KWin's `ScreenShot2` D-Bus interface intermittently refuses spectacle's
  own `CaptureScreen` request -- on the same system, the same binary, no
  configuration change -- and spectacle treats that refusal as a non-fatal
  condition: it prints the error and still exits 0 with no output file.
  This is a KWin/spectacle bug, not a pyguitest one, and not reproducible
  from outside that specific interactive session (well over a dozen
  attempts from this session's own shell, direct CLI and through
  `subprocess`, never hit it). Nothing useful in `journalctl` either --
  both KWin's and spectacle's sides of this print to stdout/stderr only,
  not through the service manager. Left as an open upstream question.
- A real bug this exposed, independent of the root cause above: `capture()`
  trusted the tool's exit code alone. Fixed by checking the destination is
  non-empty before returning its path — for `_capture_then_crop` too, on
  both the intermediate whole-screen shot and the final cropped file — so
  a repeat of the same silent failure now raises a clear, actionable error
  instead of handing back a path to a corrupt image under a name that
  claims success.
- **`Capability.TEXT_ENTRY`** through the default composite (`atspi` for
  window listing/activation, `uinput` for the typing itself) — confirmed
  against a real `gedit`, driven through `examples/04_drive_an_editor.py`
  rather than only constructed: `wait_for_window`, `activate_window`, and
  `type_text()` all worked against a real KWin session, and the typed text
  landed correctly. No bug found. Two warnings appeared alongside it,
  neither a pyguitest issue: `KeymapWarning` is pyguitest's own, expected
  notice that uinput injects raw scancodes below the compositor, so typed
  text depends on the session's keyboard layout matching what it assumes
  (it did, here); and a `Gtk-WARNING` about gedit's own call to the
  `org.freedesktop.portal.Inhibit` D-Bus portal failing with
  `AccessDenied: Unable to open /proc/<pid>/root` is gedit trying to block
  session sleep while editing, unrelated to pyguitest's input injection.
- **`examples/06_a_real_test.py`**, the package's own recommended
  `unittest` pattern, run end to end against real `gedit` on KDE/KWin —
  window resize, `is_window_viewable`, and typed-text-lands-in-the-tree all
  confirmed live.
- Two real bugs surfaced and were fixed. First: `test_the_window_is_actually_showing`
  guarded `is_window_viewable()` with `gui.supports(Capability.WINDOW_STATE)`,
  but `KdotoolBackend` declares `WINDOW_STATE` for `active_window()`'s sake
  and still refuses `is_window_viewable()` itself (see above) — `supports()`
  answers for the coarser capability, not this one verb, so the guard could
  not predict the refusal and the test errored instead of skipping. Fixed
  by catching `CapabilityUnsupported` around the call and skipping on it.
- Second: both this file and `examples/04_drive_an_editor.py` type text
  into the editor, then clean up with a bare `process.terminate()`. Once
  the document has unsaved text, gedit's response to SIGTERM is to raise
  its own "Save changes?" dialog rather than exit — confirmed live: the
  process was still running by the time the interpreter exited, reported
  as a `ResourceWarning` from `subprocess.Popen.__del__` rather than
  anything pyguitest raised itself. Fixed both examples to `wait(timeout=5)`
  after `terminate()`, falling back to `kill()` so cleanup cannot hang on
  that dialog. Re-run after the fix: no warning, `OK (skipped=1)`.
- **`eiinput` (`LibeiBackend`)** — previously validated only on GNOME Shell
  (below); confirmed on real KDE/KWin too, driven through
  `examples/_eiinput_validate.py`. `connect(backend="eiinput")` negotiated
  a `RemoteDesktop` portal session against `xdg-desktop-portal-kde`
  successfully -- KDE's own consent dialog appeared as expected and was
  clicked through by hand, confirming this is a real negotiation and not
  a silently-approved no-op -- and all five capabilities it can offer came
  back
  (`KEY_EVENT`, `POINTER_BUTTON`, `POINTER_MOVE`, `POINTER_SCROLL`,
  `TEXT_ENTRY`), and `move_mouse`, `click`, `scroll`, and `type_text` all
  worked against a real `gedit` window. No bug found. This answers the
  question ADR 002 and this file both left open: KDE's portal implements
  the same `RemoteDesktop`+libei path GNOME's does, at least for the
  device-capability surface this backend uses.
- **`Capability.CLIPBOARD`** (`ToolClipboardBackend`, new this session) --
  round trip, persistence past the call returning, and a second write
  replacing rather than appending, all confirmed against the real KDE
  clipboard through `examples/_clipboard_validate.py`. A by-hand spike
  came first: `echo -n text | wl-copy` followed by `wl-paste` round-tripped
  correctly on KWin, and the `wl-copy` process was still resident in `ps`
  afterwards -- proof both that wl-clipboard works on KWin at all (it is
  not a wlroots compositor, and this was previously unconfirmed) and that
  it persists a selection by forking into the background, the way it does
  on wlroots compositors.
- A real bug surfaced by the very next run, through pyguitest's own code
  rather than the by-hand spike, and fixed before ever shipping:
  `set_clipboard()` hung for the full 15-second subprocess timeout on
  every call. `_run` used `subprocess.run(..., capture_output=True)`
  unconditionally, which pipes stdout/stderr -- and a forked child
  inherits its parent's file descriptors, so the daemonized `wl-copy`
  grandchild ended up holding the write end of those pipes open long
  after the tracked process exited. `communicate()` waits for the pipes
  to reach EOF as well as the process to exit, so it hung on a fork that
  had already succeeded. The by-hand spike never hit this because a
  shell's `|` connects `wl-copy`'s stdout/stderr to the terminal, not to
  a pipe `communicate()` is waiting to drain -- which is exactly why the
  easy confirmation looked clean and the first real one did not. Fixed by
  giving the write call `DEVNULL` rather than `PIPE` for stdout/stderr
  (the read call, which never forks, keeps `PIPE`); re-run after the fix
  completed in 0.07s instead of timing out. The accepted cost is losing
  stderr detail on a write failure specifically, which is the right side
  to lose it on rather than hanging every successful write for 15 seconds.
- **`Capability.WINDOW_CURSOR_QUERY`** (`X11Backend.is_window_cursor()`,
  the fifth tier-6 capability, previously only run against a fake Xlib) --
  forced under XWayland on this session, through
  `examples/_cursor_validate.py`. The protocol call itself works: it
  returns a plain boolean for every shape queried, no error, no hang.
  What it returns is the interesting part. Five visually distinct classic
  cursor-font shapes (`XC_X_CURSOR`, `XC_CROSSHAIR`, `XC_HAND2`,
  `XC_LEFT_PTR`, `XC_XTERM`) were all queried at one point of plain
  desktop background, where an ordinary arrow was unambiguously being
  shown -- and every single one came back `False`, `XC_LEFT_PTR`
  included. Reading `Xlib.ext.xtest`'s source (there is no higher-level
  documentation for `CompareCursor` to check against) shows pyguitest
  always calls it with an explicit cursor object built from the classic X
  core cursor font, never the `CurrentCursor` sentinel -- so this is
  consistent with a themed desktop cursor (Xcursor/Breeze on this KDE
  session, and the default on essentially every modern desktop) simply
  never bitwise-matching a classic bitmap font cursor, regardless of
  shape or what is actually on screen. Not a crash and not something a
  code fix addresses -- matching X11::GUITest's own original `IsWindowCursor`
  is the whole point of this backend's contract -- but a real practical
  limitation worth being explicit about: `is_window_cursor()` should be
  expected to read `False` on most real, modern desktops no matter what
  cursor is actually showing.
- Getting to that point surfaced two things outside `is_window_cursor()`
  itself, both left as open questions rather than chased down further:
  a plain GTK app (`gedit`) rendered as a native Wayland surface with no
  XWayland-visible top-level at all, invisible to `X11Backend.windows()`
  until relaunched with `GDK_BACKEND=x11` forcing it through XWayland;
  and once visible that way, its `geometry()` came back with implausible
  negative coordinates resembling those of KWin's own internal "Wayland
  to X Recording bridge" window, hinting at a KWin-specific counterpart
  to the GNOME/Mutter `geometry()` caveat below -- unconfirmed, and
  deliberately not pursued further in this pass.
- **`Capability.WINDOW_EVENTS`** (`KWinEventsBackend`, new this session) --
  KDE's one remaining real capability gap before this: `kdotool` has no
  event-subscription mechanism at all (checked against `kdotool --help`
  directly -- purely query/action, unlike `xdotool behave`), so
  `wait_for_window`/`window_events` had no path here at all until now.
  Closed by an ad hoc KWin script (`_kwin_window_events.js`, shipped as
  package data and loaded via `org.kde.kwin.Scripting.loadScript()` +
  `Script.run()` at construction -- no install-and-enable step, unlike
  the GNOME Shell extension this mirrors in spirit but not in mechanism)
  that calls back into a small D-Bus service this backend hosts itself.
  The architecture inverts relative to GNOME's extension for a concrete
  reason: introspecting `org.kde.kwin.Scripting` live turned up
  `loadScript`/`Script.run` (load and run an arbitrary file, well
  documented) and `callDBus(...)` inside a script (call an *existing*
  service, also well documented) but no way for a script to register a
  new D-Bus interface or emit its own signal -- so the script became the
  client, not the server.
  Confirmed live end to end, both at the mechanism level
  (`scripts/validate-kwin-events.sh`, 7/7) and through the real backend
  class (`examples/_kwin_events_validate.py`): `wait_for_window("bash")`
  found an already-open Konsole window immediately via `kdotool search`
  (the existing-match check this backend needs since it has no
  `windows()` of its own), and `wait_for_window("gedit")` on a freshly
  spawned window returned only once a live `new` event arrived from the
  KWin script; a later `close` event also arrived correctly once that
  process was terminated. `window.internalId` (the KWin script's own
  window identifier) matches `kdotool`'s UUID handle format exactly
  (`{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}`), cross-checked against a
  real `kdotool search .` listing -- which is what lets a `Window` this
  backend yields interoperate with `KdotoolBackend`'s other operations
  (geometry, activate, ...) through the composite, since `CompositeBackend`
  reads `Window.handle` directly with no ownership check.
  One real bug surfaced building this and was fixed before it ever ran
  against a live KWin: an early draft of `window_events()` pumped
  `GLib.MainContext.default().iteration(True)` in a plain polling loop,
  which blocks indefinitely when nothing else is scheduled on the
  context -- exactly the state a `connect=False` test backend is in,
  deliberately, so unit tests could exercise the event queue without a
  real KWin -- silently ignoring `timeout` altogether. Fixed by mirroring
  `GnomeShellBackend.window_events()`'s proven `GLib.MainLoop` +
  `timeout_add` + wake-on-event shape instead.
  A second, narrower thing surfaced and was worked around rather than
  fixed, since there was nothing in this codebase to fix: the KWin
  script's own `workspace.windowList()`, called as a function, reliably
  broke script execution -- every statement after it, and even a
  `callDBus` placed *before* it in the same script, failed to arrive
  at the hosted service, though a bare `callDBus` and one wrapped in an
  ordinary function both worked fine in isolation. Enumerating
  `workspace`'s own property names (`for (var k in workspace)`) turned
  up `stackingOrder` alongside `windowList` -- and `stackingOrder`, read
  as a plain property rather than called as a function, worked without
  issue: iterating it and reading `.internalId`/`.caption` on each entry
  produced exactly the windows a real `kdotool search .` also listed.
  Used in the shipped script instead of `windowList()` for that reason.

## Run live on KDE Plasma 6 / KWin, genuinely native Wayland

A separate box from the KDE session above: a real graphical login
(`kwin_wayland`, not `_wrapper`'s XWayland-only mode -- `WAYLAND_DISPLAY` set,
`XDG_SESSION_TYPE=wayland`, `XDG_CURRENT_DESKTOP=KDE`), confirmed before
anything else ran by reading `kwin_wayland`'s own argv and the session's
`systemctl --user show-environment`. Answers roadmap item 13: every run
above this section forced things through XWayland (`X11Backend`, or GTK
apps launched under `GDK_BACKEND=x11`) or, for the section itself, ran in a
session labelled "(XWayland)" outright; nothing in this file had yet driven
a real KWin **Wayland** session end to end, and no Qt application had ever
met the AT-SPI backend at all.

**Note for reaching this session over SSH**: unlike a plain login shell, a
bare `ssh` here does not inherit `WAYLAND_DISPLAY`/`XDG_CURRENT_DESKTOP`/
`XDG_SESSION_TYPE` from the graphical session's systemd user environment --
`pyguitest doctor` reports `session unknown` / `compositor none` until those
three (plus `DBUS_SESSION_BUS_ADDRESS`, as on the GNOME 50 box) are exported
from `systemctl --user show-environment`, at which point it correctly
reports `session wayland` / `compositor kwin (KDE)`.

- **`KdotoolBackend`** -- `windows()`, `geometry()`, `active_window()`,
  `activate_window()`, `move_window()`, `resize_window()`, `window_at()`
  (hit and miss), `minimize_window()`/restore, and `is_window_viewable()`'s
  deliberate refusal, all re-confirmed against a real KWin **Wayland**
  session via `examples/_kdotool_validate.py`. No difference from the
  XWayland run above -- kdotool talks to KWin's own scripting interface
  either way, not to X.
- **`KWinEventsBackend`** -- re-confirmed both at the script level
  (`scripts/validate-kwin-events.sh`, 7/7) and through the backend class
  (`examples/_kwin_events_validate.py`): an already-open window found
  immediately with no event needed, a freshly spawned window's `new` event,
  and its `close` event after termination. Also unaffected by XWayland vs
  native Wayland, for the same reason.
- **Screen capture (spectacle)** and **clipboard (`wl-copy`)** -- both work:
  a whole-desktop screenshot, a window cropped from it via `WINDOW_GEOMETRY`,
  and a clipboard round trip, none of which had been re-checked specifically
  under native Wayland on this desktop before.
- **AT-SPI against a real Qt6/KF6 application (KCalc) -- the first time any
  Qt application has met this backend.** The accessible tree is fully
  reachable: 235 nodes, every expected role present (`button`, `check box`,
  `combo box`, `list`, `menu bar`, `radio button`, `scroll bar`, `text`, and
  more). Two real findings came out of driving it, not just listing it:
  - **Numeric and operator buttons publish their accessible name as the
    spelled-out English word, not the glyph on the button face**: `"Five"`,
    `"Add"`, `"Subtract"`, `"Multiply"`, `"Divide"`, `"Equals"`, `"Decimal
    point"`, `"Percentage"`, `"All clear"`, and so on -- never `"5"`, `"+"`,
    `"="`. GTK's own calculator does the opposite (`gui.button("C")` already
    documented above as matching a literal glyph). Anything written against
    Qt/KDE apps with `gui.button("5")`-style code needs the spelled-out name
    instead; this is a toolkit naming convention, not a bug, and confirmed
    specific to number/operator keys -- named function keys (`"Sine"`,
    `"log"`, `"mod"`, memory slots `"C1"`-`"C6"`) already read naturally.
  - **A real bug, found and fixed**: `Element.click()` raised a
    `gnome-ponytail-daemon` `RuntimeError` for every button tried. Root
    cause confirmed by reading dogtail's own source (`Node.click()` in
    `dogtail/tree.py`, `click()` in `dogtail/rawinput.py`): under Wayland it
    unconditionally routes a synthetic coordinate click through GNOME's
    ponytail daemon, with no other path, regardless of desktop -- so this is
    not KDE-specific, it would hit sway, Hyprland and niri identically, and
    nothing in this file had driven `Element.click()` under Wayland at all
    before now to notice. Confirmed via `AtspiBackend`'s own `_pyatspi`/
    `geometry()` precedent (which documents the same daemon for a different
    call, `Component.get_size`/`get_position`, and has no fallback because
    none exists there) that `click()` is different: AT-SPI's action
    interface reaches the same button with no coordinates and no daemon at
    all. `Element.click()` now tries `node.click()` first and, only on that
    specific ponytail `RuntimeError`, falls back to `doActionNamed("Press"
    or "click")` if the element offers one; an unrelated `RuntimeError` is
    still raised as-is. **Verified end to end, real click() this time, not
    the do_action() workaround**: pressed "Seven", "Multiply", "Two",
    "Equals" on a real KCalc window, and `7×2=14` read back correctly from
    the accessible tree afterward.
- **A second real bug, found and fixed, unrelated to Qt**: `window_element
  (window.title)` -- the natural way to scope an element search to a
  `Window` already in hand -- raised `WindowNotFound` against GNOME Text
  Editor's own default title, `"New Document (Draft) - Text Editor"`,
  because `find_window`/`wait_for_window`/`window_element` compiled `title`
  as a regex unconditionally, and `(Draft)` reads as a capture group: the
  literal parentheses never match themselves. `re.compile(title).search
  (title)` on that exact string reproduces it in isolation, `False`.
  Confirmed as a real, general footgun (not a one-off): `elements()`/
  `element()`'s own docstring already claimed to mirror "the same
  convention find_window uses" for `name`/`description` -- treat a plain
  string as a literal match, a compiled `re.Pattern` as real regex -- but
  find_window never actually did that; it always compiled a plain string as
  regex. Fixed to actually match: a plain string is escaped first (literal
  substring match), a compiled pattern is used as-is. Existing regex-reliant
  callers updated to pass one explicitly: `examples/02_find_windows.py`
  (built specifically to demonstrate FindWindowLike.pl-style regex title
  matching) and `examples/_eiinput_validate.py` (an `(?i)a|b` alternation).
- **A third, separate finding on the same GNOME Text Editor window, NOT
  fixed because there is nothing on pyguitest's side to fix**: even after
  the regex fix above, `window_element("Text Editor")` still could not find
  it. Direct inspection (`gui.elements(role="frame")`) showed why: this
  native-Wayland GTK4 window's AT-SPI **frame node has an empty name**
  entirely -- not a matching problem, there is nothing to match. Confirmed
  by process: every element belonging to the editor's own pid (97 of them)
  was enumerable and correct -- the running application, its "document
  restored" notification bar, its internal panels -- but none with a
  `frame`/`window`/`dialog` role carried this window's title, or any name
  at all. Contrast with KCalc immediately above, where `window_element
  ("KCalc")` worked correctly on the first try: a Qt6/KF6 application's
  AT-SPI frame under KWin publishes its title; this GTK4 application's does
  not. `type_text()` into the window still worked throughout (uinput
  injects independently of AT-SPI), so the practical impact is scoped to
  `window_element()`-based scoping for a foreign-toolkit app specifically,
  not to window management or input generally. Not root-caused further --
  plausibly the same class of gap as the already-documented Electron/AT-SPI
  membership disagreement below, where a toplevel a compositor tracks is
  not the same thing an accessibility bridge chooses to publish, though the
  mechanism here (an empty name rather than a missing node) is different
  enough that this is recorded as its own finding rather than assumed to be
  the same bug.
- **A live, user-observed note, not independently measured**: driving
  KCalc's buttons one at a time via AT-SPI actions was visibly slow to
  someone watching the session directly, more than the same sequence of
  calls felt on other boxes in this file. Recorded as reported rather than
  benchmarked -- it could be AT-SPI action dispatch, this VM's own display
  pipeline (VirtualBox, software rendering -- `VMware: No 3D enabled` /
  `libEGL warning: egl: failed to create dri2 screen` appeared in every run
  here), or something else; worth a real measurement if it matters later.
- **`eiinput` (`LibeiBackend`) against `xdg-desktop-portal-kde`, this time on
  genuinely native Wayland** -- every earlier KDE `eiinput` run in this file
  was on the session labelled "(XWayland)" above. `connect(backend=
  ["eiinput", "windows"])` negotiated a real `RemoteDesktop` portal session,
  a user watching the session clicked through KDE's consent dialog, and
  `move_mouse`/`click`/`scroll`/`type_text`/`sync` all completed against a
  real `gedit` window with no error (`sync()` returning `True` in 0.5ms).
  Offered capabilities matched the XWayland run: `INPUT_SYNC`, `KEY_EVENT`,
  `POINTER_BUTTON`, `POINTER_MOVE`, `POINTER_SCROLL`, `TEXT_ENTRY`.
- **The KWin private EIS bypass (`org.kde.KWin.EIS.RemoteDesktop.
  connectToEIS`) verified live for the first time.** Identified by reading
  `xdg-desktop-portal-kde`'s own `src/remotedesktop.cpp` months earlier, with
  no KDE box available to confirm it; this box is the first chance. Called
  directly on the plain session bus -- no portal, no `Session`/`Request`
  object, nothing `xdg-desktop-portal-kde` itself would go through --
  `connectToEIS(7)` (the `KEYBOARD|POINTER|TOUCHSCREEN` bitmask the portal's
  own `DeviceType` enum uses) returned a real Unix socket fd (confirmed via
  `fstat`: `S_IFSOCK`) and a cookie, **with no consent dialog of any kind**,
  in well under a second. `disconnect(cookie)` released it cleanly
  afterward. Confirms the finding exactly as read from source: this is a
  genuine, working, dialog-free path to an EIS connection, distinct from
  `eiinput`'s own portal-mediated `ConnectToEIS` immediately above. Not
  wired into `eiinput.py` or python-libei -- that is real integration work
  (an alternative fd source alongside the portal negotiation path,
  `backends/eiinput.py` docs the shape it would take), deliberately left as
  a follow-up rather than done in the same pass as verifying the bypass
  itself works at all.

## Run live on Ubuntu 24.04 LTS (GNOME Shell 46, Wayland)

Answers roadmap item 14 (Debian/Ubuntu LTS). A VirtualBox VM, not a physical
machine — `vmwgfx`/`gbm` software rendering, per Mutter's own startup log —
which matters below: this box is measurably slower and more timing-variable
than every other machine this file records, and that is exactly what
surfaced a real bug nothing else had. Ubuntu's own session mode
(`XDG_CURRENT_DESKTOP=ubuntu:GNOME`), not vanilla GNOME; reached over SSH, so
`DBUS_SESSION_BUS_ADDRESS`/`XDG_SESSION_TYPE`/`XDG_RUNTIME_DIR` needed
exporting by hand first, same as the GNOME 50 and KDE-native-Wayland boxes.

**Full gate green**: Python 3.12.3, the whole suite plus ruff/format/mypy,
via `pip install -e '.[dev,atspi,x11,uinput]'` in a `--system-site-packages`
venv (`python3-pyatspi`/`gir1.2-atspi-2.0`/`python3-evdev` all come from
`apt`, per docs/install.md's own table). `tests/test_portal_dbusmock.py` ran
for real too — 4/4, not skipped, against a genuine private `dbus-daemon`.

**Compositor tier, via `headless-session.sh`**: installed
`pyguitest-window-control`, then `validate-gnome-extension.sh` passed every
check — window list/move/resize/activate/minimize, a real captured PNG, and
real `new`/`close` window events from a spawned-and-killed `gnome-text-editor`.
No different from GNOME Shell 46 elsewhere in this file, except for how it
was reached: see the bug below.

**A real bug, found and fixed: `GnomeShellBackend` could hang `connect()`
forever.** Its D-Bus calls to the extension used `call_sync(..., -1, ...)`
— "wait forever" — on the assumption that a call over the local session bus
is always near-instant. On this VM it measurably is not, always: the
extension's D-Bus name and object can become reachable (satisfying
`headless-session.sh`'s own readiness wait) while Mutter's own
display/compositor state is still settling, and a call landing in that
window then blocks with no reply, ever. Confirmed **outside pyguitest and
outside Python entirely** — a bare `gdbus call ... CaptureWindow 0 ''`
against a freshly-started headless shell hung past a 15-second `timeout`,
proving this is a live GNOME Shell/Mutter timing race on this hardware, not
a PyGObject or `call_sync` usage bug. Non-deterministic across runs of the
identical command: a fresh headless shell sometimes answered inside
milliseconds, sometimes never. Fixed with a bounded 5-second timeout
(`_CALL_TIMEOUT_MS` in `gnomeshell.py`) — every caller already turns a raised
D-Bus error into a normal `BackendUnavailable`/"cannot capture" result, so
this trades an unrecoverable hang for a fast, catchable one. **Verified live
on this box**: re-running the exact scenario that hung before (a
just-auto-enabled extension, immediately probed) now returns in a few
seconds instead of never.

**AT-SPI window discovery, activation, and resize, confirmed correct against
a real `gnome-text-editor`**: `windows()`, `wait_for_window()`,
`activate_window()`, and `resize_window()`/`geometry()`'s settle-and-read-back
all matched a live window exactly as documented elsewhere in this file.

**A caveat, not a pyguitest bug: `dogtail`'s own import can hang inside
`headless-session.sh`'s default mode, on this VM specifically.**
`dogtail.tree` imports `gi.overrides.Gdk` at module load, and that import
hung (confirmed via `faulthandler.dump_traceback_later`, stuck inside
`Gdk.py`'s own module body) when `pyguitest.connect()` first pulled in
`AtspiBackend` immediately after a fresh headless shell came up **with
XWayland enabled** (`headless-session.sh`'s default — matching what CI's own
compositor job uses, which has never reported this). Passing `--no-x11`
made it disappear every time it was tried; the same command that hung also
succeeded instantly on other runs with X11 left enabled, so this reads as an
XWayland-readiness race that a real login session (XWayland already up for
the whole session's lifetime) or CI's comparatively faster runner rarely
hits, not a deterministic break. Nothing in this repository owns GDK's
import-time behavior, so this is recorded as a caveat for headless testing
on similarly slow/virtualized hardware — prefer `--no-x11` there when the
command does not need XWayland — rather than something fixed here.

**Typed input needs the `input` group, exactly as `pyguitest doctor` already
says.** This user account was not a member of it, so `ydotool`
(`type_text()`'s only available mechanism here — no `ydotoold`, no writable
`/dev/uinput`) failed with a clear, specific error rather than hanging or
misbehaving: `doctor`'s existing diagnostic was correct and sufficient,
nothing new to fix.

**One environment-specific footgun, not a pyguitest bug**: Ubuntu 24.04 does
not install `gedit` — it ships `gnome-text-editor` instead, whose window
title is `"... - Text Editor"`, not `"... - gnome-text-editor"`. Any script
that (like `examples/06_a_real_test.py`) reuses its launch command as the
`wait_for_window` title match — a fine assumption for `gedit`, where the
literal string appears in the title — needs a different string on a desktop
whose editor is `gnome-text-editor`; `wait_for_window` itself matched
correctly once given text the title actually contains.

## Run live on sway (wlroots), headless — and on a genuinely pure Wayland session

**2026-09-22, `examples/_sway_validate.py` under
`scripts/headless-sway-session.sh`, 7/7 — three times, on three separate
compositor instances.** This closes the oldest entry in
"Not run live": the wlroots-family IPC backends had been carried there since
that section was written, their tests replaying recorded output and stand-ins
against no compositor at all. sway 1.12 on `WLR_BACKENDS=headless` needs no
GPU and no seat, so the run is unattended and the developer's own session is
untouched — which is why sway was the one to close first.

The seven are the seven the script asserts and exits non-zero without: the
window **moved** where it was told, **resized** to what it was told, **became
active**, went **hidden** on minimize and **visible** again on restore,
answered **`window_at()`** with itself, and produced the **`close` event**
when it was killed. Connecting, listing and the `new` event are how the run
finds the window it then drives, not among the seven.

`SwayBackend` was forced rather than composited, so every answer below is
sway's own IPC (`ipc.py`'s `SwaySocket`) and not another member covering for
it. It declared `SCREEN_INFO`, `WINDOW_ACTIVATE`, `WINDOW_AT_POINT`,
`WINDOW_EVENTS`, `WINDOW_GEOMETRY`, `WINDOW_LIST`, `WINDOW_MINIMIZE`,
`WINDOW_PID`, `WINDOW_PLACEMENT`, `WINDOW_RESIZE` and `WINDOW_STATE`, and
delivered all of them against a real `gnome-text-editor` spawned onto that
compositor:

- **`window_events()` fired `new` for the spawned window and `close` for it
  being killed**, both carrying the app id and the pid — the two events a
  caller synchronises on, over a real event subscription rather than a replay.
  The `new` is how the run picks its own window out of the others; the `close`
  is the one of the two that is asserted.
- **`move_window(200, 150)` and `resize_window(640, 480)` were each read back
  at exactly the value asked for.** Worth stating plainly next to the GNOME
  XWayland caveat below, where the same readback is the thing that cannot be
  trusted: on sway it is exact.
- **`activate_window()` made it the `active_window()`**, and **`window_at()`
  over its own corner returned the same window**.
- **`minimize_window()` round-tripped through sway's scratchpad** — not
  viewable after, viewable again after restore. wlroots has no minimize state
  as such, so this is the scratchpad standing in for one; the observable
  contract (`is_window_viewable` goes false and comes back) is what was
  checked, which is what a caller actually depends on.

**And the other half of the element-geometry caveat below, which no GNOME or
KDE session can show.** Those desktops run XWayland and so classify as
`XWAYLAND`, where AT-SPI screen coordinates are trusted — the caveat is that
they are trusted for native Wayland clients too, where they are wrong. sway
with no XWayland is the only session here that classifies as
`SessionType.WAYLAND`, and there the guard does exactly what it is written to
do: `_screen_coords_trustworthy` is `False`, the composite
(`sway+atspi+uinput+capture:grim+clipboard:wl-copy+imagesearch:compare`) does
**not** offer `ELEMENT_GEOMETRY` while still offering `ELEMENT_TREE`, and
`extents()` refuses with a typed `CapabilityUnsupported` naming the reason
rather than answering. So the guard is correct and the caveat is precisely
about *when it fires*, not about what it does. (0.21.0 added the
per-application half that fires on those desktops; see the caveat.)

**What this run does not cover.** Hyprland and niri, which speak variants of
the same IPC shape and stay in "Not run live" — neither is installed on this
machine. (Both have since been run: Hyprland on Omarchy 2026-10-13, niri on
KaOS 2026-10-14; see below.) Input on sway beyond the in-process uinput the
composite selected.
And recording: pyguitest-recorder needs XRecord, so a sway session with no
XWayland is one it cannot record at all, by the same platform property
described in that project's `architecture.md`.

## Run live on Xfce (xfwm4) — a real X11 session under a non-Mutter WM

Answers roadmap item 15. The same Ubuntu 24.04 VM as the section above,
switched from GNOME to Xfce: `lightdm` → `xfce4-session` → `xfwm4` on a real
`Xorg :0`, `XDG_SESSION_TYPE=x11`, no Wayland compositor anywhere, so
`pyguitest doctor` reports `session x11 / compositor none`. That last part is
the whole point of this run, and nothing else in this file has it: every
other desktop here has a *compositor-specific* window backend (the GNOME
Shell extension, kdotool, swaymsg) that outranks everything else and serves
the whole window family from one place. Xfce has none, which is what made
plain registration priority visible as the load-bearing thing it had
quietly become.

**The real bug this found: window control was unusable, and failed below the
level anything here could report.** A `Window` is backend-private, so the
member answering `windows()` also has to be able to answer
`move_window`/`resize_window`/`minimize_window` for that same `Window`.
AT-SPI lists windows and outranks `X11Backend` (90 vs 40), but cannot place
one — and with no compositor backend present to outrank both, `windows()`
handed out AT-SPI frame references while `WINDOW_PLACEMENT` had only
`X11Backend` to dispatch to. `move_window` then crashed inside python-xlib's
own struct packing (`struct.error: required argument is not an integer`),
not as a typed error this package could catch. This is the same hazard
`_issuer`/`_owner` already guard for `capture()`/`_geometry_of` — the
invariant `X11Backend`'s own capabilities docstring states, "only ever
receives windows it issued itself" — but the generated dispatch for the rest
of the window family never got the same protection, because on every desktop
tested before this one it held by construction. Fixed by preferring a member
that can place windows for the four capabilities both kinds offer
(`WINDOW_LIST`, `WINDOW_STATE`, `WINDOW_GEOMETRY`, `WINDOW_ACTIVATE`), with
plain priority as the fallback when nothing can place windows at all. GNOME,
KDE and sway are provably unaffected: their own backends already outrank
AT-SPI and offer placement.

**A second, smaller finding, in `doctor` rather than in a backend.** The
input-injection hint fired only when *no* input tool was present, so a
`ydotool` that was installed but could not open `/dev/uinput` counted as
"nothing to suggest" — while `xdotool`, which on X11 needs neither uinput nor
any permission setup, went unmentioned. Fixed to ask whether the tool that
suits *this session* is present. Worth knowing alongside it: on stock Ubuntu
24.04 `/dev/uinput` is `root:root 0600` with no udev rule shipped by either
`ydotool` or `python3-evdev`, so joining the `input` group changes nothing on
its own — `doctor` already documents that trap in full, and it is why
`xdotool` is the better answer on X11 rather than a workaround.

**Everything else passed, live, against a real `xfwm4` desktop** — one
`gnome-text-editor` driven end to end through the composed
`atspi+input:xdotool+capture+imagesearch+x11` session: the window found and
activated; `type_text()` reaching the document and read back through AT-SPI
(the first keymap-safe typed-input path validated in this file that needed no
uinput access at all); `move_window`+`resize_window` settling at exactly
`(50, 60, 700, 500)`; `window_at()` hitting it; minimize and restore changing
viewability both ways; a real whole-screen capture written to a PNG — the
capability a real X11 session has and XWayland does not; and all three tier-6
queries answering (`pointer_position`, `is_button_pressed`, `is_key_pressed`).

## Run live on a real X11 session

- Whole-screen capture — the one capability a real X11 session has that
  XWayland does not.
- Window control: move, resize, minimize, lower, retitle, hit-test,
  geometry and viewability.
- The tier-6 query capabilities: reading the pointer position, and the
  keyboard and button state. (`is_window_cursor` was validated separately,
  under XWayland on KDE/KWin — see the themed-cursor limitation above.)

Every python-xlib call the X11 backend makes has also been checked against
the installed library — names, signatures and return shapes.

**A driven copy did not race a following clipboard read** (2026-12-18,
FreeBSD 15.1 / Xfce / X11 + xclip + Qt 6, driving the torture-test fixture).
This addresses a design question rather than a bug: `assert_clipboard` reads
once and judges, and whether that races a *driven* copy had never been
measured. A copy is performed by the application when it processes the keys
or the action sent to it, so a read issued straight afterwards could in
principle answer with the previous owner's content. It did not, across five
observations: copying from a text field through the fixture's Edit menu
actions gave the copied text on the **first** read in four of four rounds,
28–30 ms after the copy was issued, and through `^(a)`/`^(c)` chords
likewise on the first read, at 115 ms.

**What that does and does not establish.** Five observations that did not
reproduce the race, which is why no `expect_clipboard` was added — recorded
with these numbers in `tests/test_api_docs.py`'s `TWIN_DECISIONS`. It is
**not** a guarantee that no window exists. An earlier draft of this section
argued one from the read latency — that a read costing tens of milliseconds
covers more than any poll could — and that argument does not hold: how long
a read takes says nothing about when the application finishes setting the
selection, so an application slower to process the copy would have been
caught by exactly these reads rather than excluded by them. **Measured on
this stack only** — the portal clipboard on Wayland, and the Windows and
macOS paths, are not covered, and a copy made by another application rather
than driven from a test is a different question. A stale first read
anywhere reopens this.

## Run live on a private X server (Xvfb) against GTK4

Fedora 45, at-spi2-core 2.61.1, gtk4 4.23.3, gnome-calculator 51~beta, on a
throwaway Xvfb with an accessibility bus of its own. Two findings, both of
which changed code.

**The role name for a push button has moved, and `button()` was matching
nothing.** at-spi2 renamed `ATSPI_ROLE_PUSH_BUTTON` to `ATSPI_ROLE_BUTTON`,
keeping the integer and the old symbol as an alias; the name string follows
the new nick:

```
Atspi.Role.PUSH_BUTTON     == 43                     # integer unchanged
Atspi.Role(43).value_name  == 'ATSPI_ROLE_BUTTON'    # renamed
Atspi.role_get_name(43)    == 'button'               # so the string moved
```

gnome-calculator publishes enum 43 for all thirty of its buttons, so it is
behaving correctly; `gui.button("C")` raised `ElementNotFound` for every one
while `gui.element(role="button", name="C")` found them. Since at-spi2
produces the string from the enum, this is version-dependent and
toolkit-independent — not a GTK4 or application quirk. Role lookups accept
both spellings now. **Confirmed fixed against the same live application.**

**Hit-testing cannot find a widget on GTK4, because extents carry no
position.** Every element reports `(0, 0, width, height)` — `'C'`, `'↑n'` and
`'7'` all `(0, 0, 64, 44)`. `element_at` therefore descends to the `frame` and
stops, for essentially every point: measured across three unrelated
applications, gnome-calculator 48/49 sampled points, baobab 42/49,
gnome-text-editor 48/49. The accessible tree itself is complete (108 nodes
for the calculator), so this is a Component-interface gap rather than a
missing bridge. `ELEMENT_GEOMETRY` is accurate about sizes and useless for
positions here, and nothing above it can recover what was never published.
*Since 0.21.0 that last sentence is no longer true*: the same nodes answer
real positions in AT-SPI's WINDOW coordinate type, relative to their own
toplevel, and the backend reads that for an application whose frame
answers `(0, 0)` in both types and adds the window's position from the
`x11` sibling — see "Known caveat: element geometry on native Wayland
clients" below, which records the measurements.

**Per-widget focus, by contrast, works on a bare X server.**
`focus_tracking_works()` returns true and Tab walks real widgets — `text ''`
→ `button 'Backspace'` → `button 'C'` → `toggle button '↑n'`. The finding
recorded above for GNOME Shell 50.4, that only the shell's own toplevel
carries FOCUSED, is a property of the *shell* rather than of the toolkits:
with no shell running, applications publish it properly. **Read again after
2026-09-21 this is the clue that was already here**: the toolkits publish
focus on GNOME too, and what the shell actually does is publish it *as well*,
on its own toplevel, where a root-first walk finds it first. See "Run live on
GNOME Shell 51.rc" above. Not established:
whether a click moves focus to the clicked widget — the test was invalidated
by the extents finding, since every button reported the same rectangle.

## Run live on Windows 11 (build 26200)

The first run of any of this on Windows — 2026-09-18, Python 3.13.5, over
SSH. **The whole suite passes there: 1437 passed, 65 skipped, 25171
subtests.** That is the machine-free half confirming itself on the platform
it describes rather than on Linux: every module imports, nothing Linux-only
leaks into an import path, and the Linux-only guards skip loudly (65 of them)
instead of silently reporting support.

What the session probes answered, live:

| Probe | Answer | Confirms |
| --- | --- | --- |
| `_classify()` | `win32` | the platform branch, taken before any variable is read |
| `_compositor()` | `dwm` | the one-member branch |
| `_windows_version()` | build `26200`, `ProductName` = `"Windows 10 Pro"` | **the registry quirk is real** — this machine is Windows 11 and the registry says 10 |
| `_dpi_awareness()` | `per-monitor` | the opaque-handle finding: the raw context came back as `18` and matched only through `AreDpiAwarenessContextsEqual` |
| `_interactive_window_station()` | `False` | correctly detected; SSH is not on WinSta0 |
| `_elevated()` | `True` | `_integrity_rid`'s SID offsets and the token calls around them |
| `has_comtypes` | `True` | the `windows` extra resolves and imports |

The window-station note fired and `windows()` returned an empty list — which
is the design working, not a gap: an SSH session has no desktop to enumerate.

**Three things turned out not to need a desktop at all**, and all three now
have live answers:

- **`wait_for_process`'s whole mechanism.** `CreateToolhelp32Snapshot` listed
  206 processes with no handle opened, including `System`, `csrss.exe`,
  `winlogon.exe`, `services.exe` and `lsass.exe` — confirming the claim that
  motivated choosing Toolhelp over opening each process. `szExeFile` came back
  as a plain filename in every one of the 206 (**zero** contained a path
  separator), which is what the documented capability cut assumes.
  `PROCESSENTRY32W` was accepted at `sizeof` **568**, the same number ctypes
  computes for it on Linux — so the `dwSize` the API *validates* is right, and
  the Linux-side layout assertion is testing the real thing.
- **`GetProcessTimes`.** Answered `(0.125, 1e-07)` for this process: the
  100-nanosecond resolution `wait_for_idle`'s coarseness guard never has
  anything to say about. A pid that does not exist answered `None`, through
  `_last_error()` correctly reading **87** (`ERROR_INVALID_PARAMETER`) rather
  than mistaking it for access denied.
- **UI Automation itself.** `available()`, `_connection()`,
  `GetRootElement()` (`Element('panel', 'Desktop 1')`, rect `(0, 0, 1024,
  768)`), `CreatePropertyCondition`, `ControlViewCondition` and
  `ElementFromPoint` all answer. Searches execute and correctly return
  nothing, since this station has no windows.

Two findings came out of that last one:

- **comtypes binds the attribute form.** `CurrentName` exists on the generated
  class and `get_CurrentName` does not — so `_current`'s method branch is dead
  code against this comtypes. It is kept, because nothing documents the
  binding as stable, but the open question is now answered.
- **A NULL COM pointer is not `None`** — the bug a fake could not have shown.
  See the CHANGELOG entry; `_parent` at the root returned an element wrapping
  address zero where the contract promised None.

**Still not confirmed, and why:** what is left all needs the *interactive
desktop* this run did not have — a console or RDP session. That is `windows()`
against real windows, `SendInput` delivery, `capture()`,
`pointer_position()`, the clipboard, `WINDOW_EVENTS`, and — for `uia` — a
search that finds a real control, an action that drives one, and a read of
one's text. The list under "Not run live" is scoped to exactly those, plus
the one `wait_for_process` branch that needs an unelevated session.

## Run live on Windows 11 (build 26200), interactive desktop

2026-09-19, the console session itself (`query session` shows `>console
<user> Active`, not an SSH login) — the exact gap the previous section left
open. Driven against two targets: a hand-rolled native Win32 window
(`EDIT`/`BUTTON`/`STATIC`/`SysTabControl32`/`COMBOBOX` children, a real menu
bar) built for this purpose the same way the X11 validation scripts build a
throwaway probe window, and Notepad for a real packaged application.

- **`windows()` against real windows, and the `EnumWindows` filter.** Listed
  3 real windows correctly (two Windows Terminal toplevels sharing one pid,
  one VS Code) out of 8 raw `EnumWindows` hits on this desktop, cross-checked
  independently with a bare `EnumWindows` call and `Get-Process`. The 5
  dropped were exactly the ones the filter's own docstring says to drop:
  two DWM-cloaked "Realtek Audio Console" ghost windows, two cloaked
  "Settings" ghost windows (both confirmed cloaked via `DwmGetWindowAttribute`
  independently of pyguitest), and `Program Manager`, the desktop shell.
  Nothing a user could see or click was missing, and nothing cloaked leaked
  through.
- **`SendInput` delivers a coordinate-accurate click.** `move_mouse(x, y)`
  followed immediately by `pointer_position()` read back the exact commanded
  point, `(855, 543) -> (855, 543)`, 0px off.
- **`KEYEVENTF_UNICODE` reaches a real edit control.** `type_text("Hello
  UIA")` into a live Win32 `EDIT` child, read back afterward through
  `uia`'s own `Element.text` (`ValuePattern`) rather than a raw
  `GetWindowText` — see the caveat below on why that distinction mattered —
  came back exactly `"Hello UIA"`.
- **`click()` through Invoke reaches a real control.** `gui.button("Click
  Me").click()` on the probe window's real `BUTTON` child updated a sibling
  `STATIC` label from "not clicked" to "clicked 1", confirmed both through
  the accessible tree and independently through `GetWindowText` on the
  label's own `HWND`.
- **`activate_window()`/`active_window()` round-trip.** Activating the probe
  window and reading `active_window()` back returned the same window,
  confirming `SetForegroundWindow`'s effect is read back rather than assumed.
- **The GDI capture is the right way up and not colour-swapped.** A
  `capture(window=...)` of the probe window, viewed directly, showed the
  menu bar, tab control and edit box exactly as drawn — not flipped, not
  channel-swapped. (Two other Windows 11 quirks turned up on the same
  screenshot and are recorded below as *not* pyguitest bugs.)
- **The clipboard round-trips through `GlobalAlloc`/`GlobalLock`/
  `GlobalSize`.** `set_clipboard("...")` / `get_clipboard()` matched exactly,
  twice, with different strings.
- **`WINDOW_EVENTS` fires `new`, `close`, and `focus`.** Spawning the probe
  window while listening produced a `new` event naming it, terminating it
  produced `close`, and an unrelated window gaining focus during the same
  listen produced `focus` — all three `SetWinEventHook` ranges the module
  registers, exercised in one run.
- **`uia` element search finds real controls beyond a plain button.** A
  `SysTabControl32` (`page tab list` / `page tab` roles), a `COMBOBOX`
  (`combo box`), a checkbox (`check box`), and a real menu bar (`menu bar` /
  `menu item`, rather than only DWM's own `System` menu) all enumerated
  correctly through `gui.elements()` against a hand-built window using
  nothing but stock `comctl32`/`user32` controls.
- **`is_key_pressed()` and `is_window_cursor()` answer without error** against
  a real desktop — `is_key_pressed("Shift_L")` correctly read `False` while
  idle; `is_window_cursor()` raised its own documented `ValueError` for a
  shape name (`"arrow"`) this backend does not carry a Windows counterpart
  for, which is the refusal the code is written to give, not a crash.

**Two real, live-only findings that are not pyguitest bugs, recorded because
they cost real debugging time before being ruled out:**

- **A window's title can read back transiently wrong immediately after a
  burst of injected typing, then self-correct within seconds.** Typing
  `"Hello from pyguitest on Windows!"` into Notepad, `wait_for_window`'s
  title read back `"...pyguitest nn Windows!..."` — `on` corrupted to `nn`.
  Confirmed *not* a pyguitest bug: an independent, bare `GetWindowTextW`
  call from a completely separate process read back the identical corrupted
  string at the same moment, and the same window's title read correctly
  moments later from a fresh query. This is Windows 11 Notepad's own
  title-from-content computation catching a transitional state, not a read
  bug on pyguitest's side — `_title()` (`win32.py`) is a textbook
  `GetWindowTextLengthW` + `GetWindowTextW` pair with nothing to fix.
- **Modern single-instance Windows apps break `Application`'s process-
  lifecycle model.** `start_app(["notepad.exe"])` a second time, while an
  instance was already open, spawned a *new* launcher process that hands off
  to the existing packaged app and exits almost immediately — so
  `Application.stop()`, which calls `TerminateProcess` on the object
  `start_app` returned, terminates a process that was never the one holding
  the window. The real Notepad window (a different pid) survived `stop()`
  entirely. Confirmed by pid: `Application.pid` named the short-lived
  launcher; `GetWindowThreadProcessId` on the actual window named a
  different, longer-lived pid throughout. Not a bug in `Application` — it is
  exactly the documented contract, a thin wrapper over the `subprocess.Popen`
  it was given — but a real trap for a script that assumes one launched
  command owns one window's lifetime on Windows 11, worth its own line in
  troubleshooting.md for anyone hitting it. Notepad, Calculator, and several
  other Windows 11 inbox apps share this packaged, single-instance model;
  a hand-rolled Win32 window (as used for the checks above) does not, which
  is part of why the live checks above prefer one.

## Run live on Windows 11 (build 26200): push buttons, tree views and the rest of the control set

2026-09-20, the same console session, unelevated, one monitor at 125% DPI, US
layout. A hand-rolled native window with a `SysTreeView32` added to the earlier
probe (a fourth tab: `Root` > `Fruit` > `Apple`, `Banana`, and `Veg` >
`Carrot`, `Fruit` collapsed to begin with), driven with `uia` and read back
through raw Win32 calls (`WM_GETTEXT`, `BM_GETCHECK`, `CB_GETCURSEL`,
`TCM_GETCURSEL`, `IsIconic`) rather than through pyguitest's own answer.

**Checked mechanically, no desktop needed.** All sixteen property and pattern
ids `uia.py` declares, and all nine pattern interfaces it names, equal the SDK's
own constants in the type library `comtypes` generates from
`UIAutomationCore.dll`; and `_UIA_ROLES` covers exactly the 41 control types
`50000`-`50040` the SDK defines, none missing and none extra, each on the right
name. This closes the "not confirmed exhaustively" item below.

**Push buttons.** Found by role and name with `invoke` offered; `click()`
through Invoke and `do_action("click")` (the at-spi spelling) each updated the
application's own label; a real pointer click at the centre of `extents()`
did the same; `element_at()` on that point returned the button. A **disabled**
button was found with `enabled=False`, and `click()` on it raised
`CapabilityUnsupported` with the label unchanged -- the loud refusal
`Element.click`'s docstring promises, not a click reported as successful.

**Tree views.** The tree is `tree` and its nodes `tree item`. A collapsed
node's children are not in the tree until it is expanded: `Apple` and `Banana`
appeared after `do_action("expand")` and went again after `"collapse"`.
`select()` on `Veg` selected it (`selected` went `False` to `True`, and the
application's own selection-changed handler fired); a real pointer click on
`Root` selected it and deselected `Veg`; a double click on `Fruit` expanded it;
`element_at()` over a node returned that node, not the whole tree. Two
things worth knowing. The tree's accessible *name* was the text of the `STATIC`
control before it in tab order (`"clicked 3"`), because Windows names an
unlabelled Win32 control after its preceding label -- so find a Win32 tree by
role, not by name. And `find_elements(role="tree item")` with no `within=`
searches the whole desktop, so it returned Explorer's and VS Code's tree items
too; scope it with `within=gui.window_element(title)`.

**The rest of the control set, now through their patterns.** `set_text()`
through the Value pattern on an edit box, with `"héllo wörld 😀"` (a character
outside the BMP), read back by `WM_GETTEXT` exactly. `do_action("toggle")`
through the Toggle pattern on a real check box went `BM_GETCHECK` 0 to 1 to 0
and `checked` followed. `choose("Gamma")` on a combo box left `CB_GETCURSEL` at
2; a list-view row selected through `select()`; a tab item selected through
`select()` and `TCM_GETCURSEL` agreed.

**Windows and process.** `minimize_window(window)` and `(window, False)` were
each read back through `IsIconic`, and a minimized window stayed in `windows()`.
`is_key_pressed` answered `True` for a held Shift, Control and **Alt** and
`False` after each release -- the held-Alt case is the one the earlier
`VK_FINAL` transcription error would have answered `False` for.
`wait_for_idle` on `csrss.exe`, `winlogon.exe` and `services.exe` raised the
"access denied opening its process handle" error rather than reading them as
gone, so the `ERROR_ACCESS_DENIED` branch is reached, unelevated, on real
protected processes.

**One real bug, found and fixed: `activate_window` failed whenever another
process held the foreground.** `SetForegroundWindow` is refused unless this
process has just had input of its own, so activating a background window -- the
ordinary thing a two-window test does -- raised `did not become the foreground
window`. Reproduced on demand (a second window brought to the front by a click,
six seconds' wait, then the call) and four remedies tried from that state: plain
`SetForegroundWindow` and `AttachThreadInput` to the foreground thread were
refused; a synthetic Alt tap and a `SendInput` mouse move of zero distance both
worked. The backend now retries once after the zero move, which shifts nothing
and, unlike the Alt tap, opens no menu. Covered by tests against a fake
`user32` that models the lock, and **since re-run against the real one** — see
the dedicated section below, 3/3 on 2026-09-22, where a plain
`SetForegroundWindow` is refused one second before the same call through
`activate_window` takes the foreground.

**Still open from this run:** the `windows()` bottom-to-top claim, which the
above failure stopped short of; a scroll past `_MAX_WHEEL_STEPS`; the
`WINDOW_EVENTS` flood and cloaked-window cases; multi-monitor coordinates. A
purpose-built window is not an application, so none of this says how a
Chromium, Electron or WPF application will look.

## Run live on Windows 11 (build 26200): a slow desktop, and the dialog nothing could find

2026-09-22, the same console session, against a probe window built to be
*slow* — a confirmation dialog that opens a beat after the click asking for
it, rather than within the same message it was asked in. That delay is the
ordinary shape of a real application and the shape the earlier probe windows
did not have, since theirs came up inside the click that created them.

**It found a bug that made owned dialogs structurally unreachable, and then
confirmed the repair against the same dialog:**

- `wait_for_window("Slow Dialog")` returned `None` until it timed out, on a
  dialog that was on screen and clickable the whole time. Not a race with the
  delay: a `.*` search did not contain it either, so no amount of waiting
  would have produced it.
- `FindWindowW` answered with the dialog's handle immediately, from the same
  process at the same moment — which is what separated "pyguitest cannot see
  it" from "it is not there yet". The probe had to fall back to driving it by
  that handle to finish at all.
- The cause was in `_is_listable`, not in the waiting: the filter had copied
  Alt-Tab's rule and dropped every window with an owner. Alt-Tab hides an
  owned window because it travels with its owner; a test waiting for a
  Find/Replace, About or confirmation dialog means exactly that window, and
  `CreateWindowExW`'s `hWndParent` is how nearly every one of them is made.
  The filter now keeps owned windows and drops only what it can name a reason
  for: invisible, `WS_EX_TOOLWINDOW` without `WS_EX_APPWINDOW`, DWM-cloaked.
- **The fixed filter was then run against that same dialog on that same
  desktop**, which is what makes this a closed claim rather than a bug report
  with a patch attached: `wait_for_window("Slow Dialog")` matched the window
  it had timed out on, with no fallback to `FindWindowW` needed to finish.
  A live machine confirmed the cause *and* the repair, which is the pair this
  file exists to distinguish.

The repair is pinned by tests as well as by that run — three that asserted the
old rule were rewritten, and two that had used an owned window as a convenient
unlistable example now use a tool window, so the owned/tool-window distinction
is asserted directly rather than implied.

**What this run did not settle.** `activate_window`'s retry, which was the
same shape one step back — its cause reproduced live, its fix only ever run
against the fake. The section below closes that one too.

## Run live on Windows 11 (build 26200): activate_window's retry, against the real foreground lock

**2026-09-22, 3/3, and the first Windows run driven end to end from the Linux
workstation.** This closes the last claim the Windows list carried. The fix —
one retry after a `SendInput` mouse move of zero distance — had its *cause*
reproduced live on 2026-09-20, but the repair itself had only ever run against
the fake `user32` that models the lock.

**How it was driven, since it cannot be driven the obvious way.** An SSH login
is not on the interactive window station, which the 2026-09-18 run measured
here: `is_interactive_desktop` is `False` and `windows()` lists nothing, so the
one thing this test needs — a real foreground to be refused — does not exist
over SSH. The probe is therefore pushed into the logged-in console session by
Task Scheduler with `/it` ("run only when user is logged on"), the mechanism
docs/troubleshooting.md already names for this, and its output read back over
SSH afterwards. Nothing about the test is remote; only the trigger is.

**Three attempts were inconclusive before one was valid, and each failure is
the useful part**, because each is a way of *appearing* to test a foreground
lock while testing nothing:

- **Two visible windows are not a foreground contest.** Creating a window does
  not arm the lock, and whichever window came up last simply held the
  foreground — so the activation target already had what it was supposed to be
  taking, and the probe said so rather than passing. Reversing the spawn order
  changed nothing: the target won either way.
- **The probe clicking the blocker into front invalidates the control.** With
  the click injected from the probe's own process, a plain `SetForegroundWindow`
  was *accepted* — `SendInput` confers exactly the entitlement the retry
  manufactures, so the fix was arriving by the back door and the control could
  no longer fail. The click has to come from a third process (`click_at.py`)
  for the probe to be in the state a real test script is in: one that has
  injected nothing yet.
- **The machine's own numbers say the lock is real.** `SPI_GETFOREGROUNDLOCKTIMEOUT`
  reads **2147483647 ms** here, so the entitlement never expires on its own and
  waiting cannot substitute for the retry.

With the setup honest, the result is unambiguous, three runs out of three:

| | |
| --- | --- |
| setup | a third process clicks the blocker; foreground is `ProbeBlocker` |
| control | `SetForegroundWindow(target)` from the probe returns **0**, foreground unchanged |
| test | `gui.activate_window(target)` raises nothing, foreground becomes `ProbeTarget` |
| readback | `GetWindowTextW(GetForegroundWindow())` independently answers `'ProbeTarget'` |

The control is what makes the test mean anything: the same handle, from the
same process, one second earlier, was refused. What changed between the two
calls is the zero-distance move.

**`pyguitest debug` was run on the same box in the same session**, which is the
first time its Windows rendering has run anywhere but against a constructed
`Environment`: the report listed the `image` tools alone and named the other
four groups Linux and BSD only, collapsed the eight unset X11/Wayland variables
to one line, and printed `elements     UI Automation, through comtypes` in
place of the three accessibility lines — one of which used to say "AT-SPI is
attempted anyway" on a platform that attempts nothing of the sort. It also
reported `is_interactive_desktop False` with the note that no prompt or error
will say so, which is correct for the SSH session it ran in.

## Run live on Windows 11 (build 26200): `WINDOW_CAPTURE` through `PrintWindow`

2026-09-27, the console session itself — and the first run of the per-window
capture anywhere, since the capability was not declared on this platform
before. `screenshot(window=...)` on Windows had always been a crop out of a
screen shot, and the run that confirmed *that* route's arithmetic (above,
under the first interactive desktop) was this one's predecessor.

The setup is two plain Win32 windows created by a **separate process**: a
magenta probe and a larger green occluder over it, the occluder created last so
that it is on top. Separate on purpose — a `PrintWindow` of a window this
process owned would prove less than the cross-process case a test script
meets. The pointer was never moved and nothing was clicked; both windows were
gone when the check exited.

What it established, in the order it would have broken:

| | |
| --- | --- |
| the rectangle | `geometry()` answered `(75, 75) 400x300` for a probe that asked for `(60, 60) 320x240` from a process that is not DPI-aware — Windows scaled it by 125% — and the PNG was 400x300, the physical rectangle exactly |
| unoccluded | the centre pixel of that PNG was `(255, 0, 255)`, the colour the probe paints |
| occluded | `window_at(275, 225)` named the **occluder**, so it really was on top; the window capture still answered `(255, 0, 255)` |
| the control | the same rectangle captured as a `region` answered `(0, 255, 0)` — green, the occluder. That is the route `WINDOW_CAPTURE` replaces, and this is the measurement that says the replacement is not cosmetic |
| the occluder itself | its own capture answered `(0, 255, 0)`, so the magenta above was not a screenshot taken before the occluder appeared |
| the flag | `PrintWindow(..., 0)` and `PrintWindow(..., PW_RENDERFULLCONTENT)` on a plain GDI window both draw (43,200 of 43,200 pixels non-black with `0`, 39,904 with the flag). On **Calculator**, whose client area is DirectComposition's: `0` returned **no** non-black pixels at all and `PW_RENDERFULLCONTENT` returned **101,655**, mean brightness 244.6 of a 418x675 window. The flag is load-bearing rather than decoration |
| a minimized window | `PrintWindow` there does not fail — it **succeeds** and returns 249x43, mean brightness 213: the parked window's frame instead of its contents. Which is why the backend refuses a minimized window instead of answering |
| the invisible border | `GetWindowRect` is 9px wider than `DWMWA_EXTENDED_FRAME_BOUNDS` on the left, right and bottom (0 on top), and the leftmost 8 columns of the image are black. Documented rather than corrected: the image is the rectangle `geometry()` reports, so that a caller who measures a window and then screenshots it gets that size back |

**A bug only a live run could have found, and the fake that could not have.**
The first run raised `GetDIBits returned 0 of 300 scanlines` — the per-window
route had drawn correctly and then read its pixels back from a bitmap that had
already been deleted. The DC and bitmap lifetime had just been moved into one
shared helper, and that helper deleted both on the way out of its `with` block,
which is *before* the caller's read; `GetDIBits`' documented precondition is
the opposite order. The screen path read its pixels the same way, from the same
helper, so it had the same defect by construction — nothing else could have
shown it, because the whole test suite was green: the fake's `GetDIBits` kept
answering after `DeleteObject`. The fix leaves both objects alive for the read
and deletes them in the caller's `finally`; the fake now ends an object's life
when Windows does, so two tests assert the read happens first and a scratch
test that puts the deletion back fails with the live message
(`GetDIBits returned 0 of 2 scanlines`).

**One trap avoided, recorded because it looked exactly like a backend bug.** The
probe's first version painted its client area with `GetDC(hwnd)` from inside
`WM_PRINTCLIENT` — drawing into its own window DC instead of the DC
`PrintWindow` hands it — which would have produced a black image and a
"the capture is empty" conclusion about code that was working. A live check's
probe is part of the measurement.

`docs/api.md`'s capability table gained `Win32Backend` on the `WINDOW_CAPTURE`
row as a result, generated from the backend's own `capabilities`.

## The drag-release and region-rounding fixes, run everywhere (2026-10-19)

Two fixes from the same review — `drag()` releasing its button even when the
glide between press and release raises, and `check_region()` covering
fractional regions (floor the origin, ceil the far edge) instead of silently
truncating them — validated live in one day across ten environments. The
same four checks everywhere: a fractional region `(10.5, 20.5, 100, 50)`
must come back as a 101×51 image, an integer region unchanged, a drag must
land, and a drag whose glide is killed mid-flight must propagate the
original error while the OS's own idea of the button state reads *released*.

**The release, against ground truth.** The point of the fix is what the
*server* believes after a failed drag, so the verification reads it back
from the OS, never from pyguitest: the X server's button mask via
`query_pointer` (clean on Xvfb, on Linux Mint's real Xorg, and on
GhostBSD's), `GetAsyncKeyState` on Windows (clean on Windows 10 22H2 and
Windows 11 26200, run in the interactive session through a Scheduled Task),
and `CGEventSourceButtonState` on macOS 26.7. On the Wayland sessions
(GNOME 51, COSMIC, Fedora 44 KDE) there is no equivalent readback, so those
runs verify propagation of the original error and a clean drag afterwards —
on KDE through `eiinput` over libei, whose RemoteDesktop portal is opt-in
and prompts for consent on first use (a human clicked Allow on the box).

**The region policy, through real pipelines.** The covered geometry was
watched reach eight real capture stacks: ImageMagick `import` on X11, `grim`
on a headless sway (the `-g 10,20 101x51` argument is the policy, visible in
the tool's own command line), the capture-then-crop fallback through a real
ImageMagick crop, COSMIC's own path, `win32` GDI capture on both Windows,
`screencapture -R` on macOS, and `spectacle` on Fedora 44 KDE / Plasma 6
native Wayland. GNOME Wayland's region capture is portal-only and the
Screenshot portal on the box tried did **not** remember consent — the
request sat the full 60s in `PortalTimeout` behind a dialog — so that one
path remains consent-gated rather than verified.

**The covering overhang, fitted across every bounds-aware backend
(2026-10-19 review follow-up).** A review of the region change found that
covering a fractional region outward can legitimately land one pixel past a
screen edge — and that only the capture-then-crop tools absorbed that, while
X11 `GetImage` and COSMIC refused it outright (turning the very HiDPI-edge
capture the covering serves into a hard failure, and as typed capability
errors they could permanently blacklist the backend inside a composite),
the Screenshot portal silently returned a smaller image, and Windows GDI
blitted past the virtual desktop into black pixels. One shared
`fit_region` now carries the policy — up to one pixel fitted back, anything
further refused with a `ValueError` (not a capability error) — through all
of them. Live afterwards: the X11 `GetImage` fit on Linux Mint's real Xorg
(edge-flush region captured, a 100px-off region refused as `ValueError`),
the COSMIC output fit on Pop!_OS, and the spectacle crop fit on Fedora 44
KDE all captured the edge-flush region correctly against the real
screenshot bounds, and the Windows GDI fit passed live on Windows 11's
interactive desktop — the edge-flush fractional region came back as 51x50
of real pixels rather than gaining a black column, a negative-fraction
origin fitted to the screen edge, and a 50px-off-screen region was refused
with the ValueError naming both rectangles. The portal crop fit shares the
consent gate above.

**A second monitor, for the first time anywhere (2026-10-20).** A second
virtual monitor on the Fedora 19 box made a 1600x600 extended desktop
(two 800x600 outputs side by side) — the first multi-monitor session any
of this has run against. On it, live: pointer moves and drags cross the
seam with exact readback, the release-on-mid-glide-death guarantee holds
with the death at monitor-2 coordinates (X button mask clean), a
full-desktop capture spans both outputs, and `move_window` plus geometry
readback place and find a window on the second monitor. One honest note:
`screens()` there answers with the single 1600x600 X screen rather than
two outputs — Xorg 1.14 predates RANDR 1.5's monitor objects, so
per-output enumeration on a server that old would need crtc walking; the
mixed-DPI and per-output half of the multi-monitor matrix still has no
live run behind it.

Two things the second monitor did close that the single-output history
could not. The **recorder** was run record→generate→replay across the same
extended desktop: a click and some typing against a gedit moved onto
monitor 2 (origin x=949) recorded clean, generated a window-relative script
with no absolute monitor-2 origin baked in, and replayed exit 0 with the
text landing on monitor 2 — so the recorder's coordinate handling is
correct for an action that is not on the primary monitor. And the
**per-output `screens()` enumeration** that Xorg 1.14 cannot give was
confirmed on a modern server the same day: on the maintainer's own GNOME
Shell / Wayland desktop with two virtual outputs, `screens()` returned two
distinct, correctly-named entries (`Virtual-1`, `Virtual-2`) rather than
one merged rectangle. Multi-monitor *region capture* was then run on that same two-output Wayland
desktop through `portalcapture` (one consent click): a region fully on the
second monitor came back at its exact size, and an edge-flush region whose
covered far edge lands one pixel past the combined desktop was clamped to
the real width rather than refused or black-padded — the same `fit_region`
policy the single-monitor boxes proved, now on a 2720-wide canvas. Two
honest notes came out of it. The Screenshot portal returns the **bounding
box** of the outputs (here 2720x955, a 1920x955 monitor beside an 800x600
one), so a region in the L-shaped notch below the shorter monitor is inside
the image's bounds and passes the fit yet is backed by no monitor — a
property of bounding-box capture, not of the fit. And multi-monitor *input*
was not driven to a verdict here: the pointer read-back on this
XWayland-over-Wayland session is the stale one documented under "pointer and
key state reads look stale" (XWayland sees no pointer events while the
cursor is over native-Wayland content), so there is no trustworthy way to
confirm where an injected move landed without watching the screen — that
half is covered by the Fedora 19 X11 run above, which has a real
`query_pointer`. What was confirmed statically on this two-output layout is
the piece that actually could be multi-monitor-wrong: the uinput device's
absolute axes are declared for the whole-layout bounding box (2720x955 here,
from `displayconfig.layout_size()`'s `max(x+width)`), not the primary
monitor, so a `move_mouse` to a monitor-2 coordinate is in range rather than
clamped at the primary's right edge.

**Windows, two monitors, with trustworthy read-back (2026-10-20).** The one
platform where input verification does not depend on a cooperative
compositor: Windows 10 22H2 with a second monitor enabled (1024x768 each,
side by side, virtual desktop 2048x768). Run in the interactive session
through a Scheduled Task, every move confirmed by `GetCursorPos` and every
button by `GetAsyncKeyState` rather than by a read-back that might be stale.
`screens()` enumerated both (`\\.\DISPLAY1`, `\\.\DISPLAY2`) matching
`EnumDisplayMonitors`; the pointer reached the second monitor's centre
exactly; a drag crossed the seam and landed exactly; the mid-glide-death
release held with the death at second-monitor coordinates and the button
mask clean; a region capture on the second monitor came back at its exact
size; the edge-flush fit at the virtual desktop's right came back 51x50 of
real pixels; and a region 100px past the desktop was refused naming both
rectangles. That first run placed the two 1024x768 monitors side by side,
second on the right, so the virtual desktop was 2048x768 at origin (0,0). The
layout was then changed for the negative-origin case: the primary was set to
1920x955 and the (still 1024x768) second monitor dragged to its *left*, so
the virtual desktop became **2944x955** — 1920 + 1024 wide — at origin
**(-1024, 0)**, the shorter second monitor vertically offset within it
(`EnumDisplayMonitors` reported `(0,0,1920,955)` and `(-1024,182,0,950)`).
The suite was re-run against that — the one layout that produces a
**negative** virtual-screen coordinate, which X11 and Wayland never do
because they normalise the layout to (0,0). Every check
passed again at negative coordinates: the pointer reached (-512, 566)
confirmed by `GetCursorPos`, the drag and the release-on-death held there,
and — the case that until now had only ever been a unit test — a region
with a **negative fractional origin**, `(-1023.5, 192, 100, 60)`, captured
as 101x60. That is the exact branch the fix was written for: `int(-1023.5)`
truncates toward zero to -1023 and shifts the rectangle right, dropping its
leftmost column, where `math.floor(-1023.5)` is -1024 and covers the pixel
the caller named. It is now proven against a real negative coordinate
rather than a constructed one. The remaining untested axis anywhere is
mixed-DPI — one monitor scaled differently from another — which this same
Windows box could close through per-monitor scaling.

**Two platforms met for the first time.**

- *Windows 10 22H2 (build 19045)*: no Python on the box at all — python.org
  3.12.10 installed quietly over SSH (winget does not exist in an SSH
  session, and `Invoke-WebRequest` needs `$ProgressPreference` silenced or
  it dies reading a console that is not there). The changed test files pass,
  and the live interactive-session run came back green on the first try —
  `win32` composed, captured, dragged and released.
- *Fedora 19 (2013: GNOME 3.8, Xorg 1.14, glibc 2.17, system Python 3.3)*:
  the oldest system pyguitest has ever touched. The package cannot run on
  the system interpreter — `requires-python = ">=3.10"` is the honest floor
  — but a portable python-build-standalone CPython 3.12 runs unmodified on
  glibc 2.17, `pip install python-xlib` into it works (its OpenSSL is its
  own, so the distro's 1.0.1-era TLS never matters), and with that the x11
  backend composed against the 2013 server: both changed test files OK,
  drag landed, induced mid-glide death propagated, button mask clean.
  `pyguitest doctor` diagnosed the box correctly end to end — session x11,
  compositor mutter, XTest present, uinput unwritable with no `input` group
  to join, and per-gap install advice — thirteen years downhill from
  anything it was written against. Region capture stayed unverified there
  for want of ImageMagick (the crop fallback's one requirement), the same
  gap on the same day as Linux Mint 22 — both boxes' captures end at a
  missing `convert`, not at a pyguitest fault.

The sweep also recovered two box erosions worth naming because they imitate
code bugs: the macOS box's python.org 3.13 had lost its pyobjc frameworks
(reinstalling `pyguitest[macos]`'s two wheels fixed it), and input on macOS
is `opt_in` by design — a plain `connect()` composes no pointer there, which
is the doctor's first line of advice on that platform, not a regression.

## Not run live

- **What the live Windows runs left unverified.** The suite passes on
  Windows 11 build 26200, and the five runs recorded above — the SSH session,
  the first interactive desktop, the control-set pass, the slow-desktop probe
  and the foreground-lock probe — settled what each could reach, and the
  dated runs at the end of this file closed more. Everything struck through
  below has since been run against the real thing, including both repairs
  that were once here in the awkward state (cause confirmed live, fix only
  against a fake). What stays is what none of those runs reached: the
  questions a desktop-less SSH session cannot ask, and the ones no
  single-monitor, US-layout machine can answer at all. Every prototype and
  structure layout below is transcribed from Microsoft's documentation and
  driven by fakes, and a fake can only check that the code sends what it
  means to send; whether Windows *acts* on it is the half no fake reaches. In
  roughly the order it would break:

  **`win32`, the input and window half:**
  - `MOUSEEVENTF_ABSOLUTE | VIRTUALDESK` lands where the arithmetic says on a
    second monitor at a different DPI. (Coordinate accuracy on a single
    monitor is confirmed above; multi-monitor arithmetic still is not — this
    box has one screen.)
  - ~~**`windows()` really is bottom-to-top** once reversed — the ordering
    `Session.find_window` depends on. (The *set* `windows()` returns, and the
    cloaked/shell filtering, are confirmed live above; the *z-order claim
    specifically* is not, and is the one thing here a fake cannot settle
    because it is a claim about `EnumWindows` itself.)~~ **Closed 2026-09-27:**
    three plain native toplevels (`ZOrderProbeA`/`B`/`C`) were created in one
    process and their relative z-order pinned deterministically with
    `SetWindowPos(HWND_TOP, SWP_NOACTIVATE)` — no foreground/activation
    contest involved, just three windows stacked in a known order. A raw
    `EnumWindows` walk via ctypes, independent of pyguitest, read back
    `A, B, C` top-down; `windows()` read back `C, B, A` — the exact reverse,
    as claimed. The pin order was then flipped (`C` moved to top last instead
    of `A`), which flipped the real stacking to `C, B, A` top-down and
    `A, B, C` on `windows()` — ruling out creation order or coincidence, since
    the reported order tracked the real one both ways. `find_window()` picked
    the true topmost of the three (`A` in the first run, `C` in the second)
    each time. Two additional back-to-back runs of the first ordering matched
    cleanly as well, with no windows-station or foreground-lock complications:
    unlike the `activate_window` retry test, `SetWindowPos(..., SWP_NOACTIVATE)`
    never touches the foreground window, so this needed no third-process
    control and no Task Scheduler indirection.
  - ~~`ShowWindow`'s other states (`minimize_window`/restore) are read back
    rather than trusted.~~ **Closed 2026-09-20:** each read back through
    `IsIconic`.
  - ~~A scroll past `_MAX_WHEEL_STEPS` arrives as the total detents asked for,
    rather than wrapping the 16-bit wheel field and scrolling backwards.~~
    **Closed 2026-09-24, by falsifying it:** it *did* wrap and scroll
    backwards -- in a message a real window procedure received on a real
    desktop -- and the split the backend already did was being undone by the
    message queue. Fixed; see the CHANGELOG, and "A long wheel scroll, and a
    claim that was wrong" below for the measurements.
  - ~~`GetAsyncKeyState(VK_MENU)` answers about a held Alt.~~ **Closed
    2026-09-20:** a held Alt, Shift and Control each answered `True`, and
    `False` after release.
  - `EnumDisplayMonitors` returning false is rare enough that raising on it
    does not turn an ordinary desktop into a failure.
  - ~~`activate_window`'s retry after a zero-distance `SendInput` move takes
    the foreground from another process.~~ **Closed 2026-09-22:** 3/3 against
    the real lock (`SPI_GETFOREGROUNDLOCKTIMEOUT` reads 2147483647 ms on that
    box), with a plain `SetForegroundWindow` refused from the same process one
    second earlier as the control. See the dedicated section above.
  - ~~An owned dialog is listed by `windows()` and reachable by
    `wait_for_window`.~~ **Closed 2026-09-22:** found and fixed in the same
    session — `wait_for_window("Slow Dialog")` timed out on a dialog
    `FindWindowW` answered for immediately, and matched it after the
    `_is_listable` rewrite, on that desktop. See the slow-desktop section
    above.

  **`wait_for_process`** — the mechanism is confirmed above; what is left is
  one branch:
  - ~~`ERROR_ACCESS_DENIED` really does come back for a live process this one
    may not open, and is raised rather than read as "gone".~~ **Closed
    2026-09-20:** `csrss.exe`, `winlogon.exe` and `services.exe`, unelevated,
    each raised.

  **`WINDOW_EVENTS`, the one part owning a thread:**
  - `new`/`close`/`focus` firing for an ordinary application window,
    `GetMessageW` delivering one `WinEventProc` call per event, and
    `PostThreadMessageW(WM_QUIT, ...)` ending the loop are all confirmed live
    above.
  - ~~Whether the same hook *stays quiet* for the control-level flood beneath
    an ordinary window (rather than merely firing correctly for the
    toplevel-level events exercised above) is not yet isolated.~~
    **Closed 2026-09-24, by falsifying it:** it did *not* stay quiet -- a
    window's own visible child controls passed `_is_listable` and arrived as
    `new` and `focus` events, which is a bug `wait_for_window` could have been
    satisfied by. Fixed; see the CHANGELOG and the Windows section below.
  - A suspended UWP application's cloaked window does not reach
    `_is_listable` through this path when it cannot through `EnumWindows`.
    (Cloaked windows are confirmed excluded from `windows()` above; this is
    the same claim for the event path specifically, not yet run against one.)

  **`uia`, the element half** — less arithmetic, so a shorter list:
  - ~~The property and pattern ids match the SDK.~~ **Closed 2026-09-20:**
    every id and interface the module declares, and all 41 control types,
    compared against the SDK's own constants.
  - `click()` through Invoke reaches a real control, confirmed above.
    ~~`set_text` through the Value pattern and `toggle` through Toggle.~~
    **Closed 2026-09-20:** both, on a real edit box and check box, read back
    by raw Win32 messages.
  - `_initialize_com`'s `CoInitialize` is actually needed — the first draft
    assumed a `Session` is built on the thread that imported `comtypes`,
    which is untrue of a worker or a pool, and without it `_connection`
    reported "no UI Automation" for an uninitialized apartment.
  - A scroll bar's thumb, reported as its own `"thumb"` role, is what a real
    `find_elements` needs — folding it into `Role.SCROLL_BAR` would make a
    Windows scroll bar answer with two elements where Linux answers with one.
  - `pyguitest inspect` groups windows under the desktop element's own name,
    since UIA publishes no per-application node to group by.

  A claim leaves this list only when a run puts its output beside it here.
- **The wlroots compositor IPC backends** — ~~sway~~, ~~Hyprland~~, ~~niri~~. Their
  tests replay recorded output and stand-ins, on a sandbox where none of
  those are available to test against. **sway left this list on 2026-09-22**:
  window listing, geometry, placement, resize, activation, minimize through
  the scratchpad, `window_at()` and a real `window_events()` subscription all
  ran against a live headless sway, 7/7 — see the dedicated section above.
  **Hyprland left it on 2026-10-13**, on Omarchy (Arch), against a real
  compositor rather than a headless one — every window capability the backend
  publishes, serving a full torture-test pass, with no library change; see the
  dedicated section below. **niri left it on 2026-10-14**, on KaOS, which
  closes the family: window listing, activation, `active_window` and screen
  info all answered from a real niri 26.04, and the run found a wrong answer
  in `is_window_viewable` worth having (see the dedicated section below).
  Its widget half is still untested, because KaOS packages no accessibility
  stack, so the compositor backend is validated there and the `atspi` pairing
  is not. Two other names have
  left this list: `KdotoolBackend` has since run live on KWin, and
  `UinputBackend` on both KWin and GNOME — above, and in the tier-6 caveat
  below, where a commanded move was read back off a real X client 1px out
  from rounding. That readback is the proof the pointer physically moved.
- **`desktop_region()` on KWin and the wlroots compositors** — ~~sway~~,
  `kscreen` (KWin), Hyprland, niri. `locate_image` reads this rectangle to
  map a capture's pixels back to screen coordinates, so a backend answering
  `None` on a *scaled* session returns a match off by that session's scale.
  `win32` and `macos` have always answered; `gnomeshell` and `cosmic` answer
  as of 2026-12-13. **All four of the rest now answer too, and the reasoning
  that put them on this list was wrong**: it said each knew its outputs'
  sizes but not where they sat, when in fact every one of them publishes an
  origin in the same record as the size — sway's `rect`, niri's `logical`
  (which `NiriBackend._output_origins` has always read), Hyprland's `x`/`y`,
  and KScreen's `pos`, which the fixtures in `tests/test_kscreen.py` had
  been carrying unread since they were captured. `Screen` has no origin and
  none of them ask it for one. **All four left this list on 2026-12-14**,
  each read back against its own compositor's reporting tool in the same
  run: sway on a live two-output headless session at a scale and a negative
  origin, KWin and niri on their own boxes at 100% and again at 200%, and
  Hyprland on Omarchy at 100% and again at 200%. Nothing is owed on this
  entry. See the dedicated section. `x11` is not on
  this list by design — an X root starts at (0, 0) and X11 has no scale, so
  the default's identity reading is already correct there.
- **`portal`, the input half.** Its CreateSession/SelectDevices/Start
  negotiation has been run against a real xdg-desktop-portal (1.22.1) and
  completes; the keyboard, pointer and scroll methods past that point have
  not. `Start()` raises an interactive consent dialog that blocks until a
  user clicks Allow, so every step beyond it needs a person at a real
  desktop.
`tests/test_portal_dbusmock.py` covers the wire plumbing under that gap. It
uses [python-dbusmock](https://github.com/martinpitt/python-dbusmock) the
way `xdg-desktop-portal`'s own test suite does: a private `dbus-daemon` in a
throwaway temp directory (never the ambient session bus —
`$DBUS_SESSION_BUS_ADDRESS` is saved before the test class runs and restored
after, pass or fail), a fake `org.freedesktop.portal.Desktop` on *that* bus
answering `CreateSession`/`SelectDevices`/`Start` the way an
already-approved real portal would, and `PortalBackend` driven against it
over a genuine Gio connection — real D-Bus calls and a real
`Request`/`Response` signal round trip, not the pure-Python stand-ins
`test_portal.py` uses. Both the happy path and a declined-consent path pass
against a real `dbus-daemon` and real PyGObject. That proves the plumbing
between `PortalBackend` and a portal-shaped service. It proves nothing about
the real daemon, GNOME's or KDE's backend implementation, or the dialog.
- **`inputcapture` — this one has left the list**, as of 2026-09-12:
  consent negotiation, the perimeter-barrier arithmetic and a real
  `Activated` carrying a `cursor_position` have all been confirmed live; see
  the dedicated section below for the attempts that could not work and the
  two runs that did.
  A unit test already raised the real consent dialog by accident once
  during development: an early draft of a python-libei test omitted the
  "force the PyGObject import to fail" patch its sibling test already used,
  reached the real session bus instead of a fake one, and approved before
  the mistake was caught. No pointer barriers had been set and `Enable()`
  was never reached, so nothing was actually captured — but it is why
  `wait_for_pointer_activation` returns `None` on timeout rather than being
  able to hang a caller who did not know what they were starting, and why
  live-testing this deliberately, not by accident, mattered enough to do.

## `inputcapture`: negotiation confirmed, activation reproduced live

**The answer is at the end of this section: it works, live, twice, on
2026-09-12.** The failed attempts come first because the reason none of them
could produce an `Activated` is the useful part — they moved the pointer at
the one pair of lines Mouse Integration makes uncrossable, so the client was
never given a chance to be wrong.

2026-09-08, GNOME Shell (Wayland), run by the user directly —
`examples/_inputcapture_validate.py`, never by an agent session, for the
reason its own docstring gives: *approving* this consent dialog exclusively
diverts the approver's own pointer away from their desktop, which is a
trade only they should decide to make.

**What is confirmed working:** negotiation end to end (the consent dialog,
`InputCaptureSession.negotiate()`, `capabilities offered: ['INPUT_CAPTURE']`);
`zones()` reporting a real single-monitor layout (`(1920, 1080, 0, 0)`,
`zone_set=0`); the perimeter-barrier arithmetic, which matches the portal
spec's own worked examples for a 1920×1080 screen exactly —
`(1,0,0,1919,0)`, `(2,0,1080,1919,1080)`, `(3,0,0,0,1079)`,
`(4,1920,0,1920,1079)` for top/bottom/left/right; and the timeout path
itself, which returned cleanly (`disable()` ran, no hang, no crash).

**What did not happen, across four attempts:** activation. Runs 1-3 all
timed out at the full 30s window: all four screen corners; a single edge
(right side) under sustained pressure for several seconds rather than a
quick touch; and a third repeat after the `failed_barriers` fix below
landed, which raised no error. That is less than it was read as at the time:
the check fires only when *every* barrier was refused, so a partial refusal
passes through it silently — a real case rather than a hypothetical, since
a barrier off the zone's boundary is refused outright, as the 2026-09-12
runs below show. What those runs did establish is the useful half: at least
one barrier really was standing, and the timeout was genuine.

**One real bug found and fixed as a direct result**, after run 2, before
run 3: `set_pointer_barriers()`'s `failed_barriers` return value — which
barrier ids the compositor refused — was being discarded entirely.
`wait_for_pointer_activation()` now raises `PyGUITestError` immediately if
every barrier was refused, rather than calling `Enable()` anyway and
waiting out the full timeout for an activation that could never come. Run
3 raised nothing and still timed out, which is what ruled this out as the
explanation for runs 1-2 rather than confirming it.

**Run 4 at the time: the compositor never emits `Activated` at all.**
`gdbus monitor --session --dest org.freedesktop.portal.Desktop` ran
throughout a fourth attempt and captured zero signal traffic beyond the
bus-name ownership announcement at startup. Read then as proof there was
nothing to subscribe to, which pointed at Mutter: it accepts
`SetPointerBarriers` and `Enable()` per spec, on GNOME Shell 51.rc, but its
own crossing-detection logic appeared to never decide a barrier was
crossed. A Mutter GitLab ticket (`work_items/5038`) was filed on that
conclusion.

**Correction: this was our own bug, not Mutter's — the ticket is now
closed.** An xdg-desktop-portal developer pointed out the actual mistake:
`InputCaptureSession.wait_for_activation()`/`wait_for_deactivation()` (in
python-libei) subscribed to `Activated`/`Deactivated` with the *session
handle* as the D-Bus object path, but the portal emits both signals on its
own object (`/org/freedesktop/portal/desktop`), identifying the session
from the signal's payload instead. That subscription matched nothing, on
every attempt, indistinguishable from the compositor's side staying silent
— which is exactly how "the compositor never emits `Activated`" got
misdiagnosed here, then carried into the ticket above. The `gdbus monitor`
evidence this section leaned on doesn't corroborate either reading any
more either: it was later found blind on this box's own session bus even
against a signal known to have fired, so "zero signal traffic" was never
proof of anything happening (or not) on the bus in the first place. Fixed
in python-libei (subscribes on the portal object now, filters the
payload's session handle) — merged, and since re-run live with the fix in
place: on 2026-09-12 `wait_for_pointer_activation()` returned on a real
edge crossing, twice, in two different clients. So the question is closed
rather than still open, and the "Mutter never emits `Activated`" claim above
is superseded, as one finding corrected twice rather than as a second,
independent one.

**Activation, reproduced (2026-09-12).** The same machine and stack the
attempts above used — GNOME Shell 51.rc on Wayland, `xdg-desktop-portal`
1.22.1, one 1920x1080 zone — with two clients, run one after the other by
the user directly. One thing about the gesture changed: Mouse Integration
off (Host+I), then the pointer pushed off a screen edge and held there
rather than crossed quickly.

- **`examples/_inputcapture_validate.py` reached `done` with an
  activation.** It negotiated, printed the zones the portal reported, armed
  the four `_perimeter_barriers()` lines, and
  `wait_for_pointer_activation()` returned: the script printed `ACTIVATED`
  with a `cursor_position` the compositor had supplied. That answers the
  last open item in this file — on this stack a real edge crossing *does*
  produce `Activated`, the payload *does* carry a position, and the
  subscription fix below is subscribed to something that is genuinely sent.
  `Release`, `Disable` and `Close` all returned on the way out.
- **An independent client agreed, in another language.** The same call
  sequence was ported to a standalone C client in its own repository,
  written so a report can be read without this package installed. It
  recorded `activation_id=1`, `barrier_id=3` and
  `cursor_position=(0.0, 37.1)`. `barrier_id=3` is the left line `x=0`
  spanning `y=0..99`, and the reported position lies on that line and
  inside its span, so the id, the position and the barrier that was armed
  agree with one another: `Activated` names *which* line was crossed, not
  only that one was. `Release` with that id was accepted, `Disable` and
  `Close` ran, and the process exited 0.

**Why the attempts above could not have produced one.** They pushed the
pointer across the screen edges, which on this guest is the pair Mouse
Integration makes uncrossable. The mechanism is the same one that overrides
injected input: the guest's pointer is the host's mouse, and once the host's
own cursor leaves the VM window there is nothing left to report, so the
guest never sees an attempt to leave the screen and a barrier there has
nothing to fire on. Nothing was wrong with the client on that pair — it was
not a reachable trigger — and that is a second and stronger reason to treat
the "Mutter never emits `Activated`" reading above as withdrawn.

**What the same runs showed about which barriers stand.** The C client's
default box is 100x100 at the origin, and two of its four lines are interior
and out of spec. GNOME's backend refused exactly those two at
`SetPointerBarriers` time, naming both ids in `failed_barriers`; the two
lines that run along the screen's own edges were armed, and the activation
came from one of them. So placement is enforced when barriers are *set*, not
when one is crossed — and the spec is explicit about what placement means,
which is what those two failed: *"Pointer barriers must be placed at the
outside boundary of zones and must be fully contained within one zone."*
Worth knowing before a multi-monitor run: a bounding box spanning several
zones puts lines where no single zone's outside boundary is, so it is a
shape this backend can ask for and be refused, and
`wait_for_pointer_activation()` raises only when *every* barrier was
refused, which leaves a partial refusal silent.

**What this still does not cover.** One compositor, one screen size, one
guest whose host pointer integration had to be switched off by hand, and a
person driving a real mouse: no injected event was involved in the crossing,
so what is confirmed is the trigger and the signal, not that the position
returned is good for anything further. `eiinput` is a different backend and
unaffected by any of this.

## Why the live runs mattered

They found bugs no unit test could have:

- backends declaring capabilities they could not deliver;
- a window handle passed to a backend that could not interpret it;
- a screenshot tool selected on a session where it can only hang;
- three backends leaking a bare exception from a dependency instead of a
  typed one (dogtail's ponytail helper, twice, and a tool's stdout being
  dropped from its own error message);
- two bugs in the GNOME Shell extension that the header-derived code had
  carried from the start — which is why nothing here is claimed from
  headers alone any more.

All are fixed and covered by regression tests. Capture in particular had to
meet a real compositor before it was trustworthy.

## The 2026-09-26 external review, and what it maps to here

A static review of the public repositories (the reviewer could not run either package)
listed eleven gaps plus four packaging notes, and two of them are pyguitest's own High and
Medium items -- both already in the list above, which is the honest answer rather than a
new finding: **Windows multi-monitor and mixed DPI** ("`MOUSEEVENTF_ABSOLUTE |
VIRTUALDESK` lands where the arithmetic says on a second monitor at a different DPI",
above) and **`windows()` bottom-to-top ordering** (also above, and for the same reason:
this box has one screen). What would close them is hardware, not code: two monitors at
different scale factors, and three overlapping windows with an independent
`GetWindow(GW_HWNDNEXT)` read to compare `windows()`'s order against.

The rest of the review's pyguitest half, in its own numbering:

- **Portal input: negotiation is not delivery.** Already stated as the boundary of the
  `inputcapture` run above -- `CreateSession`/`SelectDevices`/`Start` measured against a
  real portal, and keyboard, pointer and scroll delivery *after* `Start()` not measured,
  because it needs a live GNOME or KDE session with consent. Unchanged, and still the
  most valuable single live run nobody has made.
- **Hyprland and niri remain unvalidated.** ~~Unchanged: sway has been run, its two
  wlroots siblings have not~~ — **closed**: Hyprland ran live on Omarchy on
  2026-10-13 and niri on KaOS on 2026-10-14, so every compositor the capability
  model claims has now answered from a real session. niri's widget half remains
  untested for a packaging reason rather than a protocol one.
- **`Environment.detect()` is heuristic, so "supported" means "worth attempting".**
  Agreed as a documentation matter rather than a defect; the doctor and the backend
  reasons are where the honesty lives, and both say *why* rather than "not supported".
- **`wait_for_idle` measures CPU idle, not UI idle, and 1% is below the sampling floor.**
  The docstring says so; the review's suggestion -- surface the effective resolution where
  a caller sets the threshold -- is a good one and is not implemented.
- **Accessibility adversarial trees.** Answered on this side as of 2026-09-26, and the
  answer is one adversarial-tree class per platform rather than a live finding at a
  time: `tests/test_uia_backend.py::TestTreesThatLie` and
  `tests/test_macos_backend.py::TestTreesThatLie` build the *combinations* the review
  named -- every child reported at `(0, 0)` with no size, one name in two windows of one
  process, a popup that closes between the capture and the read, a condition a provider
  answers with more than was asked, a parent chain that loops -- plus a title that is
  not text, a child list that will not answer, and the node and depth budgets a merely
  enormous tree has to stop at. Writing them down found three defects, which is the
  argument for writing them down: `uia`'s element-array reader wrapped a NULL slot as a
  real element (name `""`, role `unknown`, `alive` False, no rectangle) and handed it to
  a caller inside a search's answer; a `CurrentName` or help text that is not a string
  reached a compiled-regex filter as a `TypeError` instead of as "no match", with macOS
  carrying the same hole from the other direction because an AX attribute can be any
  type an application published; and on macOS a tree reporting an *ancestor* as its own
  child was followed, so one widget came back as twelve `find_elements` matches in the
  test's own fixture (measured by running the pre-fix walk over it, which is also how
  the tests were shown to bite). All three are fixed. What stays open is the half no
  fake can produce -- a real toolkit's lying tree, which is what the GTK4 `(0, 0)`
  finding was -- and the recorder's resolver half of the same question, which is its
  own row in its `docs/developers/status.md`.
- **A compact tested/untested matrix.** This file's headings and dated runs are the long
  form; the review asked for the one-page version. The `Status and known gaps` tables in
  pyguitest-recorder's `docs/developers/status.md` are the shape it wants. **Answered by the
  maintainer on 2026-09-26: no matrix on either front page.** The README's job is to say
  what the package is for and how to start; the evidence belongs here, next to the runs it
  came from, where a claim can carry its date and its conditions. A summary on the front
  page would be a second copy of this file to keep true, and the copy nobody checks is the
  one that goes stale. The README says which document holds the evidence and links to it,
  and that is the whole of the claim it makes.
- **PEP 639 / `setuptools>=77`.** Worth one line in install troubleshooting, per the
  review: an older `pip` or a build environment without that floor fails on the license
  metadata rather than on anything this package does.

**One item on that list changed today**, and the review is why it was noticed at all:
pyguitest's `screens()` raised `AttributeError` on every real Mac (see the re-measurement
above). It is recorded there rather than here, with the fake that hid it.

**One change in this branch is not run live on either platform yet, and this is where that
is said.** The pointer fallback in `uia.Element.click`/`macos.Element.click`
(`click_by_pointer`, with `Session.click_element` as the spelling for an element taken
straight from a backend) is a platform-specific change on two platforms, and each wants
its own live pass: on Windows, the replay line its own live check stopped at -- a
`SysListView32` cell that publishes nothing to invoke -- so that the recorded
`gui.element(role=Role.TEXT, name="Gamma").click()` reaches a real click on a real cell;
on a Mac, a widget AX leaves actionless, a static text or a table cell, so that the
pointer really goes to the centre of its rectangle. Both ship in 0.14.0 with that
pass still outstanding, and neither is claimed as measured. The three
fixes the adversarial-tree classes found are a different case and need no desktop: they
are pinned by tests that were each shown to fail against the old code, which is the
evidence a fake *can* give.

## Known caveat: `geometry()` on GNOME's XWayland

`X11Backend`'s `geometry()`, and by extension anything that reads a position
back after `move_window`, may report a window's location wildly wrong under
GNOME/Mutter specifically — confirmed live: `move_window` visibly moves the
window to the right place, but a `geometry()` call right after reads back a
position nowhere near it.

This looks like Mutter's XWayland integration not keeping the window's
decoration-frame position, as reported over X11, synced to where it actually
renders the window — the same `XTranslateCoordinates` mechanism
`xdotool`/`wmctrl` use has no other request to fall back on if that is what
is happening. Working hypothesis from one diagnostic session on one machine,
not an independently confirmed root cause or a survey of other window
managers. Be skeptical of `geometry()` results on GNOME's XWayland until
someone reproduces or debunks this.

## Known caveat: element geometry on native Wayland clients

**Resolved in 0.21.0 for every application the sibling geometry source can
list; what follows is the measurement, the fix, and the one case left.**

`AtspiBackend` decides whether AT-SPI's *screen* coordinates can be believed
**per session** first: `_screen_coords_trustworthy` is false only for
`SessionType.WAYLAND`, a session with no X connection at all. GNOME and KDE
both run XWayland by default, so an ordinary Wayland desktop classifies as
`XWAYLAND` and the coordinates are trusted — for every client on it,
including the native Wayland ones they were never true for.

Measured on GNOME Shell 51.rc, the same GTK3 application in the same place
on screen, window at `(510, 183, 900, 747)`:

| client | `extents()` of its `Open` button |
|---|---|
| XWayland | `(516, 183, 71, 46)` — screen coordinates, inside the window |
| native Wayland | `(32, 23, 71, 46)` — window-relative, outside the window |

The offset is constant across every widget in the window (26px, 23px: the
frame rect against the client's own surface origin), which is what says this
is a coordinate *space* difference rather than noise. And nothing disagrees
with it: `element_at(67, 46)` returns that `Open` button, because AT-SPI
hit-tests in the same space it publishes extents in, so the answer is
self-consistent and a click computed from it lands near the top-left of the
screen with nothing raised anywhere.

**What 0.21.0 does about it.** The per-session verdict is now followed by
a per-application one, reached without a listing: a toplevel that answers
`(0, 0)` on screen *and* the same rectangle in AT-SPI's WINDOW coordinate
type (`Atspi.CoordType.WINDOW`, relative to its own toplevel) has never
been told where it is — the signature of every native Wayland client, and
of GTK4 4.24.1 everywhere, measured on X11 and on all five compositors in
the fleet. Such an application is *placed*, the way a pure Wayland session
places every element: each node's WINDOW rectangle (which every toolkit
measured fills in truthfully) plus the toplevel's real position from the
sibling `WINDOW_GEOMETRY` backend, corrected for the decorations the two
sides count differently (`_client_inset` in the backend: the 26/23px above
is GTK3's CSD shadow, read off where the frame's children start). The
opposite signature is believed outright too: a frame whose two rectangles
*differ* has subtracted a real origin from the one it reports in WINDOW
coordinates — GTK3 on X11 answers `(0, -37)` there for a frame at
`(379, 306)` — and only a toolkit that knows where its window is can do
that. Measured on GhostBSD's marco, where the one other way of deciding,
the sibling's listing, had matched a `GtkAssistant` the application never
titled against the *main* window 337px to its left and placed its button
at `(139, 113)` instead of `(401, 359)`. A frame whose rectangles agree
*away* from the origin is the only case left to the listing: checked
against the sibling within 50px, with the verdict cached per application
only when there was something to compare against. `element_at()` asks a
placed application in WINDOW coordinates with the point moved by the same
origin, so the hit test and the rectangle agree in screen space rather than
in the client's.

Measured after the fix, the reference numbers the unit tests pin
(`TestWaylandPlacement`, `TestAppCoordsTrustworthy`): the GTK3 CSD button
at `(34, 93)` in a `472x289` frame the compositor lists as
`(750, 438, 420, 237)` answers `(758, 508)`; Qt's at `(9, 165)` in a
`420x200` frame listed `(429, 296, 422, 240)` under Mutter answers
`(439, 500)`; under KWin, listed `(430, 263, 420, 228)`, GTK3's `(8, 33)`
answers `(438, 324)`; GTK4's `(8, 71)` with the compositor agreeing on
`420x200` at `(750, 456)` answers `(758, 527)`; and a GTK3 file chooser
`1186x963` listed as `(92, 0, 1096, 873)` places its Cancel at `(45, 96)`
to `(92, 51)`.

**What is left.** The sibling has to list the window. On an `XWAYLAND`
session whose only `WINDOW_GEOMETRY` member is the `x11` backend — GNOME
without the gnomeshell extension — a native Wayland client is not an X
window and is listed by nobody, so `extents()` on it now refuses with a
typed `CapabilityUnsupported` naming that (and the element's correct size),
rather than answering the window-relative rectangle as if it were a screen
one. With the extension, or on KDE and COSMIC, the sibling lists every
toplevel and the element is placed — matched by pid where the source
reports one (the extension, `x11`, `kdotool` on KDE), and among the pid
holder's windows by title and then by how closely the listed size fits the
frame's (a listing more than 160px off on either axis, or wider yet
shorter, is not the same window). An untitled frame is matched by its
*empty* title, which is how a nameless `GtkAssistant` on Debian and Ubuntu
GNOME now lands on its own `409x133` listing instead of the `420x237` main
window's. A source that reports no pids (COSMIC's, `kdotool`'s) falls back
to the title alone, so an untitled frame there, or one whose accessible
name is not its title — GTK3's `GtkMessageDialog` is named `Question` on
COSMIC — refuses with the same typed `CapabilityUnsupported`. On niri the
listing reports pids and the *floating* windows' positions — every dialog,
assistant and alert — and refuses the tiled ones, whose
`tile_pos_in_workspace_view` niri 26.04 leaves null (see the KaOS section
below), so a main window is refused and its dialogs are placed. Prefer
the action methods over coordinates on any Wayland desktop regardless;
they are the better style.

**Measured by clicking, not by arithmetic.** The placement above was
checked on 2026-11-04 the only way that settles it: a census application
(GTK3, GTK4 and Qt, nine to eleven toplevel kinds each) was driven to
`move_mouse` + `click` at the centre of the rectangle `extents()` placed
for one control in every toplevel, and reported back whether that control
received the click — the button's own `clicked` signal, a dialog's
`response`, an entry taking focus, or the toplevel leaving the bus. On
niri/KaOS 22 of 22 placed controls landed, on KDE 21 of 21, on COSMIC 19
of 19, on Hyprland/Omarchy 22 of 22; the controls refused were the
documented classes (niri's tiled windows, popup menus, untitled frames
on the pid-less sources, COSMIC's `Question`). The two X11 boxes, where
the rectangles come from the X server's own listing rather than from the
placement arithmetic above — though not "straight" from it: a
compositing window manager's own translucent drop shadow around a GTK
toplevel makes the X server's rectangle for the window bigger than the
one a user would call "the window", a fact the backend was not yet
reading when this census ran (fixed below, in the same batch of X11
findings as `active_window()`'s) — landed as well: GhostBSD/marco 27 of 27
and Mint/Cinnamon 17
of 17 (Mint has no GTK4 typelib, so GTK3 and Qt only), re-confirmed
afterward with no change in either count: the margin this census's
centre-point clicks land well inside either way, so the shadow fix
sharpens the rectangle without changing whether a click on it succeeds.
One thing the
X11 census first got wrong is worth knowing about any pid-scoped lookup:
a Qt process under the `gtk3` platform theme owns *two* application
objects on the bus — Qt's own bridge, and GTK's `atk-bridge` loaded
in-process for the native file chooser, which carries that chooser and
nothing else — and a probe that took the first application with the pid
saw the chooser and none of the Qt windows. `windows()` and `elements()`
walk every application and see both; nothing in the library takes the
first. The run found three things the arithmetic alone had hidden, all
fixed in 0.21.0:

- **niri's pointer had never actually landed anywhere.** The 2026-10-14
  KaOS run recorded `POINTER_MOVE` as true, and it was declared — the
  uinput device was built — but no click was ever checked. The device's
  absolute axes are declared for the screen size at creation, and the
  wlroots branch of `_screen_size` asked only `swaymsg` and `hyprctl`,
  neither of which KaOS ships, so the device was declared for the
  1920x1080 constant on a 1280x800 output and libinput scaled every
  `move_mouse(x, y)` to two thirds of `x` and three quarters of `y`: a
  sweep of 121 clicks around a dialog button placed at `(227, 414)`
  reached nothing, because the pointer was at `(151, 306)`. niri's own
  IPC (`Outputs`, the request `screens()` already reads) is now the
  source, chosen on `NIRI_SOCKET` the way `for_compositor` chooses the
  backend; the same sweep then hit at `(0, 0)` with a 5px vertical error.
  The same session also composed *without* the niri backend from an ssh
  shell — niri on KaOS is started by greetd with no `XDG_CURRENT_DESKTOP`
  and only hands one to the clients it spawns, so `_compositor` saw no
  wlroots hint — and `NIRI_SOCKET` now counts as one, as `SWAYSOCK` and
  `HYPRLAND_INSTANCE_SIGNATURE` already did.
- **A `GtkAssistant`'s shadow margin was read off the wrong child.** The
  CSD inset is recovered from where the frame's children start, and the
  assistant's header panel reports no rectangle at all, so the first
  child with one was the page's content at `(46, 80)`; clamped to the
  52px size difference that put the button 30px too high (placed centre
  `(203, 367)`, real `(203, 397)` by the sweep). The margin is now bounded
  by *half* the difference — a shadow is symmetric or offset downward,
  never toward the top-left, so the near side cannot exceed half — which
  lands the assistant within 4px and leaves every margin measured before
  (Adwaita's 26/23 of 52, COSMIC's 20 of 40, Breeze's 45 of 90) exactly
  where it was.
- **On Hyprland, one placed click was right and still went nowhere.** The
  Omarchy census missed exactly one control, a GTK4 Open dialog's Cancel,
  and missed it in two runs at the exact point where the Save dialog's
  Cancel had just answered: the Save dialog closed on that click, the
  Open dialog mapped under the pointer it left, `move_mouse()` to the
  same point, click. A screenshot showed the pointer on the button. The
  mechanism is two halves. The uinput device's `move_mouse()` writes
  absolute values, and the kernel drops an absolute event whose value
  equals the axis's current one before any handler sees it
  (`input_handle_abs_event`), so a move to where the device last put the
  pointer reaches neither libinput nor the compositor — it is not an
  event at all. And Hyprland only re-picks the surface under the pointer
  on motion, so the dialog that mapped beneath a stationary pointer was
  never told the pointer was there, and the click went to the window
  Hyprland last knew about. Measured with the same dialog opened twice,
  the second time under the pointer parked by the first: GTK4 and GTK3
  on Omarchy both ignored two clicks and answered a third after a
  one-pixel nudge; KDE, COSMIC, niri, GNOME (uinput) and X11 (XTest) all
  answered the first. The backend now steps one pixel aside before
  writing a repeated position, so every `move_mouse()` is a motion the
  compositor sees — 22 of 22 on Omarchy after, the other three boxes
  unchanged — which also covers a pointer that another device moved in
  between, where the repeated write would have left it where it was.

The torture-test drivers run on the two X11 boxes the same day found a
fourth, in the x11 backend and nothing to do with placement, which 0.21.0
also fixes:

- **`active_window()` on X11 answered a GTK3 toplevel's focus child, not
  the toplevel.** Both drivers' Qt runs on GhostBSD/marco and Mint/Cinnamon
  recorded the same four findings — the file, colour and font choosers
  and the Open dialog "never took keyboard focus, so Escape went
  elsewhere" — while the Escape closed every one of them. Qt draws none
  of those itself under the `gtk3` platform theme: they are GTK3 dialogs,
  and GDK3 gives every toplevel a mapped 1x1 InputOnly child at `(-1, -1)`
  and sets the X input focus on *that*. `XGetInputFocus` answered the
  child, an untitled, pid-less window that no listing holds, so
  `wait_window_focus(dialog)` compared the dialog against a window that
  could never equal it; Qt's own dialogs (the message box, the Qt-drawn
  file dialog) focus their toplevel directly and were never affected.
  Measured on marco with the census application's native file chooser:
  focus on `0x4200008`, whose parent is `0x4200007` "Census File", the
  window `windows()` lists. The backend now climbs from the focused window
  to the nearest ancestor the manager lists in `_NET_CLIENT_LIST_STACKING`
  (the child of the root where there is none), and leaves the InputOnly
  child out of the tree-walk listing where it would otherwise have been a
  second, untitled window of the same pid; `active_window()` answers
  `0x4200007 'Census File'` with its pid now, `wait_window_focus` is True,
  and both X11 boxes' Qt runs went from four dialog-focus failures each to
  every control verified. 0.20.2 answers the same way, so this was not a
  regression of the listing change above but a bug as old as the backend
  — it had simply never been asked about a GTK3 dialog from a driver that
  checked focus before pressing Escape.

## Known caveat: the tier-6 queries under XWayland

`X11Backend` declares `POINTER_QUERY` and `INPUT_STATE_QUERY` on an
XWayland session, and both are real — but they answer for X's world only,
and where they cannot answer they return a stale or idle value rather than
an error. Confirmed live on GNOME Shell 51.beta under XWayland, driving the
default composite (`gnomeshell` + `atspi` + `uinput` + `imagesearch` +
`x11`).

The first run looked like a flat failure: four commanded moves, and
`POINTER_QUERY` reported the same unchanged `(960, 540)` after every one;
a held Shift read back as unpressed throughout. Neither conclusion
survived a control. `validation.md` listed `UinputBackend` as never driven
live, so "X never saw the pointer move" and "the pointer never moved" were
the same observation — the experiment could not tell them apart. Creating a
real X11 client with python-xlib and repeating the reads against it
separated them:

- **`POINTER_QUERY`** — commanded to the probe window's centre `(960, 575)`,
  X reported `(959, 574)`: a match to within rounding, and proof the
  pointer physically moved. Commanded away to `(1560, 975)` over the
  Wayland desktop, X went on reporting `(959, 574)` — the last position it
  had any claim to know. Not an error, not a refusal: the previous answer,
  indefinitely.
- **`INPUT_STATE_QUERY`** — with X input focus on that same probe window, a
  held `Shift_L` read back as pressed, idle before and after. The earlier
  `False` was focus-dependent, not broken. Same shape as the pointer half.

So the rule for both is the X client's world, not the session's: an
XWayland pointer query is accurate over an X surface and stale over a
native Wayland one, and a key-state query is accurate while an X client
holds focus. What makes this worth a caveat rather than a footnote is that
the failure is silent — a stale coordinate is a perfectly well-formed
answer, and a test asserting on it fails somewhere else entirely, or passes
for the wrong reason. Treat a tier-6 reading under XWayland as trustworthy
only when you know an X client is under the pointer or holding focus; on a
real X11 session none of this applies.

## Run live: `move_mouse_naturally()`, on a private Xvfb

**2026-09-13, `examples/_natural_motion_validate.py`, 7/7** — Xvfb on `:99`,
1920x1080x24, with the `x11` backend forced, since XTest needs no permissions
and no daemon and so runs where `uinput`/`ydotool` cannot. Until this run the
method was the one part of the package with no live evidence behind it: every
claim about the *shape* of its path was checked only by unit tests asserting
on the coordinates it emits, and a unit test can show that a path is curved
without showing that a display server delivers it as many events, in order,
where promised, at the speed a bell profile claims.

What the server actually delivered, read from an override-redirect X window
the script owns on its own connection — so these are deliveries, not
intentions:

- **76 motion events over the 0.6s run, and the last one is `(1400, 700)`
  exactly — 0.0px off the target.** The count says it arrives as a stream; the
  exactness says it still lands. Everything clicked afterwards depends on the
  second, and rounding is exactly how a curved path would break it.
- **The arch is real: 171.8px off the straight line** between the endpoints,
  against **0.5px for a straight `glide()`** over those same endpoints. The
  control is what makes the first number mean anything — on its own, "171.8px
  off" could just be a moving target.
- **The speed ramp is bell-shaped, from the server's own timestamps: 1132 px/s
  over the first third, 2729 in the middle, 1118 over the last.** About 2.4x
  at the peak and slow at both ends, which is the claim `_natural_profile`
  makes and the one thing only timestamps can check.
- **The hover case behaves as designed.** With the probe shrunk to the right
  half of the screen and the pointer starting outside it, a shaped move inward
  produced **1 Enter, then 16 motion events inside, then 1 Leave** — the
  sequence a reveal-on-hover region depends on.

One incidental result, recorded because it is the property the seeded default
exists for: **the geometry was identical across two completely different
display servers.** The first run drove a real GNOME XWayland session, the
second a bare Xvfb, and both produced the same 76 events, the same 171.8px
arch and the same exact landing — while the *timing* bands differed by a few
percent, as wall-clock delivery does and as a seed deliberately does not
touch. That is the repeatable-take guarantee measured rather than argued.

The first of those two runs was not meant to be live. It was started to check
the script's own setup path, found a `DISPLAY`, and drove the developer's real
pointer for one move. Nothing was clicked and nothing was typed, but it is
recorded here because a validation script that can reach a real desktop by
accident is a thing worth knowing about, and the fix is the same one the
number above came from: give it a private display rather than inheriting one.

**What this does not cover.** The probe is a raw X window, so it proves the
server delivered the path and that a client sees Enter/Motion/Leave around a
boundary. It does **not** exercise a toolkit's own hover logic — a GTK
tooltip, a Qt reveal, a hot corner in a compositor all sit above the events
measured here, and none of them was run. And this is X11/XTest only: nothing
here says how a shaped path reads when it arrives through `uinput`, `ydotool`
or libei, which are the paths a native Wayland session would actually use.

The third check the previous version of this section proposed — a capture at
two points along a long move — is still not done, for a reason worth stating:
a screenshot does not reliably contain the pointer at all, so it was the
weakest of the three to begin with.

## Run live on a private Xvfb against a GTK3 notebook (2026-09-23)

Driven from pyguitest-recorder's side, recording a purpose-built GTK3 window
(`scripts/gtk_probe_window.py` there) on a private Xvfb with a private
accessibility bus. The window exists to publish one of each control worth
telling apart, which is how this turned up something no single-widget probe
would.

**`element_at` answered with the tab strip for every widget on a notebook
page** — the finding, and the fix is in the CHANGELOG. GtkNotebook publishes
a page's contents as children of the `page tab`, whose own rectangle is the
tab label at the top, so the tree stops nesting geometrically exactly where
the descent assumed it would. Measured on the page's `Save` button: the tab
reports (133, 141, 54, 30), the content filler (113, 175, 494, 312), and the
button (113, 217, 494, 34). Asked about the button's own centre (360, 234),
`page tab list.getAccessibleAtPoint` answered **`None`** — the point is in no
tab's label — while `page tab.getAccessibleAtPoint` answered the filler
correctly. So the walk needed one step *through* a node that does not contain
its own children, and nothing more.

That measurement is the whole reason the fix is one step rather than a
subtree search: it was taken before the change, not reasoned about after.
Both node types the descent meets — a dogtail `Node` from `_hits_in` and a
raw `Atspi.Accessible` from `getAccessibleAtPoint` — were checked to answer
`list(node)`, `childCount`, `children` and `getChildAtIndex` alike, so the
children iteration added to it is safe on either.

**Confirmed after the fix:** `element_at` at that same point answers
`Element('button', 'Save')`, and a recording of the window names its entry,
button, check box, radio button, combo box, tab, tree-view row and menu items
where it previously named none of them. 1739 tests and 26112 subtests still
pass.

## A private Xvfb with and without a window manager, and Windows 11 (2026-09-23)

Three things measured while checking this package against a private X server
(`Xvfb :96` with MATE's `marco`, and a bare `Xvfb :95` with no window manager)
and against the Windows box.

- **`move_window`/`resize_window` do nothing at all with no window manager.**
  Both are `_NET_MOVERESIZE_WINDOW` client messages, so on a bare X server
  nobody is listening: the client stayed at parent-relative (0, 0) and
  484x316, no error, no change in `geometry()` -- while `WINDOW_PLACEMENT` and
  `WINDOW_RESIZE` stay declared. With `marco` the same calls work:
  `move_window(w, 50, 60)` put the frame at (38, 17) with the client at
  (12, 43) inside it, and `geometry()` read back exactly (50, 60).
  pyguitest-recorder emits neither call, so no generated script is affected;
  hand-written scripts in a bare-Xvfb rig are.
- **A move sent before the window manager has placed a window is lost.**
  `wait_for_window` returned a window whose `is_window_viewable` was still
  False with `geometry()` reading the pre-placement (1, 1, 484, 316); the
  `move_window(50, 60)` sent immediately after lost to marco's own placement,
  leaving the window at (398, 257) (frame at (386, 214)), while the same call
  after a 1.5s settle landed at exactly (50, 60). That is the cause of the
  "geometry may still disagree" note that used to sit on `move_window`'s
  docstring as an unconfirmed read-side issue: the read side is right and the
  timing was wrong, and both docstrings now say so.
- **An element lookup intermittently misses an element that is there.**
  Measured on both platforms: the same query raises `ElementNotFound` one
  moment and answers the next, with the window unchanged, and *which* control
  misses differs run to run -- on Windows 11 one run resolved `entry ''` but
  not `text 'Gamma'` after a tab switch, another the reverse; on a GTK3 probe
  window one run resolved the `Save` button and the password field but not the
  `Name` entry, and the next the entry but not the password field.
  `find_elements()` on the same window finds what the single lookup missed, so
  a retry is enough to work around it -- which is what the live checks do now
  -- but the miss itself is unexplained. A further run raised
  `AttributeError: 'NoneType' object has no attribute 'roleName'` out of a
  broad walk of a real GTK window, once, not since.
- **`Element.click()` can raise a `ValueError` out of dogtail instead of
  anything of this package's.** Recording the pyguitest-recorder control-set
  window on the private display and replaying into a fresh copy: the script's
  `gui.menu_item("Gamma").click()` -- an item in an open combo-box popup --
  reached `atspi.py`'s `self.node.click()` and died with
  `ValueError: Attempting to generate a mouse event at negative coordinates:
  (-2147483647, -2147483647)`, from `dogtail/rawinput.py`. That is AT-SPI's
  INT_MIN "not showing" sentinel: `extents()` refuses it (see
  `test_a_component_with_no_position_is_none_rather_than_int_min`) but the
  click path hands it straight to dogtail, which injects at those
  coordinates. Everything before that point in the same script landed -- the
  entry read back `Ada` and the check box was set -- so this is the one step,
  not the recording. Worth fixing as a decision rather than a patch:
  `Element.click()`'s docstring says it acts on the element with no
  coordinates, so the honest outcomes are a working `do_action("click")` on
  that popup item or a pyguitest error naming the sentinel, not a dependency
  exception.

## Run live on a private Xvfb against a GTK3 tree (2026-09-24)

`Session.tree_items()` was checked against a real GTK3 tree on a private X
server and a private accessibility bus -- the rig pyguitest-recorder's
`live-capture-check.py` uses, with a runtime directory of its own so the
accessibility socket is never bound where the developer's session keeps its
own. The window is that repository's `scripts/gtk_probe_window.py`, and the
page was switched by clicking the `Tree` page tab.

**The two shapes, measured on one tree.** With `Documents` collapsed,
`Documents.children` was `[]`; the tree container (`tree table 'Folders'`)
held `['Folder' header, 'Documents', 'Trash']`; and `Documents.expand()`
changed nothing *under* `Documents` -- `Documents.children` read `[]` again
afterwards -- while the container became `[column header, 'Documents',
'Reports', 'Q1', 'Q2', 'Notes', 'Trash']`. AT-SPI on GTK publishes a
revealed row beside its branch, in pre-order, so a walk that recursed into
`child.children` could only ever find rows that were already open.

**After the fix**, same window, `Documents` and `Reports` both collapsed:
`tree_items(container, role=Role.TABLE_CELL)` returned `['Documents',
'Reports', 'Q1', 'Q2', 'Notes', 'Trash']` -- two levels of branch opened by
the walk itself, `Reports` and its `Q1`/`Q2` having been in the container's
child list only after `Documents` had been opened.

**And the rows a `GtkTreeView` does not publish.** The same two tree views
answered the question `row_values()` is about. The `Items` list (one
column) publishes `['Item' header, 'First row', 'Second row', 'Third row']`
directly inside its `table`; a three-column `Gtk.ListStore` publishes its
three `table column header`s followed by six `table cell`s in row-major
order. `table row` matched nothing in either, and `row_values()` on a cell
answers `()`. A `GtkTreeView` therefore has no row element to read at *any*
column count -- the docstring now says so, and the UIA half (WinDirStat's
nesting `list item`) is what that method is for. The earlier text claiming a
single-column GTK list nested was never measured, and this run is what
corrected it.

Everything ran under `Xvfb :71` from a throwaway script: its own session bus
(`dbus-run-session`), its own `XDG_RUNTIME_DIR`, its own
`at-spi-bus-launcher` and `at-spi2-registryd`, all stopped and removed
afterwards. The desktop session and its accessibility bus were not touched.

## A long wheel scroll, and a claim that was wrong (2026-09-24)

Windows 11 build 26200, console session, driven over SSH through a scheduled
task run with `/it` so the payload runs on the interactive desktop, against a
window of its own whose window procedure counts what actually arrives.

**The claim being checked was this file's own**: a scroll past
`_MAX_WHEEL_STEPS` (273 detents, the most one wheel event can carry) arrives
as the total detents asked for. It does not. `scroll(dy=300)` read back from
the window procedure:

  - **one message, delta -29536** -- that is 36000 summed in 16 bits and
    wrapped, so the desktop scrolled *backwards* by 246 detents;
  - and the backend had split it correctly: two events, `mouseData` 32760 and
    3240. The split was real, and the merge happened afterwards.

Two `SendInput` calls back to back merged identically, which located the merge
in the message queue rather than in the batch: wheel deltas pending for the
same window at once are added together. With the queue drained between them
the pieces stay separate -- two calls 0.3s apart arrived as two messages,
32760 and 3240, summing to 36000.

**So the spacing was measured**, against a window pumping its own queue (as a
real application does) while a second thread sent the two pieces:

| gap between the pieces | what the window received |
| --- | --- |
| 0ms | 1 message, -29536 (merged, backwards) |
| 1ms | 1 message, -29536 |
| 5ms | 1 message, -29536 |
| 10ms | 2 messages, 32760 + 3240 = 36000 |
| 20ms | 2 messages, 32760 + 3240 = 36000 |
| 50ms | 2 messages, 32760 + 3240 = 36000 |

10ms is the threshold. `_WHEEL_PIECE_GAP` was first set to exactly that, and
has since been raised to 50ms: this was an idle window, and one draining its
queue later would fall back to scrolling *backwards*, not merely short. The same
run corrected a second thing the docstring had wrong, and it is the more
useful half of the finding: a scroll sent as *one* oversized event -- 36000
raw, with the split suppressed -- arrives **clamped to 32767**, which is 273
of the 300 detents asked for, in the right direction. Clamping is what the
system does to one event that asks for too much; wrapping is what the queue's
summing does to pieces that are pending together. A scroll within the limit
is unchanged: one call, one piece per axis.

**Confirmed after the fix**, same window and same readback: the probe pumping
its own queue on one thread while `gui.scroll()` runs on another, which is
what a real application does during the gap.

| call | what arrived | time |
| --- | --- | --- |
| `scroll(dy=3)` | 1 message, 360 | 0ms |
| `scroll(dy=300)` | 2 messages, 32760 + 3240 = 36000 | 11ms |
| `scroll(dy=-300)` | 2 messages, -32760 + -3240 = -36000 | 11ms |
| `scroll(dy=273)`, exactly the ceiling | 1 message, 32760 | 0ms |

That last row is the one worth keeping: a scroll that fits one event costs
nothing extra. And the shape of the confirmation matters -- a probe that calls
`scroll()` and *then* pumps (the first payload's shape) reports the merge
before and after the fix alike, because the gap only helps if somebody is
reading the queue during it. That is what a real application is doing.

**The same trip also re-ran the suite and re-synced the checkout.** With the
working tree synced (verified by comparing `git diff | git hash-object` on
both machines -- the same hash after the copy, and one stale `docs/api.md`
found and brought across on the way), the suite on Windows 11 with Python
3.13 was **1529 passed, 69 skipped, 26465 subtests**, the skips being the
POSIX-only tests. And the box turned out to be a live case for the
`.gitattributes` added here the same day: its `core.autocrlf` is `true` and
`git ls-files --eol` reported `w/crlf` for the files git had touched. With
that file in place the same command reports `attr/text=auto eol=lf` and
`w/lf`.

## Run live on Windows 11: the rest of the "Not run live" list (2026-09-24)

Build 26200, console session 1, driven over SSH through scheduled tasks run
with `/it` -- a plain SSH shell lands in Session 0 and cannot see, let alone
drive, the interactive desktop's UI Automation tree. Every payload was a real
window of its own (or a real application's), and every answer was read back
from the desktop rather than from the claim.

- **`windows()` really is bottom-to-top, and `find_window` takes the topmost
  match.** Three windows, two of them *sharing* a title: the probes' relative
  order in `gui.windows()` matched their order in the real Z chain
  (`GetTopWindow` then `GetWindow(GW_HWNDNEXT)`) on all three raises, and the
  shared-titled query answered x=400 when that window was raised and x=750
  when the other was -- whichever was on top, read back through the rectangle
  because the title cannot tell them apart. (At 125% DPI the requested
  coordinates landed 25% further out, which is why the check compares
  positions rather than assuming pixels.)
- **A scroll bar's thumb is its own role, and the bar is not doubled.** A
  native `LISTBOX` with `WS_VSCROLL` and 500 items: `elements(role=SCROLL_BAR)`
  answered exactly one, `scroll bar 'Vertical'`, whose children were
  `push button 'Line up'`, `thumb 'Position'`, `push button 'Page down'` and
  `push button 'Line down'`, with one element of role `"thumb"` whose parent
  is that bar. Folding the thumb into `Role.SCROLL_BAR` would therefore have
  made Windows answer two where Linux answers one.
- **`_initialize_com`'s `CoInitialize` is needed, and the backend does it for
  itself.** On a fresh thread, `comtypes.client.CreateObject` against
  `CUIAutomation` raised
  `OSError: [WinError -2147221008] CoInitialize has not been called` -- the
  failure that reads as "this machine has no UI Automation" -- while the same
  call after `uia._initialize_com()` returned a real `IUIAutomation` pointer,
  and `pyguitest.connect(backend="uia")` on a *fresh thread* worked: root
  `panel 'Desktop 1'`. Incidentally the same finding from the other side: a
  UIA element touched from a thread whose apartment was not initialized
  answered `None` for its own parent.
- **`pyguitest inspect` groups windows under the desktop element's own name.**
  `tree_data` returned exactly one group, named `Desktop 1`, holding four
  windows (this run's probe, the Python console, VirtualBox, the shell), and
  the rendering opened with `Application: Desktop 1`. UIA publishes no
  per-application node, so one group named after the desktop element is what
  the AT-SPI-shaped grouping becomes there.
- **`tree_items()` opens branches on a real UIA tree, and `row_values()` reads
  a real row.** WinDirStat was the intended target and cannot be driven
  unattended: starting it from a scheduled task raises a UAC prompt on the
  secure desktop -- two `consent.exe` processes, no window at all after 24s,
  measured -- and nothing over SSH can answer it, which is why that
  repository's WinDirStat scripts assume it is already open. This
  repository's sibling probe window needs no elevation and publishes both
  shapes: a `SysTreeView32` two levels deep with its branches collapsed, and a
  report-view `SysListView32` with two columns. Before the walk only
  `['Documents', 'Trash']` were in the tree; `tree_items(tree,
  role=Role.TREE_ITEM)` returned six --
  `['Documents', 'Reports', 'Q1', 'Q2', 'Notes', 'Trash']` -- having opened
  two levels itself, and both branches read `expanded` afterwards. The list's
  rows read `('Alpha', '1')`, `('Beta', '2')`, `('Gamma', '3')`: both
  columns, one `text` child each.
- **`window_events()` did not stay quiet, and now does.** Seventeen events
  arrived while a probe window's own controls were clicked and typed into, of
  which the `new` entries for `Click Me` and for the static label whose text
  the click changed, plus seven `focus` entries on untitled handles, were
  control-level: a `wait_for_window` could have been satisfied by a button.
  The fix needed one ordering detail that only the second live run found --
  `EVENT_OBJECT_DESTROY` has to be answered *before* the toplevel check,
  because a destroy is delivered once the window is gone, so the first version
  silently stopped reporting every `close` while the unit tests (whose fake
  keeps the handle) stayed green. After both: the same churn produced seven
  `focus` events for the window itself and nothing else, and a second window's
  `new` and `close` both arrived -- the close matched by handle, as
  `wait_window_close` matches it, and carrying no title because the window is
  already gone when the event is read. One more thing the same run showed, and
  it is the reason a subscription needs a control like this at all: *quiet* is
  only worth reporting next to evidence the hook was live.

What **remains** open on Windows, and why: multi-monitor DPI arithmetic needs
a second screen and `EnumDisplayMonitors` returning false needs a broken
desktop (this box has one working screen); a suspended UWP application's
cloaked window through the event path needs a Store application and a way to
suspend it, and is the one item nothing in this run came near.


## macOS: run live on one Mac, every grant denied and then three of four (2026-09-26)

**The half of macOS support that needs no grant has now run on a Mac.** What was
built is the half ADR 004 ordered first because it needs no hardware to review
-- the session vocabulary, the four TCC preflights, the hints, the `macos`
extra, `capture:screencapture` and the `macquartz` input backend -- and all of
it is still driven from `tests/test_macos.py` against a fake `Quartz` in
`sys.modules` and a patched `backends._macapi`. The same file also runs on a
real Mac now, and so does the probe a fake cannot be: a macOS 26.7 (build
25G229) x86_64 Mac, Python 3.13.15 from the python.org installer under
`/Library/Frameworks`, with the tree copied onto it by `scp` because the machine
has neither `git` nor the Xcode command-line tools, run as
`PYTHONPATH=src .venv/bin/python mac_probe.py`.

Two properties of that first run shape most of what follows, and the second was
deliberately given up later the same day. **The machine held none of the four
grants**, so every question whose answer lives behind one was open -- and that
is most of this list, including the whole input half. And **it was reached over
SSH**, where `__CFBundleIdentifier` is unset and no *application* is responsible
for the process -- the responsible identity is the session's
`sshd-keygen-wrapper` instead, which is what a row has to name for this route,
and which the section on the grants below is where that was measured. A dialog
cannot reach a console nobody is sitting at, either. The earlier PostEvent
measurement this file already records came from a Terminal in that machine's
own GUI session; these runs are the same machine reached the other way, and the
difference is the point rather than a detail.

**The grants were then made**, which is the half no fake can reach -- and which
grant they were is a finding of its own, because the rows that changed anything
are named for identities rather than for interpreters: `sshd-keygen-wrapper`,
the identity TCC attributes a process reached over SSH to, and `Terminal`, the
app that launched the GUI session's. Three of the four preflights answered
`True` afterwards, and the input half of `macquartz` ran against a real desktop
-- typing into TextEdit and reading the document back over the Accessibility API
rather than off a screenshot, which is what makes the results below measurements
instead of photographs. Screen Recording never flipped, and the second run
replaced this file's first explanation of why: the pane it would flip in holds
no rows at all. Nothing here was reached through `pyguitest`'s own AX read path,
because there is not one yet: the observers are scratch PyObjC calls, which is
also what makes the window-title finding below worth recording -- an eventual
`macos` backend can have it.

Two properties of the machine belong next to those grants, because together they
make "three of four" a weaker claim than it looks. Its System Integrity
Protection is in a custom configuration -- `csrutil status` answers `unknown
(Custom Configuration)` with `NVRAM Protections: disabled` -- so it is not a
stock Mac and this file does not treat it as one. And the rows respond to an
*identity*, so switching them on widened what remote access to that box means:
anything reached over SSH there inherits Accessibility, event posting and input
monitoring for as long as the `sshd-keygen-wrapper` row is on. `tccutil reset
Accessibility` is what undoes it.

What the SSH run settles, in the probe's own terms:

- **The Darwin branch of `detect()` is the branch a real Mac takes** --
  `session_type darwin (macOS 26.7)`, `compositor quartz`,
  `tools screencapture` -- and `python -m pyguitest doctor` exits 0 there.
- **Both frameworks in `_macapi` dlopen although neither file exists.**
  `ls -l` on the two paths `_FRAMEWORK_PATHS` names answers "No such file or
  directory" on this machine, and the probe prints both loaded, so the dyld
  shared cache is what resolved them. "The file itself is usually not on disk
  since Big Sur" is measured rather than transcribed now, and the
  `ctypes.util.find_library` fallback is not the route that worked -- it names
  the same missing path.
- **`platform.mac_ver()` answers with the marketing version**: 26.7, on a kernel
  that calls itself Darwin 25.6.0, which is the `major - 9` arithmetic this file
  already recorded as dead.
- **The four preflights answer rather than raise**, all four `False`, and
  `screencapture` is refused *before* it runs, in agreement with the preflight
  that preceded it. Each of those is a ctypes binding detail -- a framework path
  or an `argtypes` list -- and a fake `Quartz` never sees one.
- **The PostEvent note reads on a Mac the way it now has to.** The corrected
  tree prints a note that names Accessibility as the pane the grant is filed
  under, says the grant is made by hand, and claims no prompt; the text it
  replaced sent a reader looking for a dialog this machine does not show.

### What the grants changed, on the same machine, the same day

- **Accessibility is the grant that mattered, and two more followed from it.**
  `accessibility_trusted()` flipped to `True`, and `post_event_allowed()` and
  `listen_event_allowed()` flipped with it without either of those panes being
  touched. tccd's log states the reason a dozen times over: `Evaluated composed
  authorization from kTCCServicePostEvent to parent service
  kTCCServiceAccessibility: Auth:Allowed (System Set)`. So this file's own
  earlier correction needs correcting in turn: PostEvent is granted by hand,
  yes, but the hand is on the Accessibility toggle and PostEvent is *composed*
  from it. Nothing prompts for PostEvent, and nothing has to. What the second
  run added is that the chain is three services deep rather than two -- the same
  request logged `Evaluated composed authorization from
  kTCCServiceListenEvent to parent kTCCServicePostEvent: Auth:Unknown (None)`
  immediately before the hop above answered. `Unknown` there is the
  intermediate hop finding no row of its own and deferring upward, which is why
  the **Input Monitoring** pane reads `No Items` on a machine whose
  `listen_event_allowed()` answers `True`.
- **The grant is scoped to the identity the request is attributed to, and that
  identity is the session's rather than the interpreter's.** The requests that
  succeeded are logged with both halves of the chain, kept apart:
  `AttributionChain: responsible={identifier=com.apple.sshd-keygen-wrapper,
  responsible_path=/usr/libexec/sshd-keygen-wrapper,
  binary_path=/usr/libexec/sshd-session},
  accessing={identifier=org.python.python, ...}`, answered `ReqResult(Auth
  Right: Allowed (System Set), promptType: 1, DB Action: None)`. Python is the
  *accessing* process; its path appears nowhere in the responsible entry, and
  the row that answered is the one filed under
  `/usr/libexec/sshd-keygen-wrapper`. The identification is worth stating,
  because the process is not named that on the box: macOS 26 runs the session's
  worker as `sshd-session: <user>@notty` while the identifier TCC files it
  under stays `com.apple.sshd-keygen-wrapper`.
- **The same machine, the same user, the same interpreter, four answers
  `False`.** A `LaunchAgent` in `gui/501` running the same `.venv` Python as the
  SSH session, whose responsible process is `launchd`, answers `False` to all
  four preflights. So the three `True`s are not a switch that was flipped for
  the machine: they come from a row that names the SSH session's responsible
  identity, and a process launched by anything else gets none of them. The
  console session agrees from the other side -- a Terminal window in the
  machine's own GUI session answered `True` to the same three preflights, the `Terminal`
  row doing the work there rather than a second machine-wide setting.
- **The recorder's tap is permitted, not merely predicted.** The preflights are
  `CGPreflight*` calls, so the second run created the objects themselves:
  `CGEventTapCreate` returned a live tap for the listen-only mask *and* for the
  active mask, both released immediately afterwards. That closes the question
  ADR 004 §6 carried about which service the recorder's tap is gated on -- it
  asks `kTCCServiceListenEvent`, whose authorization composes up the chain
  above and needs no row of its own.
- **No TCC prompt can be raised on that route, which is why the row is switched
  on rather than answered.** `tccd` computes `promptingPolicyForIdentity:
  accessingService:withAttributionChain: → promptPolicy = 3;
  isApplePlatformBinary = 1` for the responsible process and answers `Denied
  (System Set)`. Putting the same process into the console session with
  `launchctl asuser 501` changes nothing -- also tried, for exactly this reason
  -- because the attribution chain is unchanged. The row that does answer
  arrived by the one route left open to it: the Accessibility warning, recorded
  in `com.apple.universalaccessAuthWarning` with
  `/usr/libexec/sshd-keygen-wrapper`,
  `/System/Applications/Utilities/Terminal.app` and `com.apple.Terminal` among
  its entries. That warning is raised by the Accessibility API rather than by
  tccd's prompt machinery, which is why the two paragraphs do not contradict
  each other.
- **Where these lines can be read, and where they cannot.** `tccd`'s persisted
  log carries none of it: a 24-hour dump of it contains no `sshd`, no
  `ssh-keygen` and no `python`, and the per-request entries it does keep are
  redacted to `<private>`. The attribution and composition lines above come
  from `log stream --level debug --predicate 'process == "tccd"'` while the
  request is being made, which is the instrument any later attribution question
  needs.
- **The typing half, measured.** With PostEvent composed from Accessibility,
  `type_text` delivered
  `abcXYZ 0123456789 !@#$%^&*()_+-=[]{}|;:',.<>/?` exactly and `é€→中` exactly;
  `type_text("one\ntwo")` and `send_keys("one~two")` both produced two lines;
  `left` then `delete` removed the last character; `right` before typing
  appended; a held `shift` across four `left`s selected exactly those four
  characters and `delete` removed them. Two anomalies in the first pass were
  both the instrument rather than the code: a leading character arrived
  capitalized because TextEdit capitalizes automatically, and a stray extra
  character came from reading the document before the previous edit had
  settled. Reading back after every single call removed both.
- **`scroll`'s sign is settled and needed no change.** `scroll(dy=5)` moved a
  TextEdit document toward its start and `scroll(dy=-5)` toward its end, read
  off the window's *vertical* scrollbar (`1.0 → 0.9238`) and its
  `AXVisibleCharacterRange` (`400 → 368`), with `dy=±20` moving proportionally
  and `dy=-20` correctly doing nothing at the bottom. A hand-built
  `CGEventCreateScrollWheelEvent` with the same wheel value moved it the same
  way. Two things about getting that reading took a second attempt: scroll
  events go to the window *under the pointer* rather than to the focused app,
  and a TextEdit window has two scrollbars, of which watching the horizontal
  one reports "no movement" for a document that scrolled perfectly.
- **`move_mouse` lands in the space `CGEventGetLocation` reads.**
  `move_mouse(640, 450)` then a direct read answered `(640.0, 450.0)`, and
  `move_mouse(541, 474)` answered `(541, 474)`. No grant is involved, which is
  the ADR's claim and now a measurement rather than a hope.
- **The AX read path works from an SSH session once Accessibility is granted,
  and window *titles* need Screen Recording.** `AXIsProcessTrusted()` answered
  `True`; `AXUIElementCreateApplication` plus `kAXWindowsAttribute` returned
  windows with readable titles and children for Terminal; and the same walk
  found the `AXTextArea`, its frame, and the document's own text, which is what
  every check above was read through. `CGWindowListCopyWindowInfo` answered
  *without* ScreenCapture with owner names and window numbers intact and every
  `kCGWindowName` `None` -- the same gate as the capture refusal below, seen
  from the other side. An eventual `macos` backend's window listing depends on
  a grant for exactly that reason.
- **Screen Recording did not flip, and the pane it would flip in is empty.**
  `screencapture -x` refuses (`could not create image from display`, exit 1)
  and the preflight still answers `False` with `ReqResult(Auth Right: Unknown
  (None), promptType: 1, DB Action: None, UpdateVerifierData)` -- `Unknown`
  rather than `Denied`. This bullet's first version read that as a row that
  could have matched and did not, and blamed the verifier tccd computes; the
  panes say otherwise. Read back through the Accessibility API, **Screen
  Recording** and **Input Monitoring** both list `No Items`, while
  **Accessibility** lists `AEServer`, `sshd-keygen-wrapper` and `Terminal` with
  their toggles on, and **Full Disk Access** lists `siriactionsd` and
  `Terminal`. There is no row in the capture pane for an attribution mismatch
  to be about, and no prompt can offer one, so the missing grant is an absent
  row rather than a mismatched one.
- **The live container is not the runner's.** This run is Python 3.13.15
  (python.org installer, x86_64) with the grants above; the `macos` job pins
  **3.12** on arm64 and grants nothing, so it reaches `tests/test_macos.py`'s
  live class only as skips. Both facts are in that job's own comment now,
  because a green run there and this run here are not evidence of the same
  thing.

The `macos` job in `.github/workflows/ci.yml` runs the same probe on a runner,
where the same five things are true and nothing else is: a runner grants
nothing, shows no window and has no GUI session, so it neither replaces this run
nor extends it. It stays advisory until a run of it has been watched green once.

That leaves the following transcribed from documentation and **not confirmed**,
each a candidate for the first run that can hold a grant:


- ~~**The `screencapture` argv beyond acceptance**, `-x` / `-R x,y,w,h` /
  `-l <CGWindowID>`: transcribed from the man page, and the most a run without
  the grant can show is that the tool *parses* them. It refused both forms --
  `could not create image from display`, `could not create image from rect`,
  exit 1, no file written -- which is the refusal the preflight in front of it
  predicts rather than an argument error. Whether a crop covers the right
  pixels is still unmeasured, and `-l` has not been run at all.~~ **Closed
  2026-09-27**, once Screen Recording was granted: all three forms write real
  files, a crop covers the pixels it was asked for and silently clamps at the
  screen edge, and `-l` is the window's own pixels at exactly `geometry()`'s
  rectangle -- see "macOS: `screencapture -l`, measured with the grant in
  hand" below. The run found the bug it was for: without `-o` the image is 68
  pixels wider and taller than `geometry()` on the window it measured.
- **The `kVK_*` table, for the keys a document can show.** `left`, `right`,
  `delete`, `forwarddelete`, `return` (through `send_keys("~")`) and the
  modifier keys have now been posted into TextEdit and read back, and each did
  what its name says. The rest of the table is transcription in the way that
  matters: `f1` and `f12` change the display or the volume on a Mac with the
  standard keyboard settings, so checking those keycodes by pressing them is a
  side effect this file will not cause. Posted without error is not verified.
- **`CGEventKeyboardSetUnicodeString` with a Python `str`, and a bare newline
  through it: both measured.** PyObjC accepted the string; `é`, `€` and `中`
  arrived as themselves; `type_text("one\ntwo")` produced two lines. So
  `send_keys("~")` is a convenience here rather than the only route to a line
  break, and the parameter being `UniChar *` is not a problem PyObjC leaves to
  the caller. The astral-plane case `_utf16_units` exists for is still
  unit-tested only -- the live run typed nothing outside the BMP.
- **`POINTER_QUERY` is refused by `macquartz` even though the call works.** The
  module-level `pointer_position()` answered exactly, with no grant at all, and
  the backend deliberately does not declare the capability: ADR 004 §6 assigns
  it to the AX backend, which is not written. So `gui.pointer_position()` raises
  on a real Mac today, with `[ no]` sitting in a tier whose description says
  "deliberately prevented" -- the reading the ADR already called odd, now
  measured rather than noticed. `tests/test_macos.py` pins the split.
- **Screen Recording, and the two routes that would test it.** The first
  version of this item said a pane row filed against
  `/usr/libexec/sshd-keygen-wrapper` "does not satisfy Screen Recording, because
  the verifier tccd computes comes from the interpreter's binary path instead".
  The evidence above retires that reading: over SSH the interpreter is the
  *accessing* process and the row that counts is the session's, which is the row
  that answers three of the four. So the capture grant is untested rather than
  impossible, and there are two ways to test it. One is a Screen Recording row
  for `/usr/libexec/sshd-keygen-wrapper`, added by hand in that pane, with the
  caveat that the picker will not reach inside a framework `.app` -- which is
  what the `~/Desktop/python-psf` symlink was made for before the add was
  abandoned. The other is the GUI session, where the responsible app is the
  terminal or the IDE: `Terminal` already holds Accessibility and Full Disk
  Access on this machine, the picker accepts an application bundle, and that is the
  case `docs/install.md` describes. The second is the cheaper of the two, and
  neither has been run.
Still to be built, and so not listed above: the AX-to-CGWindowList join as
this package's own code, and the permission-dependent capability set of ADR 004
§6. The AX read path itself is no longer on that list -- it landed the same day,
and the next section is its run.

## macOS: the `macos` backend, run live through the AX read path (2026-09-26)

**The half ADR 004 called its largest single unknown has now run, and every
question that run was written to answer has an answer.** `backends/macos.py` is a
`MacosBackend` at priority 90 -- elements, element actions, element geometry,
window listing, window placement, screens -- plus a synthetic desktop root, a role
table and an action table. It is exercised by `tests/test_macos_backend.py` (128
tests, fake-driven, so they run on Linux CI) and on the same macOS 26.7 Mac the
section above describes, reached over SSH with Accessibility granted, against the
real desktop: Terminal, TextEdit with four documents open, a first-run installer
panel, the Dock, the menu bar and two dozen helper processes.

The runs were **read-first**: no window was raised to make a measurement. The one
exception is the write round trip below, which moves and resizes a window that was
already open and puts it back where it started.

What the run settles:

- **`windows()` reports exactly the windows a person can see.** Six of them:
  Terminal's, TextEdit's four, and the installer panel -- each by its real title,
  `pyguitest — caffeinate -dis -t 14400 — 120×30` and `live_doc4.txt` downward.
  Getting there took the join, and two measurements decide its shape.
  `kCGWindowListOptionAll` names **50** windows, 36 of them at layer 0, and 21 of
  those layer-0 entries are helper surfaces: 1280×30 strips shaped like menu bars,
  64×64 cursor views, 14×14 widget views, a 500×500 `loginwindow`. **Layer alone
  over-reports.** Fifteen entries carry `kCGWindowIsOnscreen` at all and the
  on-screen ones include the Dock (layer 20), the menu bar (layer 24) and Control
  Center's widgets (layer 25). **On-screen alone over-reports too.** The pair -- on
  screen *and* layer 0 -- is exact, and is what the backend filters on.
- **Window titles come from AX, not from CoreGraphics, and that is a grant
  finding rather than a preference.** One of the fifteen on-screen entries had a
  non-empty `kCGWindowName`, and it was the Window Server's own menu bar. Every
  other name is withheld without the Screen Recording grant, so on a Mac holding
  only Accessibility the `kAXWindowsAttribute` read is the *only* source of a
  title. The join matches an AX window to its window-server entry by process and
  by rectangle, and the two agree exactly: Terminal at `153, 79, 877×499` both
  ways.
- **One direction of the join is not total, and the code tolerates it.** The
  Window Server's own pid answers `-25204` (`kAXErrorCannotComplete`) for
  `kAXWindowsAttribute`; Dock and Control Center answer with zero AX windows;
  Finder answers with an **`AXScrollArea`** where its windows should be, and its
  title reads `-25212` (`kAXErrorNoValue`). A malformed AX list has to degrade to
  an empty title rather than to a wrong one, and a fake-driven test pins exactly
  that Finder case.
- **The system-wide element is not a tree, so the root is synthetic.** Measured: it
  publishes exactly four attributes -- `AXFocusedApplication`,
  `AXFocusedUIElement`, `AXRole`, `AXRoleDescription` -- and answers
  `kAXChildrenAttribute` with `-25205` (`kAXErrorAttributeUnsupported`). So
  `root_element()` is a `desktop frame` whose children are the applications that
  answer `AXApplication`, built from the window server's pids. The live run found
  **15** of them, including Dock, Control Center, Spotlight, `loginwindow` and
  several XPC helpers -- the last of which is the point: the button in a Save panel
  lives in `com.apple.appkit.xpc.openAndSavePanelService`, not in the application
  that opened it.
- **`kAXFocusedApplicationAttribute` is not reliable enough to build
  `active_window()` on.** From the same shell against the same desktop it answered
  `err=0` with Terminal's pid on one run and `-25204` on the next. So the ordering
  comes from the window server's on-screen list -- which *is* front to back, and
  demonstrably so: in the all-windows enumeration Terminal's window sat behind
  TextEdit's four, and on screen it was in front of them, which is what the desktop
  showed. The first entry of that list is `active_window()`, and `window_at()` for
  the centre of the front-most window returned that same window.

### What the AX read path costs, and what it cannot do

- **A whole-desktop search costs under a second.** 43 push buttons in 0.59 s, five
  text areas in 0.62 s, in-process on the machine. That is the number `_MAX_NODES` is a
  budget against rather than against a hang, and it is much smaller than the
  1.83 ms-per-node figure above would suggest: those calls each paid a round trip
  over SSH, and the search does not.
- **A breadth-first walk of Terminal's window cost 17 nodes, depth 4, 0.031 s**
  -- 1.83 ms per node over SSH. That is ADR 004's "deep-tree cost", which was
  unmeasured when the ADR was written.
- **AX has no search, and the walk is the API.** `AXUIElementCopyAttributeValue`
  reads one attribute of one element, so `find_elements` is a breadth-first walk
  with a depth ceiling and a node budget. Measured against a real window
  (`live_doc.txt`): 8 children -- a scroll pane, four push buttons, an image -- and
  a search for `push button` inside it returned 8, by translated role, with
  `Element('push button', 'Edited')` among them.
- **`AXUIElementCopyElementAtPosition` answers, cross-session, and its rectangle
  is a document's rather than a viewport's.** The deepest element at (640, 400) was
  an `AXTextArea`, pid 690, `visible` True, `enabled` True, `alive` True, `focused`
  True, `actions` `[]`, and the document's own text in `text` -- and its `extents`
  were `(154, -6638, 860, 7217)`. A rectangle from `extents()` can therefore be far
  larger than the screen with its centre off it, which is worth knowing before
  aiming a click at one.

### The writes, the two bugs the run found, and what is still open

- **The window writes work, and one platform behaviour is worth recording.**
  `move_window` and `resize_window` write `kAXPositionAttribute` and
  `kAXSizeAttribute` through `AXValueCreate`, with no pointer involved. A TextEdit
  window moved `+20, +20` and back, and resized `-40, -40` and back, reading back
  each time exactly what was asked for. **A Terminal window refused the same
  resize without an error**: it resizes in whole character cells, so a one-point
  change is accepted by AX and then rounded away by the application. That is the
  application's behaviour rather than the backend's, and it is why the write tests
  use a document window.
- **A window write invalidates the join, and finding that was the run's job.**
  `move_window` succeeded and the `resize_window` immediately after it failed with
  *"no AX window matches its handle"*: the cached CoreGraphics rectangle predated
  the move, so the frame match looked for the window where it no longer was. The
  fix drops both cached enumerations on the way out of a write, plus a tolerance of
  a point or two for the gap between an AX write landing and the window server
  reporting it. `tests/test_macos_backend.py` pins both halves.
- **`ApplicationServices` publishes no `kAXActionNamesAttribute`.** Reading
  `actions` the way AX's attribute documentation describes raised `AttributeError`
  on every element that had any; `AXUIElementCopyActionNames` is the call. Every
  other `kAX`/`kCG` name in the module was then checked against the real bindings
  -- 41 names -- and that one was the only absence. The constants it *does* publish
  are the ones a reader would check: `kAXPressAction`, `kAXRaiseAction`,
  `kAXShowMenuAction` and the rest are there under their own names.
- **`raise` is the one action measured end to end.** Terminal's window reports
  `actions` as `['raise']` and `do_action("raise")` performed it; TextEdit's
  title-bar button reports `['click']` -- the translation of `AXPress` -- while
  `is_ancestor_of` walked from that button up to its window, answering `True` from
  the window down and `False` back up.
- **`screens()` reports DPI/96, and a virtual display reports a DPI below 96.**
  One display: 1280×800 points and 1280×800 pixels, mode 1280×800, main, and
  `scale` **0.75** -- the physical size the machine reports works out to 72 DPI. The
  convention answering honestly is worth a line because 0.75 looks like a bug until
  the arithmetic is done. **Re-measured 2026-09-26, after this raised on a real Mac:**
  a later tidy-up had put a `CGGetActiveDisplayCount()` in front of the list call, a
  function CoreGraphics does not have, so every `screens()` on a Mac was an
  `AttributeError` while this file's own numbers said otherwise and the fake in
  `tests/test_macos_backend.py` answered the invented name happily. pyguitest-recorder's
  live macOS `Recorder` run is what surfaced it -- its environment block read
  `capability probe failed: CGGetActiveDisplayCount` -- and the fix asks
  `CGGetActiveDisplayList` for a maximum instead, which is how the count was obtained
  when the numbers above were first measured: `Screen(0, 1280x800, 0.75, 'main')`,
  38 ms. The lesson is ADR 004's, one layer down: a fake that supplies what the real
  binding does not have turns a live failure into a green CI run, which is why the
  module now has a test that reads its own source for `self._quartz.<name>` calls
  outside `_QUARTZ_NEEDED`.
- **`pointer_position()` needs no grant, and this backend is where that
  capability lives.** ADR 004 §6 assigned it here and `macquartz` deliberately does
  not declare it; the live pointer read answered `(946, 3)`, and
  `connect(backend="macos")` reports `POINTER_QUERY` as supported on a machine
  whose only grant is Accessibility.
- **The whole way through works from `connect()`.** `pyguitest.connect(
  backend="macos")` on that machine selected `MacosBackend`, reported 14 capabilities,
  listed 6 windows and 1 screen, answered the pointer read, returned the desktop
  root, and `gui.root_element().child(role="window", name="live_doc.txt")` found
  the real TextEdit window through the session's own element API.

What this run does **not** settle, and what is therefore still open:

- **Screen Recording has not been granted on any Mac** -- closed 2026-09-27,
  see "macOS: closing four open items" below.
- **The clipboard is untouched here** -- and this bullet's own claim, that
  `clipboard.py` owned `pbpaste`/`pbcopy` on a Mac, was wrong: nothing was
  registered and the capability was missing outright. Closed 2026-09-27, see
  "macOS: the clipboard, live — and the trap that was in probing it" below.
- **`AXObserver`, and therefore `WINDOW_EVENTS`, is not implemented.** It is the
  phase after this one, and `wait_for_window` on a Mac still has nothing under it.
- **Selection and disclosure state were read off synthetic trees, not a real
  one** -- closed 2026-09-27, see "macOS: closing four open items" below.
- **`INPUT_STATE_QUERY` (`is_key_pressed`/`is_button_pressed`) is not
  implemented.** `CGEventSourceButtonState`/`KeyState` would be the route, and
  nothing in this phase needed them, so they are absent rather than guessed at.
- **The quarter-second cache on the window-server lists is a design choice rather
  than a measurement** -- closed 2026-09-27, see "macOS: closing four open items"
  below.

## macOS: `macquartz`, run live through an event tap on the same machine (2026-09-26)

The other half of the platform, measured the same day and on the same machine, with
pyguitest-recorder's CGEventTap backend listening in a second process over SSH. Two
things were being asked: whether a *replayed* key arrives as the key that was
recorded, and whether the key names a recording writes are names this package can
press.

**Setup, because the arrangement is most of the result.** A listen-only tap at the HID
tap skips the events of the process that installed it, so the events have to come from
somewhere else: a child process driving `macquartz` directly, with the tap in the
parent translating what arrived. Nothing was clicked, and the only chord posted was
Command+M, so the run could not open anything on the desktop it was measuring.

- **The key names a recording emits now resolve, and the flag follows them.**
  `press_key("Super_L")`, `press_key("a")` and their releases produced four translated
  events, and the `a` arrived as `kCGEventKeyDown` with flags `0x20100000` -- Command
  set. That flag is the fix being visible from outside: the held-modifier set is keyed
  by `macquartz`'s own names, so a `Super_L` that resolved its keycode but not its held
  entry would have posted the Command key and then sent a bare `a`. Recording the
  window server's own `kCGEventFlagsChanged` for it was the other half: before the
  keysym table, `Super_L` raised rather than resolving at all.
- **A posted modifier press carried no flag, and a tap read it as a release.** The
  measurement that found the bug: the same four `CGEvent`s, posted by hand with
  `kCGEventFlagMaskCommand` stamped on each, arrived as `flags=0x20100000` -- and the
  first of them translated to `key_press Super_L`. Posted by `press_key` as it was,
  that event arrived as `flags=0x20000000` and translated to `key_release Super_L`,
  because a flags-changed event says press-or-release in its flag set and nowhere else.
  So a replayed `Command+S` captured as *release* Command, press s: a chord with no
  press in it. Fixed by recording the modifier as held before its own event is built;
  the chord now captures as `key_press Super_L`, `key_press a`, `key_release a`,
  `key_release Super_L`, which is what the hand-built sequence produced all along.
- **The window server passes a posted event's flag set through rather than recomputing
  it.** This is the fact the fix rests on, and it is the reason a synthetic press has to
  claim its own flag: the tap is handed what the poster wrote. It also means the
  bit macOS uses for "the left command device is down" cannot stand in for
  provenance -- see below.
- **`0x20000000` is ambient, not a synthetic-event marker.** Every tapped event carried
  it, including a `CGEventCreate(None)` that was never posted and events posted by
  another process. It was the one flag on the first probe that had no explanation, and
  the explanation is that it is always there.
- **`injected` has nothing to read on macOS, and that is now measured rather than
  assumed.** Every event arrived with `injected=False`, including events this
  machine's own desktop had just been handed. The fields that *do* differ are about
  who sent an event rather than how: `kCGEventSourceUnixProcessID` named the posting
  process, and an `0xDEADBEEF` set into `kCGEventSourceUserData` survived to the tap.
  Neither is a synthetic bit, and on hardware both are 0 or the session's own id.
- **`osascript` is not a route to the tap, and that is worth knowing before blaming the
  tap.** System Events posting `key code 0` produced *no* tapped event at all, where
  the same key posted through `CGEventPost` at the HID tap produced one: the
  AppleScript route delivers to the target process rather than through the HID stream,
  so a tap never sees it. Anything measured with `osascript` as the source would have
  looked like a broken capture.
- **`CGEventKeyboardGetUnicodeString` marshals as `(length, text)`.** `(1, 'a')` for a
  letter and `(1, '\x7f')` for the forward delete -- keycode 117, which is X11's
  `Delete` and this package's `forwarddelete` -- so the recorder's `_text` unpacking is
  right and its fold-to-`""` stays a belt rather than a load-bearing guess.
- **A tap is told when the window server switches it off, and the notification is
  teardown noise in practice.** `kCGEventTapDisabledByUserInput` (`0xffffffff`;
  `...ByTimeout` is `0xfffffffe`) arrived once per live run, always after `stop()` had
  disabled the tap itself, with every posted event already delivered -- 48 of 48 across
  a three-second gap between two bursts. A 1.5 s callback, which is what the timeout is
  charged against, produced no notification at all: a listen-only tap is never waited
  on. So the recorder now puts a tap back only while a run is live, which is the guard
  the measurement buys.

What it still does not settle: **no human's own keyboard or pointer has been through
the tap.** Every event above was posted, which is not the same as arriving from HID --
provenance fields and the modifier-flag behaviour are exactly where the two could
differ, and hardware is the one source a posted event cannot stand in for. Nothing has
generated a script *from* a Mac either: the tap's translation was read directly rather
than through a `Recorder` run.

## macOS: a `Recorder` run against a live desktop, and its replay read back (2026-09-26)

**Both gaps the section above names are closed, on the same machine and the same day.** A script
has now been generated *from* a Mac, and what that script did when it ran was measured from a
second process rather than assumed: a child posting through `macquartz` drove a real desktop
(TextEdit with a document open), `pyguitest-recorder` captured it through its tap, generated a
98-line script, and that script was then replayed unmodified while a second recorder captured
what the replay put on the wire. What that says about this package:

- **`connect(backend=["macquartz", "macos"])` is the right call on a Mac, and a generated
  script has to name it.** A bare `connect()` answers with the Accessibility read path, whose
  band ordering is deliberate: `macquartz` is `opt_in`. The replay's own
  `require(KEY_EVENT, POINTER_BUTTON, POINTER_MOVE, POINTER_SCROLL, TEXT_ENTRY, TIMING)`
  passes once the list is named, and the script fails it -- before posting a key -- when it is
  not.
- **The replay's input arrived exactly as posted, read by an independent tap.** 141 raw events
  from the replay against the 113 the recording of the same actions produced, and the
  *semantic* content is identical: 35 events either way, and two generated scripts that differ
  only in `gui.wait()` values (13 lines: one pause the replay's tighter pacing did not
  warrant, five waits off by 0.01-0.02 s) plus the header's timestamp.
- **`scroll` signs survive the whole loop, in both directions.** `gui.scroll(dy=-3)`,
  `gui.scroll(dy=5)` and `gui.scroll(dx=3)` replayed to exactly three scroll events carrying
  `(0, -3)`, `(0, 5)` and `(3, 0)` -- the same numbers, in the same order, as the recording.
  That is `kCGScrollWheelEventDeltaAxis1`/`2` passed straight through by *both* the recorder's
  tap and this backend, which is the property a replayed scroll depends on.
- **`drag` is a press, an interpolated path and a release.** `gui.drag((454, 204), (554, 234))`
  posted a `button_press` at the origin, 38 `motion` events, and a `button_release` at the
  destination. The recording of the same drag, posted by hand in five steps, has 7 motion
  events -- the analyzer folds both into the one call, so the interpolation count is this
  backend's business and nobody else's.
- **`send_keys` chords decompose into modifier transitions, and they reorder.** `^(a)`,
  `%(+({Up}))` and `%(^(+(a)))` all arrived with the right key and the right flag set; the
  *order* of the `kCGEventFlagsChanged` events differs from the recording's, which posted each
  modifier separately, and the tap reports the window server's order rather than the poster's.
  Nothing downstream cares, because the flags present on the key event are what a chord is read
  from.
- **`type_text` is layout-independent, and that is now measured from the receiving side.**
  `CGEventKeyboardSetUnicodeString` on a keycode-0 event arrives at a tap with the right
  character in `CGEventKeyboardGetUnicodeString` and the ANSI `a` as the keycode -- so the
  replayed `type_text('abc def')` reads `key_press 'a' 'b'`, `'c'`, `' '` ... The text is what
  a script is regenerated from, which is why the second script says `type_text('abc def')`
  too. Whether the *application* inserted the characters is still not measured here: the run
  below left TextEdit behind a modal alert, so the document's own content was never read back
  -- see the note at the end.

**What that run did not settle, and one thing it found instead.** The desktop it drove was
TextEdit, whose document file the harness rewrote between passes; TextEdit answered with a
modal "could not be autosaved; the file has been changed by another application" alert, and
the axis read back afterwards was `focused() == Element('dialog', 'alert')` with
`element_at(454, 204)` answering that alert's own `label` -- which is this package's AX read
path resolving a live dialog from a coordinate, and also why application-level delivery of a
replayed `type_text` stays unmeasured. **And a capability that macOS simply does not have here:
`CLIPBOARD`.** `Session.get_clipboard()` raises `CapabilityUnsupported: CLIPBOARD is
unsupported on macquartz+macos: no member backend provides it` -- neither backend implements
the pasteboard, so a script that copies and pastes, or asserts on the clipboard, is not
portable to a Mac yet. It is a gap rather than a bug, and it is the one capability in this
package's vocabulary with no macOS implementation at all. Closed 2026-09-27: it was a gap
that also turned out to be *reachable*, through `pbcopy`/`pbpaste` — see "macOS: the
clipboard, live — and the trap that was in probing it" below.


## Windows 11 (build 26200): the route a combo box click had none of (2026-09-26)

Run through pyguitest-recorder's `scripts/win32-live-capture-check.py`, which is the
Windows counterpart of `live-capture-check.py`: it opens a real native probe window on a
real desktop, drives it with this package's own injected input, records the whole session
through a real `SetWindowsHookExW` hook, generates a script from it, and then replays that
script into a fresh probe window and reads the result back. Two runs, each with
`--save-session` so the recording survives as JSON rather than only as the script it
produced -- 156 raw events and 58 normalized ones, resolving the probe window's whole
control set (entry, both title-bar buttons, four page tabs, the combo box and one of its
items, a check box, a right click, Escape, scrolls, a double click, both radio groups and
three tree rows).

**The finding, and it is this package's.** The replay stopped at
`gui.dropdown("clicked 4").click()` -- the recorder's own rendering of a real click on the
probe's Win32 combo box -- with `CapabilityUnsupported: the do default action pattern
failed on this element: (-2146233079, None, (None, None, None, 0, None))`, at the same
line in both runs. `0x80131509` is .NET's `InvalidOperationException`, which WinForms'
`AccessibleObject` raises from the members it declares no action for: the element's own
`actions` list carries `do default action` (so the pattern probe answers) and the call
then fails. `click()` is documented to stop rather than fall through when a pattern is
offered and refuses, so the ladder had no route left -- a combo box publishes
`ExpandCollapsePattern` and none of the three routes this backend walked.

**What changed.** `uia._CLICK_IS_AN_EXPAND` names combo box as the one role whose click is
tried through its own ExpandCollapse *before* the MSAA shim, toggling in the direction its
state reads. A tree item publishes the same pattern and its click means *select*, so it is
deliberately not in the set, and a combo box with no ExpandCollapse still reaches the shim.
Five tests pin that ladder, one of them asserting the tree item is left alone.

**Re-run, same day, same box: the replay passes that line** and continues through the
recorded sequence. It then stops further in, at
`gui.element(role=Role.TEXT, name="Gamma").click()` -- a `SysListView32` cell whose *only*
advertised action is that same legacy shim, which this time really declares none, so there
is no accessible action to name and the recorded click had to stay a coordinate in the
first place. The measured distinction that makes it worth writing down rather than papering
over: the probe's *entry* is shim-only too, and its shim works (`DoDefaultAction` on an
EDIT control takes focus), so this is not "the shim is useless", it is "the shim's fidelity
varies by control and cannot be asked in advance". The recorder's half of that -- what to
render for an element whose only action is the shim -- is in its own
`docs/developers/status.md`, and nothing in this package is waiting on it: the honest
renderings there are an element call that raises a typed error or a coordinate, and both
already exist.

**Two things that run found in the check itself**, both fixed in the recorder that day: the
script's 90-second watchdog fired *during* the ~92-second drive, so the last click never
reached the hook -- and the report blamed the generator for a missing element three steps
later rather than saying the capture had been cut short; and none of the JSON was kept, so
the raw stream, which is what told the two apart, could not be read afterwards. The check
now runs with a 180-second backstop that reports itself, and `--save-session` keeps the
recording. A third run after both fixes confirms them (`validate` clean, no watchdog line,
the recording's last click present, and the script's own check for the nested tree item
passing) but failed earlier in its replay for a different reason worth knowing: the check
is **not hermetic** -- the hook sees the whole desktop -- so a stray window the drive's
pointer passes over lands in the generated script, and that run's script began by matching
an editor window open beside the probe whose title then changed. The recorder noted it on
the recording and the script's docstring now says to close what should not be recorded;
the probe's own steps are still what the check verifies.

**Reviewed in that JSON, and left as they are.** The combo box's name comes out
`"clicked 4"` because UIA computed a label for an unlabelled control from the nearest
static -- the probe's own status label, whose text changes as the recording runs. That is
the probe window's doing (label your controls; the recorder's `docs/testable-guis.md`
exists for it), not a resolution bug. And the click on the combo's own dropdown item, and
the one on a submenu item, both resolve to coordinates: the popup has closed by the time
the press is consumed, which the recorder's resolver already documents at length and
handles with a remembered popup layout on Linux -- on Windows it relies on UIA
hit-testing popups itself, which cannot see one that has already closed. Both replays
landed, as coordinates do when the window is where the script expects it.

**macOS, the same day, on the same machine as the runs above: no change, which is the point.**
The recorder's own round-trip check (record a posted sequence, replay it, record the
replay, compare the two event streams and the two generated scripts) reproduces the
pre-fix figures exactly -- 80 differing event lines and 23 differing script lines, against
80 and 21 before -- and both session JSONs carry `screens: [[0, 1280, 800, 0.75]]`, the
`DARWIN` session type, a capability list with no AT-SPI in it, and a resolved
`e2e_doc.txt` document text element with no Linux-only notes anywhere. The only note on
either recording is the known one about the recorder falling behind live input (5.6s, then
3.1s), which is `Session.focused()`'s 190 ms walk and is an open item in the recorder's
`docs/developers/status.md` rather than anything this change touched.

## macOS: closing four open items, on the same machine (2026-09-27)

Four things the sections above left open -- Screen Recording, the selection and
disclosure attributes, the window-list cache's staleness window, and whether a
replayed `type_text` reaches the application -- closed in one sitting, once
Screen Recording was granted by hand under System Settings > Privacy &
Security (added for both `/System/Applications/Utilities/Terminal.app` and
`/usr/libexec/sshd-keygen-wrapper`, the SSH session's own identity, which is
also what the other three grants already answer for). The screen had also
locked itself between sessions, which is its own finding: every app-activation
and keystroke attempt against a locked screen fails silently rather than
raising anything a caller could catch, because the events land on
`loginwindow` instead of the target application -- a `CGSSessionScreenIsLocked`
read off `CGSessionCopyCurrentDictionary()` is the one way to tell "nothing is
happening because the screen is locked" from "nothing is happening because
this backend is broken", and nothing in this package checks it today.

- **`SCREEN_CAPTURE` works end to end with the grant held.** `screencapture -x`
  now exits 0 and writes a real image (223 KB, not the empty black one a denied
  grant produces), `Environment.can_capture` answers `True`, and
  `pyguitest.connect().capture()` -- the composed session, not a bare backend --
  wrote a 265 KB PNG through `ToolCaptureBackend`. (That spelling is how the run
  was made and is kept as the record of it; `Session` stopped forwarding
  `capture` in 0.30.0, so the call to write today is
  `screenshot(path=..., window=..., region=...)`, whose parameter order differs
  -- name the arguments.) `require_screen_recording`'s
  refusal was exercised earlier on the same machine while the grant was still
  missing; this is the other side of that gate.
- **Screen Recording being granted is not the end of it: a fifth, session-level
  consent gate exists that none of the four TCC preflights `_macapi` asks about
  can see coming.** Partway through a later live session on the same machine, macOS
  raised a system dialog naming the SSH daemon itself rather than the Python
  interpreter or Terminal -- `"com.apple.sshd-session" is requesting to bypass
  the system private window picker and directly access your screen and audio.
  This will allow com.apple.sshd-session to record your screen and system
  audio, including personal or sensitive information that may be visible or
  audible.` -- with Allow and Open System Settings as the only two buttons, and
  no way to preflight or answer it without a human physically present to click
  one. This reads as a newer, session-level ScreenCaptureKit gate layered on
  top of the Screen Recording grant rather than a restatement of it: the row
  under Privacy & Security > Screen Recording was already on when this fired.
  Which capture call specifically triggers it is not yet isolated -- it was
  noticed rather than deliberately provoked -- so for now the honest claim is
  narrower than "granted once, done forever": a script driving a Mac
  unattended over SSH can still hit a prompt only a human can answer, even
  after every preflight in this file reports `True`.
- **The quarter-second cache's staleness window is bounded by 0.25s, measured
  from outside it.** `CGWindowListCopyWindowInfo` was polled directly (bypassing
  `MacosBackend` entirely) alongside `windows()`, every 50-70ms, while a new
  TextEdit window came up. Ground truth changed at t=1.39s; `windows()` kept
  answering the pre-change count through t=1.50s and had caught up by t=1.58s --
  a lag of about 0.19s, under `_SNAPSHOT_SECONDS` and never over it across the
  run. Window creation itself was the slow part here (1.39s on this machine,
  not the double-digit milliseconds a quick desktop click normally takes),
  which is what the first two attempts at this measurement got wrong: they
  read `windows()` at a
  fixed 50ms/400ms after opening a window and found no change either time,
  because the window did not exist yet at either checkpoint -- a cache
  cannot be caught stale by a state change that has not happened.
- **Selection and disclosure attributes are real, named, and read live off
  Finder's list view.** `~/pyguitest` opened in List View (`Cmd+2`) exposes an
  `AXOutline` of 23 rows; a row's own attributes include `AXDisclosing`,
  `AXDisclosedByRow` and `AXDisclosureLevel` (measured `False`, `None` and `0`
  for a plain, unexpanded top-level file), and the outline's own attributes
  include `AXSelectedRows`, `AXSelectedCells` and `AXSelectedColumns`. Setting
  is the surprise: `AXUIElementSetAttributeValue(outline, "AXSelectedRows",
  rows[:2])` returns `0` (success) but neither the outline's `AXSelectedRows`
  readback nor the row's own `AXSelected` changed -- Finder's outline advertises
  the attribute as settable and silently does not honour it. That is a fact
  about Finder, not about this package, and it is why `Element.select` (were
  one ever added) could not be built against `AXSelectedRows` alone without a
  live check finding this first.
- **A replayed `type_text` reaches the application, character for character.**
  `abc XYZ 0123456789 é€中` typed through `MacosBackend`/`macquartz` into a new
  TextEdit document, read back through the text area's own `AXValue`, matched
  exactly -- the accented letter, the euro sign and the Han character included.
  The only thing the previous attempt at this measurement left open was an
  autosave conflict from rewriting the same file externally between passes;
  this run typed into a fresh, untitled document nothing else touched, which
  is what closed it.

**Two things about driving a Mac live that are worth knowing before the next
session tries it.** `osascript`'s `tell application "X" to ...` is gated by a
fourth, separate TCC service -- Automation (`kTCCServiceAppleEvents`) -- which
was not among the four this package probes, and was not granted; every such
call hung for the ~2 minute AppleEvent timeout (`-1712`) rather than failing
fast. Driving another application from a live-check script should go through
`open` (Launch Services, ungated) plus this package's own keystrokes, never
AppleScript, unless Automation is granted too. And `open -n -a Name` starts a
*new process* every time rather than reusing the running one or opening a new
window in it -- eight stray TextEdit processes accumulated across one
afternoon of runs before this was noticed. Plain `open -a Name` is what the
rest of this package's advice already assumes, and is also what a script
needs to explicitly re-activate the target immediately before every keystroke
sequence: `CGEventPost` delivers to whichever application the window server
currently has focused, not to a pid, so an app that is merely *running* is not
enough.

One more platform fact, found while walking Finder's and TextEdit's AX trees
for the measurements above: `AXUIElementCopyAttributeValue(el,
kAXChildrenAttribute)` on an element whose role is `AXApplication` returns the
application itself as the first entry of its own children, ahead of the real
menu bar and windows. A naive recursive walk that does not skip it burns its
entire depth budget on the self-reference and never reaches real content --
which is exactly the shape of tree `MacosBackend.find_elements`'s ancestry
check already guards against (see the "one element could come back as a dozen
search matches" fix above), except this is that pathology occurring on a real
machine rather than only in an adversarial test tree.

## macOS: the clipboard, live — and the trap that was in probing it (2026-09-27)

`CLIPBOARD` was the one capability in this package's vocabulary with no macOS
implementation at all, and the paragraph two sections up says exactly that. A
paragraph one section *earlier* said the opposite — that "`clipboard.py` owns
`pbpaste`/`pbcopy` on a Mac" — and nothing behind it was true: neither name
appeared in `tools.CLIPBOARD_TOOLS`, so `supports(Capability.CLIPBOARD)` was
`False` and `get_clipboard()` raised, and the review that read the second
paragraph reported the feature as merely unvalidated rather than missing. Both
paragraphs have now been reduced to the one that was right.

The two tools ship with the OS at `/usr/bin/pbcopy` and `/usr/bin/pbpaste`, so
this is a tool-backed capability in the same shape as `screencapture` — nothing
to install, nothing to prefer it over, and therefore last in
`CLIPBOARD_TOOLS`. What the run settled, through
`examples/_clipboard_validate.py` (which now exits 1 on a mismatch rather than
only printing `False`, and takes its closing prompt's EOF as "done", so it runs
unattended over SSH):

- **Text round-trips byte for byte, and empty text stays empty.** The value
  came back identical for an ASCII marker, for
  `héllo — 日本語 ✅ 🎉` (29 UTF-8 bytes, no trailing newline either way), and
  for `""` — the empty case matters because `pbpaste` on a pasteboard holding
  nothing and a pasteboard holding an empty string both print nothing, and a
  write that turned `""` into `"\n"` would only show up here. A second write
  replaced the first, and writing again after the empty write recovered.
- **The value outlives the writer, without a daemon.** Dropping the session
  object, collecting, and connecting again still read the last value back, and
  ten write/read cycles in a row each saw their own value. That is a different
  mechanism from the Linux tools: `wl-copy`/`xclip` fork and stay resident to
  keep serving the selection (which is why `clipboard.py` devnulls their output
  and cannot use their exit status), where `pbcopy` writes into the user's
  pasteboard server and exits — measured here as the pasteboard surviving a
  process that had already terminated. `pbcopy` is therefore deliberately *not*
  in `_FORKS_ON_WRITE`, and it is the one tool whose stderr is still worth
  capturing.
- **`primary=True` is refused, not aliased.** A Mac has one pasteboard and no
  PRIMARY, so `get_clipboard(primary=True)` raises
  `CapabilityUnsupported: CLIPBOARD is unsupported on clipboard:pbcopy: this
  tool's platform keeps a single selection: macOS's pasteboard has no PRIMARY,
  and answering from the clipboard would be answering a different question` —
  the same choice `portal.py` makes, and for the same reason, because
  `Cmd+C`/`Cmd+V` and a middle-click paste genuinely are one selection here.
- **A plain `pyguitest.connect()` on a Mac offers it — not only a forced backend.** The
  default session on the same machine reported
  `macos+capture:screencapture+clipboard:pbcopy` with 18 capabilities and
  `Capability.CLIPBOARD in gui.capabilities` answering `True`, and the round trip went
  through that composed session rather than a `backend="clipboard"` connect. The
  user-facing diagnostic is safe too: `pyguitest doctor` — the command most likely to be
  run while something is on the clipboard — named the tool (`tools screencapture, pbcopy`)
  with a sentinel pushed by `pbcopy` beforehand still on the clipboard afterwards. That is
  `probe_version=False` doing what it exists for: one blank version column, and the user's
  clipboard intact.
- **Every `pbcopy` invocation rewrites the pasteboard, which is a trap this
  package had to be shaped around.** `pbcopy < /dev/null` exits 0 and *clears*
  the user's clipboard; so does asking it for help or a version. A tool that
  answers `--version` by destroying what the user had copied is a tool whose
  version must not be probed, so `ExternalTool` grew `probe_version` (default
  `True`) and `pbcopy` is registered with it `False`: `tool.version()` answers
  `None` rather than running anything. The probes themselves now also run with
  `stdin=subprocess.DEVNULL`, since a probe that inherits a terminal's stdin is
  a probe that can block on it — and, for this tool specifically, one that would
  eat the pasteboard while it did.

What this run does **not** settle: only text was exercised, so an image or rich
pasteboard type is untested and the tool route has no way to ask for one (the
tables carry plain text only); the paste was read back through `pbpaste` rather
than pasted into a real application's own field, since the unattended run had no
terminal for the by-hand step the script still asks for; and the consent question
is unanswered for a locked screen or a second logged-in user, where the
pasteboard this reaches as the console user may not be the one a GUI app would
see. Nothing here needed a TCC grant, which is worth knowing given that every
other capability *this section* measured did -- not every macOS capability in
this file: the window list, window geometry and activation, the screen list
and `pointer_position()` are all ungated, and the entry above records the
pointer read answering on a machine whose only grant was Accessibility.

## macOS: `screencapture -l`, measured with the grant in hand (2026-09-27)

The per-window route the sections above left unmeasured -- "whether a crop covers
the right pixels is still unmeasured, and `-l` has not been run at all" -- run on
the same macOS 26.7 machine, from the same SSH session, once Screen Recording was
granted to `/usr/libexec/sshd-keygen-wrapper`. It is the third platform to answer
this question and the three answers are not identical.

**The arrangement, because it is most of the result.** Two windows in a *separate*
process, which is what a test script meets: a magenta one, and a larger green one
created after it so that it is on top with its origin over the magenta window's
centre. An SSH session cannot put a window on the console desktop at all -- an
`NSWindow` in a process started over SSH never reaches the window server -- so the
child is launched with `open -a Terminal`, into the console session where the
grants live, and reports through a file rather than a pipe. `window_at(360, 304)`
answered `PGT green` in the same run, so the occluder was verifiably over the
window being captured, and the region crop of the same rectangle is its control.

What the run settled, in the order it would break:

- **The drop shadow comes with the window unless `-o` is passed, and `-o` is what
  makes the image the rectangle `geometry()` reports.** The same window:
  `screencapture -x -l <number>` gave 388x340 with black corners, and
  `screencapture -x -o -l <number>` gave 320x272, exactly `geometry()`'s rectangle.
  The padding is the shadow's own extent rather than a constant: 68 pixels more in
  each direction for the inactive window above, 112 for the key window (548x460
  against 480x360 when the same pair was measured with the green window active).
  The argv now passes `-o`, and the first run of the route is why anyone knew: it
  measured 388x340, which is what this package would have shipped had the check
  been a code review rather than a live run.
- **The image is the window's own pixels, so occlusion is irrelevant.** The magenta
  window's centre pixel was `(255, 0, 255)` in its own capture and `(0, 255, 0)`
  -- the green occluder -- in the region crop of the identical rectangle. Both
  files were 320x272; only the content differed, and only because one is the window
  and the other is the screen.
- **A window hanging off the edge of the display comes back whole.** This needed a
  subclass overriding `constrainFrameRect:toScreen:`, because `NSWindow` moves a
  window back onto the visible screen: a window asked for `(-60, 700) 320x240` first
  came back at `geometry()` `(0, 463, 320, 272)` -- clamped clear of the left edge
  and the Dock -- so the first attempt at this measurement measured a window that
  was entirely on screen. Unconstrained, `geometry()` answered
  `(-60, 603, 320, 272)` on a 1280x800 screen: the `-l -o` capture was the full
  320x272 with the window's own colour where the display has no pixels at all, and
  the region crop of the *same rectangle* came back **260x197**, silently clamped
  to what exists -- 60 columns and 75 rows short, exit 0, no warning, no stderr.
  That is the two routes' difference in one pair of numbers, and it is why the
  README says the region route clips what is offscreen while the window route does
  not.
- **A window that has closed since its id was read is exit 0 and a black image.**
  Closing the window under its own id and capturing that id produced a 388x340 PNG
  of 2976 bytes with mean brightness `0.0`: the shadow-padded size, every pixel
  black. So the route's non-empty check passes and the caller is handed a picture
  of nothing -- and nothing in the file distinguishes it from a window that is
  legitimately black. An id that never named a window is the other case: `999999`
  exited **1** with `could not create image from window` and wrote no file, which
  `_run_tool` raises on. The stale case is now written down at `capture_window_id`
  instead of being guessed at, and the honest summary for a caller is that a window
  which might have closed should have its `geometry()` read again before capturing.
- **The route the session takes is the route, and the capability is declared.**
  `pyguitest.connect()` on that machine reported `WINDOW_CAPTURE: 'macos'` among 17
  providers -- the AX/CoreGraphics join, not `capture:screencapture`, which is what
  `CompositeBackend._issuer` requires -- with `supports(Capability.WINDOW_CAPTURE)`
  answering `True`, and `gui.screenshot(path, window=w)` wrote a file the same size
  as the direct `-l -o` run to the byte (5718 both ways). Its first run wrote 12144
  bytes, the `-l`-without-`-o` size, which is the same bug seen from the session API
  rather than from the argv.
- **The fifth consent gate did not fire for this route, in this run.** The
  ScreenCaptureKit prompt described above -- "bypass the system private window
  picker" -- is *about* the thing `-l` does, and every call here returned in
  0.14-0.63 s with no dialog: the whole-screen shot taken after the last of them
  shows an ordinary desktop with no prompt on it, and the session's window list
  holds no dialog window. That is not the same as "never fires" -- the earlier
  sighting was neither provoked nor narrowed down, and this is one run under one
  grant.

The four `-R`/`-l` argv questions the "Not run live" list carried are closed by the
run above. What it adds to that list is one thing a run cannot close: the stale id,
which is unclosable rather than unmeasured, and is documented in the code and in
[troubleshooting.md](troubleshooting.md) for that reason.

**And the size assertion is now a test, because a fake could not have caught this.**
`tests/test_macos.py` gained `TestLiveWindowCapture`: it captures a real titled
window through `connect(backend="macos")`, reads the PNG's IHDR with `struct` rather
than a decoder, and asserts the two dimensions equal `geometry()`'s. It skips
wherever PyObjC or the grant is missing, so the `macos` CI job — which grants nothing
and installs no PyObjC before the suite — skips it, and a development Mac runs it.
That it is a guard rather than a test that passes either way was checked the
repository's usual way, by falsifying it: with `-o` taken back out of the argv in the
Mac's own copy, the test failed with `(432, 384)` against `(320, 272)` — 112 pixels
more in each direction, which is the key window's shadow padding, and the same figure
the changelog's account of this run records. Restoring `-o` made it pass again.

**And the size that assertion accepts is a tolerance now, because the unit is
`screencapture`'s choice rather than this package's.** The strict assertion above holds
on the machine it ran on because that display reports bounds 1280x800 *and* pixels
1280x800 — the two units coincide there by accident of the display rather than by
contract. A Retina display is the case it does not cover, and what it would produce
there is a red test on a machine whose capture is right. So the live assertion now
computes the backing scale at the window's own centre (`_backing_scale`, from
`CGGetActiveDisplayList`, `CGDisplayBounds` and `CGDisplayPixelsWide`/`High`, falling
back to 1.0 when no display answers for that point) and accepts the rectangle in
either unit (`_accepted_sizes`). The arithmetic sits in those two pure functions
precisely so that everything but the measurement is testable off a Mac:
`TestTheWindowCaptureSizeTolerance` holds the scale-1 collapse, the scale-2 pair, the
second-display and no-display fallbacks and the shadow-padding sizes below, and runs
in the Windows and CI jobs where the live test skips.

What the same Mac settled for the tolerance, re-measured 2026-09-27 with the grants
still in hand:

| | |
| --- | --- |
| the display list | `CGGetActiveDisplayList` answered `err=0`, one display; bounds `0, 0, 1280x800` and pixels `1280x800`, so `_backing_scale` answered **1.0** at the origin and at the display's centre |
| the consequence | the accepted set collapsed to the single strict `(w, h)`, so on this machine the assertion is the one the paragraph above recorded rather than a looser one |
| a real capture | the window `geometry()` answers `(199, 117, 877, 499)` for came back **877x499** from `-x -o -l`, in the accepted set |
| falsified again | that window captured without `-o` came back **989x611** — 112 more in each direction, the key window's shadow padding above — in the accepted set at neither 1.0 nor a hypothetical 2.0 |
| why not `Screen.scale` | it answered **0.75** (DPI/96, as `macos.screens` documents), which is not the scale this needs |
| the suite on the Mac | `tests/test_macos.py` 52 passed, 0 skipped: the five live tests ran there, the capture test asserted against a real `screencapture`, and the eight tolerance tests passed |

Still unmeasured, and written down here rather than left implied: **no Retina display
has been run**, so the backing-pixel half of the accepted set is tolerance for an
unmeasured case. A Retina Mac is what would show which unit the tool writes; the
acceptance is deliberately either-or until one is.

**That macOS run also turned up a pre-existing isolation fault in the suite, not one
this change caused.** `pytest tests` there answered 1 failed / 2029 passed / 49 skipped,
and the failure was `TestLiveWindowCapture` raising `BackendUnavailable: unknown backend
'macos'; available: none`, because `tests/test_backends.py` left the module-level registry
empty for the rest of the session: two of its cleanups added `clear` before `extend`
(lines 95-96 and 131-132) and cleanup runs LIFO, so the original list was restored and then
wiped, while the pair at 161-162 had that order the right way round. `tests/test_macos.py`
alone passed, after `test_backends.py` it failed, and the same suite with the **pre-change**
`tests/test_macos.py` failed identically (1 failed, 2021 passed) — which is what made it
pre-existing rather than this change's doing. It only appeared on a Mac with the extra
installed, since the live test skips everywhere else, and that is why CI had never seen it.

**Fixed in 0.15.0, and the fix turned out to be more than the two lines that caused it.**
The pair lives in one helper now (`nothing_registered`), where the order cannot be written
backwards — and restoring the registry showed how much had been passing *because* of the
wipe. Two tests had been reading a registry another test happened to empty and asserting
that a session with no backends behaves a certain way; they empty it deliberately now.
Emptying it deliberately is also what put the remaining four failures in view, and they
were pre-existing in exactly the same way:

| | |
| --- | --- |
| Windows 11, before | `tests/` **6 failed / 1815 passed**: `test_falls_back_to_null_when_nothing_registered`, `test_require_raises_for_the_whole_declared_set`, and four of `test_uia_backend.TestAvailability` |
| why the UIA four | composing a real session loads it, and the restored registry let that happen: the failure above is the composition itself, `<CompositeBackend 'uia+win32' caps=27>` — building the `uia` member asks `uia.available()`, which is a type-library load, and the real `UIAutomationClient` it registers is what `client_module()` answers from afterwards. The four then failed against a mocked `comtypes_client`, with `<module 'comtypes.gen.UIAutomationClient' from '...site-packages\comtypes\gen\UIAutomationClient.py'> is not None`. A probe (a teardown hook recording the first test whose teardown sees the cache loaded) finds one loader still in the run once those two tests are arranged: `tests/test_win32.py::TestRegistration::test_the_element_factory_answers_for_the_machine_it_is_actually_on`, which asks `uia.available()` because that is what it is about. So `UiaTestCase.setUp` resets the cache to `None` rather than saving whatever it held |
| why the other two | the first asserts the NullBackend fallback and the second that `require()` refuses unless *every* named capability is served — `CapabilityUnsupported not raised`, because the composed `uia+win32` session serves `WINDOW_LIST`. Both had been reading a registry another test had emptied, so both now empty it deliberately |
| Windows 11, after | `tests/` **1821 passed / 74 skipped / 0 failed**, 31843 subtests — the same subtest count as before, so nothing else was riding on the empty registry |
| macOS 26.7, after | `tests/` **2030 passed / 49 skipped / 0 failed** — the count the 2029 passed + 1 failed above was always going to be, with no new failure behind it |

## Windows 11 (build 26200): the same routes re-run after the capture refactor (2026-09-27)

`capture.py`'s drawing and reading helpers were moved to module level so that
`macos.py` could share one copy rather than grow a second, and those helpers are
where the previous run had found its bug — the `GetDIBits`-after-`DeleteObject`
lifetime fault no fake could see. A refactor of the code underneath a measurement
is exactly what a recorded result does not cover, so the Windows measurements were
re-run against the refactored tree, on the same machine, from the interactive
desktop (session 1) rather than the Session-0 shell the earlier runs had to work
around.

The arrangement was the shape this run repeats: a magenta probe window and a larger
occluder over its centre, both in a *separate* process. One difference cost a run
and is worth recording — the first attempt pinned the occluder with Tk's `lift()`,
and `window_at()` answered `PGT magenta`: the occluder was *behind* the window, so
the region-crop control was magenta too and would have "confirmed" the window route
for the wrong reason. `attributes("-topmost", True)` was what actually put the
occluder above its sibling, and only then did the two readings differ in the
direction they are supposed to:

| | |
| --- | --- |
| the rectangle | `geometry()` answered `(75, 75) 420x349` for a probe asking for a 320x240 client area at `(60, 60)` — Windows scaled it by 125% — and `screenshot(window=...)` was 420x349, that rectangle exactly |
| unoccluded | the centre pixel of that PNG was `(255, 0, 255)`, the magenta the probe paints |
| occluded | `window_at(285, 249)` named `PGT green`, so the occluder really was on top; the window capture still answered `(255, 0, 255)` at that pixel |
| the control | the same rectangle captured as a `region` answered `(0, 128, 0)` — the occluder. That is the route `WINDOW_CAPTURE` replaces, and the pair is what says the replacement is not cosmetic |
| a minimized window | refused with `PrintWindow succeeds and returns the frame of the minimized window <title> rather than its contents`, unchanged from the earlier run |
| the whole screen | 1920x1080, through the same `BitBlt` helper the window route reads its pixels with |
| the clipboard | `pguitest marker`, `héllo — 日本語 ✅ 🎉` and `""` each round-tripped exactly, and the text the clipboard held before the run was put back |

`wait_for_window("PGT late")` answered 3.2 s after the window appeared, in a *second*
child process — the arrangement `WINEVENT_SKIPOWNPROCESS` requires, since a window
created by the process that installs the hook never fires one for itself.

**And one gap the run found, which the doc did not have.** With a *file list* on the
clipboard — `Set-Clipboard -Path C:\Windows\notepad.exe`, the ordinary way a Windows
user's clipboard stops holding text — `get_clipboard()` raised `the clipboard holds no
CF_UNICODETEXT; an application that publishes only CF_TEXT or CF_HTML is the usual
cause`: right about what is missing, wrong about which cause is usual, since
`CF_HDROP` is what a desktop actually presents. The message now names that first and
the test pins it; the refusal itself is unchanged, because answering `""` would be
indistinguishable from an empty clipboard.

**And the GDI ownership question under those routes, measured on the same desktop
after the fix (2026-09-27).** Both routes draw through one `_memory_dc` helper and
delete through the caller's `_release`; the change here moved the deletion so that a
draw failing *inside* the caller's `with` no longer deletes the pair on its way out of
the `yield` as well, which handed `_release` two handles the generator had already
deleted. Fakes count calls and so pin the count; what they cannot answer is whether the
live API agrees that each object is deleted exactly once. A probe on the console
desktop ran the *failing* path 200 times — a real screen DC, the helper's real pair, a
draw that raises what a `0` from `PrintWindow` raises, and `_release` in the `finally`
— with `GetGuiResources(GetCurrentProcess(), GR_GDIOBJECTS)` read around every
iteration and across the loop: **0 net change, and 0 of 200 iterations with any
delta**. The measurement was shown to be able to fail before it was believed: leaking
three bitmaps moved the count 1 -> 4 and deleting them moved it back to 1.

The same probe against `git archive HEAD`'s tree — the code before the change —
answered 0 net change and 0 destroyed victims too, and the reason is worth recording
rather than smoothing over. It allocated one `CreateCompatibleDC` and one
`CreateCompatibleBitmap` between the failure and the caller's cleanup, which is the
object a stale delete would have to hit to do harm, and asked whether they survived.
They always did, in both trees, because the allocation after a freed value answered a
**different** value each time it was asked (freed bitmap `285549300`, next bitmap
`302326516`; freed DC `318841588`, next DC `335618804`). So the double delete's harm is
latent rather than reproduced on this build, and the fix's own docstring says exactly
that. The detector was falsified first — a victim deleted behind the check's back reads
as destroyed, so the zeros are a measurement rather than a blind spot. The route itself
was re-measured in the same run: `screenshot(region=(0, 0, 40, 24))` wrote a 40x24 PNG,
mean brightness 39.0, through the same helper pair. (The probe's own first version
leaked 400 objects of its own making, because the raised exception left before the
accounting ran; the accounting lives in the `finally` now. A live check's probe is part
of the measurement.)

## macOS 26 (Tahoe), Intel: `locate_image` against a real desktop (2026-09-27)

The one image path this file had no result for. Everything in
`tests/test_imagesearch.py` mocks the runner — it pins the command line and the
output parsing, never that the numbers coming back mean what `locate()` claims —
and its real-ImageMagick class generates the images it searches, so a Mac with a
real desktop and a real ImageMagick had never been measured at all.

ImageMagick 7.1.2-31 Q16-HDRI was installed on the Mac for the run, with the
legacy `compare`/`identify` commands present and `fftw` among its delegates, so
both entry points and the FFT-accelerated search were reachable. Screen Recording
and Accessibility were already granted to the session the run was driven from,
which is what makes `screencapture` return pixels rather than a black rectangle.

The arrangement, with nothing test-only anywhere in the path: a real window on
that desktop (a terminal, 877x499, at +199+117 on a 1280x800 screen) captured
through the session's own `screenshot(window=...)`; a 200x60 rectangle cut out of
that capture at +30+30 with the package's own `crop`; and that rectangle searched
for with the package's own `locate_image` — once restricted with `within=window`,
once over the whole desktop.

| | |
| --- | --- |
| `locate_image(template, within=window)` | `x=229 y=147 w=200 h=60 score=0.0` — the window's origin plus the crop offset — in 2.9s |
| `locate_image(template)`, whole desktop | the same `x=229 y=147` at `score=0.0`, 3.7s: the two agree on screen-absolute coordinates |
| where `magick` is the only ImageMagick on PATH | identical answers, 2.7s and 4.0s, from `imagesearch:magick` |
| a template that is not on screen, `threshold=0.001` | `ImageNotFound` |
| that window capture against `geometry()` | 877x499 pixels for a rectangle `geometry()` answers 877x499 for |

**And the run found the worst failure this call can have: a plausible wrong
answer.** The first pass reported `x=199 y=117` — the window's own origin — with
`score=0.264`, and the whole-desktop search reported `0,0` with `0.48`. Both are
the top-left corner of the rectangle searched, which is what `compare` falls back
to when it matches nothing, and both arrived with exit code 1 and nothing on
stderr. The template was provably present: a fresh crop of the same capture at
`+30+30` compared against the template at RMSE **0**, so the pair was
pixel-identical before being searched for.

Isolating it took five measurements, each ruling out one candidate:

| | |
| --- | --- |
| the same search on synthetic noise, 877x499 with a 200x60 crop | `0 (0) @ 300,200` — correct, so not the size and not the search |
| the real screen at the window's rectangle against the window capture | RMSE 871.7 (0.013), so the screen really did hold that window |
| `-dissimilarity-threshold 1.0` | unchanged, so not the threshold |
| `+repage` on both images | unchanged, so not the page offset the `compare` docs warn about |
| the capture forced to `-alpha off -depth 8 -colorspace sRGB -strip` | `0 (0) @ 100,80` — **found**, and `-alpha off` was the flag that mattered |

The real difference was the *channel sets*: `screencapture` writes
`TrueColorAlpha` (srgba, 4 channels), while a template cut from it comes back
`palette`/`srgb` (3 channels), because a crop of a fully opaque image loses its
alpha in the PNG encoder and is then written as a palette image. All four
combinations, on a 400x300 crop of the real screen searched for a 200x60 crop of
itself at +100+80, and the same four on synthetic noise:

| haystack | template | result |
| --- | --- | --- |
| RGBA | RGBA | `0 (0) @ 100,80` |
| RGBA | RGB | `15423.5 (0.235347) @ 0,0` — wrong, no error |
| RGB | RGBA | `0 (0) @ 100,80` |
| RGB | RGB | `0 (0) @ 100,80` |

Identical on noise, so it is the channel shapes and not the content, and
`-metric NCC` and `-metric MSE` behaved the same way. `-channel RGB`, which makes
the comparison about colour and not about alpha, located the template in all four
combinations of the same images, through the legacy `compare` and through
`magick compare` alike. That flag is now part of the search's command line, and
the re-measured run is the table at the top of this section: `score=0.0` at the
right coordinates, both entry points.

This is not a macOS-only defect — it is a pair of channel sets, and any two
images that disagree will do it — but macOS is where it is unavoidable rather
than possible, since every capture there carries an alpha channel by
construction. A Linux or Windows capture writes RGB, so a haystack and a template
cut from it agree and the search works, which is why three platforms of fixtures
and a Windows live run had all been happy. The failure mode is also why this
needed a live run and not a better fake: every mocked test in
`tests/test_imagesearch.py` would still pass with the wrong location, because the
command line was fine and the parsing was fine. What was wrong was the answer.

## Windows 11 and macOS 26: a bug review's findings, confirmed live and re-run fixed (2026-09-30)

A code review turned up six defects that only a real desktop could confirm or
rule out, so each was measured before it was changed and measured again after.
Every window under test belonged to a separate process -- a Tk probe window
carrying its own `WH_KEYBOARD_LL` hook on Windows, and on macOS two overlapping
Tk windows plus TextEdit -- so nothing here asked a process about its own input.

**Windows 11, build 26200**, one 1920x1080 monitor at 125%:

| | before | after |
| --- | --- | --- |
| full-desktop `screenshot()` | 3.37s, 2.65s of it in `_dib_rows` | 0.19s |
| `wait_for_window(re.compile("pyguitestprobe", re.I), timeout=3)` | `None` after 3.0s, while `find_windows` with the same pattern found the window | the window, after 0.01s |
| injected End / Home / Shift / Right Control, as a low-level hook sees them | scan code 0, extended bit clear, on all four | scans `0x4F`/`0x47`/`0x2A`/`0x1D`; extended set on End, Home and Right Control, clear on Shift |
| End, Shift+Home in a Tk entry | selects the text, NumLock off | selects the text, NumLock off *and* on |
| `get_clipboard()` over a block holding `abc\0left behind\0` | not run before the fix | `'abc'` |

The regex half is not Windows-specific, and was run again where it is not: on
**Fedora 45, GNOME Shell 51.0 (Wayland)**, with the window-control extension
serving `WINDOW_EVENTS`, the same call against a zenity dialog in its own process
answered `None` after 3.03s on 0.15.0 while `find_windows` found the dialog, and
the dialog after 0.01s with the fix.

The capture cost was `ctypes`' `.raw`, which copies the whole buffer on every
access and was being read once per row. The regex flags were lost where
`Session.wait_for_window` handed an event-driven backend the pattern's `.pattern`
string. The key events had never been given the scan code or the extended bit
that `_EXTENDED_VK` existed to supply; Windows fills in neither.

**macOS 26 (Tahoe)**, a live session with Accessibility, Screen Recording and
PostEvent granted, through `connect(backend=["macquartz", "macos"])`:

| | before | after |
| --- | --- | --- |
| `find_window("PGProbe")` with Beta in front, then Alpha | Alpha, then Beta -- the window *behind*, both times | Beta, then Alpha |
| `double_click()` on "bravo" in TextEdit, selection read through AX | `''` | `'bravo'` |
| `drag()` across a Tk canvas | a press and a release, no motion between, released where it pressed | 44 drag events, released at the end point |

`windows()` had returned the window server's front-to-back order where every
other backend returns bottom-to-top, and `find_window` takes the last match as
the topmost. `double_click` stamped no click count on its events, and AppKit
reads a double-click from that count rather than from timing -- Tk measures
timing itself and reported a double-click throughout, which is why the
before/after is taken from a Cocoa text view instead. And a move under a held
button went out as `kCGEventMouseMoved`, which is not delivered as a drag.

**Found on the way, and fixed the same day.** `locate_image` took a capture's
pixel (0, 0) to be screen (0, 0) at one pixel per unit; it now maps both the
`within` rectangle and the match through `desktop_region()`, with the scale read
off the image. Re-measured on the same
Windows desktop against a seeded-noise Tk window, so any crop of it is unique:
a 120x40 template cut at `(587, 505)` was found at exactly `(587, 505)`, score
0, both with `within` (9.7s) and across the whole desktop (71.4s). The first
attempt at that check used a template cut from a plain window background, and
it exposed a second defect: ImageMagick 7.1.2 also scores placements that
overhang the image, so the whole-desktop search answered a 40-row match at
y=1079 of a 1080-row screen. A synthetic 200x100 image reproduced it -- a
10-row template placed at row 97, on Windows (7.1.2-31) and on Fedora 45
(7.1.2-32) alike -- and such a placement is now refused with an error rather
than returned. Filling the off-image pixels with a flat colour
(`-virtual-pixel background`) was tried first: on Windows it made the same
search answer `(0, 90)`, the best placement that fits, and on Fedora it broke
exact matching outright -- four of the real-ImageMagick tests failed, all
passing again once the flag was taken out -- so the refusal is the whole fix. The Retina and second-monitor halves of the `locate_image` fix are covered
by tests only: neither machine here has either.

On the same Mac, a tooltip was found to report as `help tag`: hovering
TextEdit's Bold checkbox (AXHelp "Bold text") added one `AXHelpTag` to the
application's tree. With the mapping, `gui.elements(role="tool tip")` found it,
as it would on Linux or Windows.

**A second pass, the same day: `window_element`'s cost, and the recorder's live
check run end to end.** pyguitest-recorder's `scripts/win32-live-capture-check.py`
(record, generate, replay, read the replay back) failed on `main`, and not on an
assertion: the drive it runs took ten seconds a step, and its 90-second watchdog
stopped the recording before the script had been driven. The step cost was
`window_element`, which walked the whole desktop once per window role:

| desktop | before | after | same element |
| --- | --- | --- | --- |
| Windows 11 (the recorder's probe window) | 4.24s | 0.11s | yes |
| macOS 26.7 (a TextEdit document) | 4.55s | 0.62s | yes, same pid |
| GNOME Shell 51, Wayland (a zenity dialog) | 7.72s | 0.07s | yes, same pid |

With that, the check drove every step, and exposed one recorder defect behind it
(an injected click on a Win32 menu item recorded as the control under the menu --
pyguitest-recorder's changelog has it). Fixed, the whole check passes: every
click, the menu action, the ListView selection, both radio groups and the nested
tree item land on replay. The macOS record-and-replay check reproduced the same
recorded actions on replay, differing only in timing, and the full suites passed
on each platform: Windows (pyguitest's gate), macOS 26.7 (2045 passed, 49 skipped,
the live-grant tests included) and Fedora 45 (2109 passed).

## macOS: `Element.text` and `value` read fresh after a write (2026-10-02)

**The `macos` backend remembered a control's value the way it remembers a role
or a title, and a value is not one of those.** `_read` memoizes an attribute on
the element because every read is a cross-process round trip (1.83 ms measured
over SSH) and an attribute that *identifies* an element cannot change while the
element is the same element. `kAXValueAttribute` is state: the application
changes it under a held element -- a field the user types into, a window whose
document loads -- and `set_text` changes it too.

Found on the same macOS 26.7 (build 25G229) x86_64 Mac the sections above use,
reached over SSH with Accessibility granted against the session's
`sshd-keygen-wrapper`: a probe read an empty text field's `text`, wrote a string
through `set_text`, and read `text` back from the same `Element` -- and got the
empty string, which reads exactly like a `set_text` that silently did nothing.

| | before | after |
| --- | --- | --- |
| `field.text` after `field.set_text("pyguitest wrote this over ssh")` | `''` | `'pyguitest wrote this over ssh'` |

`checked` reads that same attribute and had always read it fresh, as do
`selected`, `expanded`, `focused`, `selectable` and `expandable`; `text` and
`value` were the two properties that reported it as *content* through the
remembering read. Both now go through `_state`, which never remembers -- so a
field the application changes under a held element reads the new text, and a
slider a script has just dragged reads its new position.

The suite agreed with the bug until this run, because the macOS fake recorded a
value write without applying it, where a real element answers what it was just
told to hold. The fake now applies the write, and four tests in
`tests/test_macos_backend.py` pin the read-backs: the two properties read the
attribute on every call (the count of reads is the assertion), a field the
application changed under a held element reads the new text, a slider moved
under one reads the new position, and a field written through `set_text` reads
back the string it was given.

## BSD: the `[x11]` extra alone, no `atspi`, on a real X11 desktop (2026-10-11)

The first BSD entry in this file. GhostBSD (FreeBSD 15.0-RELEASE-p13), MATE
1.26 on Xorg, python3.11, over SSH with `DISPLAY`/`DBUS_SESSION_BUS_ADDRESS`
exported from the logged-in session's own `mate-session` process (plain SSH
lands outside it, same as every other BSD/Linux box in this file). Run
against this branch's source over `PYTHONPATH`, in a throwaway venv, with
`python-xlib` and `dogtail` installed from PyPI and nothing installed with
root — exactly the access a reader without `sudo` has.

**Confirms the install docs' claim that the extras are independent and that
`[x11]` without `[atspi]` genuinely gets you windows, input and capture but
no element tree**, rather than that being a theoretical reading of the
dependency table. `pyguitest` with no subcommand reported:

```
backend      input:xdotool+capture:import+clipboard:xclip+imagesearch:compare+x11
note         libatspi is present but PyGObject is not; install the 'atspi' extra ...
```

`gui.supports(Capability.ELEMENT_TREE)` was `False`, and T5
(`ELEMENT_ACTION`/`ELEMENT_GEOMETRY`/`ELEMENT_TREE`) were the only `[ no]`
rows among T1–T4; everything window-, input- and capture-related was `[yes]`.
A real `mate-calc` window was started, activated, focus-waited, driven by
keyboard only (no element lookup available), and captured —
`gui.button("7")` raised `CapabilityUnsupported` exactly where the table says
it should, naming the missing extra in the message.

**`doctor`'s remediation line for this gap is a BSD package name, not a Linux
one**, confirmed against the live `pkg search` output on this box: `sudo pkg
install py312-pygobject py312-atspi at-spi2-core` (FreeBSD has no `py311-*`
build of either package; `atspi` needs `python3.12` here even though
`python3.11` is this box's working dev interpreter for everything else). Not
completed live: installing those needs
root, which this run did not have; the `atspi` half of the `[x11,atspi]`
combination is therefore confirmed only as far as "correctly detected and
reported as absent," not as "confirmed working" the way `[x11]` alone is
above.

**A real timing race in `send_keys`, found while building the demo, not
while looking for one — and `event_delay`'s default of `0.0` is the cause,
confirmed by toggling it.** `gui.send_keys("7*6~")` against `mate-calc`, on a
plain `connect()`, left the expression entry reading `7×6` with no result —
the trailing `~` (this grammar's Enter shorthand) visibly did nothing.
Sending the same keys as two calls, `gui.send_keys("7*6")` then
`gui.tap_key("Return")`, evaluated to `42` every time; so did the original
one-call form, unmodified, once the session was built with
`connect(event_delay=0.05)` instead. `KeySender` (`src/pyguitest/sendkeys.py`)
never reads `key_delay` — that is `type_text`'s pacing, not `send_keys`'s —
but every character it sends still goes through `Session.tap_key` /
`press_key` / `release_key`, each of which calls `_after_event` and so does
pause `event_delay` after itself; at the default `0.0` that pause is zero,
which is indistinguishable from no pacing at all until you have a widget
that needs some. Against a GTK expression entry that updates itself off the
main loop, an Enter sent immediately after the digit before it can arrive
before the app has registered that digit. Working as designed — `event_delay`
exists precisely to be raised against a chatty widget like this one — but the
grammar's own docstring documents `~`/`\n` as "Enter" with no mention that a
default-paced session can lose it to exactly this race, and nothing
elsewhere flags a zero-delay `send_keys` racing a widget's own event loop as
a known failure mode. Not filed as a fix in this run — `event_delay` already
is the fix — but recorded here, and referenced from
[install.md](install.md#worked-examples-what-one-extra-alone-actually-gets-you),
so the next person chasing a `~` that "did nothing" against a slow widget
finds this first.

## GhostBSD (X11), a genuinely hung AT-SPI call (2026-10-11)

Found while driving `pyguitest-torture-test` (a separate fixture repo, not
part of this package) through its own validation campaign, not while
testing pyguitest directly — but the failure is pyguitest's own, not the
fixture's, so it is recorded here.

A full driving run against GhostBSD's native X11/AT-SPI session reached the
fixture's "Trees & Tables" tab and then produced no further output at all
for the rest of the process's budget (300s). Live diagnosis (temporary
instrumentation around each step) localized this to one single call:
`find_elements()` scoped to a `QTreeView` ("Model Tree") simply never
returned — not slow, not an exception, nothing left to poll. Every
`wait_for_*`/`wait_until` timeout elsewhere in the calling script was
powerless against it, since each one only checks its own deadline *between*
calls to a function that itself never hands control back.

**`signal.alarm` was tried first, in the calling script, and confirmed not
to work.** A `SIGALRM`-based watchdog wrapped around the same call made no
observable difference — identical symptom, identical silence, for the full
budget, twice. The call is stuck inside a blocking native (GI/D-Bus) call
that never returns control to the interpreter loop, and CPython only
delivers a pending signal between bytecode instructions, so a truly wedged
native call defeats a signal-based timeout outright. This is the reason
`BackendCallTimeout`'s fix (`atspi.py`'s `_run_bounded`) is a worker-thread
`join(timeout)` instead: it cannot stop the stuck call either — nothing in
Python can force another thread to abort a blocking C/D-Bus call — but it
reliably lets the *caller* move on, which a signal handler here did not.

Not reproduced in isolation: three separate standalone repro scripts
against the same widget, during the same session, all succeeded where the
full run hung — matching the shape (if not the specifics) of a separate,
earlier-documented GhostBSD oddity around menu-dialog detection in the same
fixture's validation history. Whatever makes this one widget's AT-SPI call
lock up appears tied to accumulated state over a longer session rather than
anything reproducible from a cold start, which is exactly the scenario
`BackendCallTimeout` exists for: a caller cannot always avoid triggering the
hang, so the fix is surviving it rather than preventing it.

## macOS 26.7: two window bugs, found by driving a Qt fixture (2026-10-13)

Found the same way the GhostBSD hang above was — driving
`pyguitest-torture-test` (a separate fixture repo, not part of this
package) rather than testing pyguitest directly. Both failures are
pyguitest's own, so they are recorded here. The machine is the same
Intel VM as the macOS sections above, running macOS 26.7 at 1280x800,
with Accessibility granted.

### `windows()` dropped every modal dialog

The symptom: a driver clicked a button that opens a `QFileDialog`, then
waited for a new window and never saw one, while the dialog was plainly on
screen and fully interactive. `gui.elements(role="window")` — a pure AX
lookup — listed it immediately; `gui.windows()` never did.

`windows()` filters the window server's list through `_visible_entry`,
which required `kCGWindowLayer == 0`. Measured on the live dialog:

| field | value |
|---|---|
| `kCGWindowName` | `Save File` |
| `kCGWindowLayer` | **8** |
| `kCGWindowIsOnscreen` | `True` |
| `kCGWindowBounds` | `{X 212, Y 140, W 636, H 462}` |

Layer 8 is `NSModalPanelWindowLevel`, the documented level for exactly this
kind of panel. The original layer-0 measurement that `_visible_entry`'s
docstring records is still correct about what it saw — six ordinary
top-level windows — it simply had no modal dialog open at the time. Layer 8
is now accepted alongside 0. The junk layers that measurement ruled out are
each their own specific thing (Dock 20, menu bar 24, Control Center 25, and
layer 0's own helper surfaces), and none of them is 8.

### `activate_window()` raised the window without activating the application

The symptom, and the reason it took so long to see: after
`activate_window()`, **every query this package can make said the window was
activated** — `active_window()` named it, and `NSWorkspace`'s own
`frontmostApplication()` named the app — while text typed immediately
afterwards went to a different application entirely.

`activate_window` tried `AXRaise` first and, when that succeeded, set
`raised = True` and never ran the AppKit `NSRunningApplication.activate`
branch. Those two do different things:

- `AXRaise` reorders one window *within* its application. That is what
  `windows()`/`active_window()` read, which is why both answered happily.
- The application activation is what makes the app frontmost and gives it
  the **key window** — and `macquartz` posts keys with
  `CGEventPost(kCGHIDEventTap, ...)`, which the window server routes to the
  frontmost application's key window, not to whichever window was raised
  last.

So a raised-but-not-activated window is activated for every purpose except
the one a test usually wants. Both routes now run; only a machine where
*neither* answered is a refusal.

The practical lesson, which cost most of the time spent here: on macOS,
"is my window focused" and "where will my keystrokes land" are different
questions, and the window-shaped answer is the misleading one. The way to
check the second is to ask what is actually under the click point —
`gui.element_at(x, y)` — which is how the fixture's own bug was finally
found, a click landing on `role='dock item' name='Notes'` because the
target control's centre sat below the app window and on top of the Dock.

## dogtail 2.1.0 and a broken pyatspi: Debian 13 and COSMIC (2026-10-13)

Driving the torture-test fixture on two freshly-provisioned boxes -- Debian
13 (dogtail 2.1.0, `atspi+uinput`) and Pop!_OS/COSMIC -- found three faults
stacked in one call path. Each hid the next, so they are worth reading in
the order they surfaced.

**1. `window.handle.getState()` does not exist on dogtail 2.1.0.** The
handle `windows()` hands out is a dogtail-extended `Atspi.Accessible`, not a
`Node`, and 2.1.0 has dropped that camelCase alias:
`AttributeError: 'Accessible' object has no attribute 'getState'`. Probing
every camelCase call in the backend against that version showed this was the
only one still reachable -- `get_process_id` and the `text` setattr were
already the modern spellings, and `doActionNamed`, `grabFocus` and
`findChildren` all still exist.

**2. Underneath it, `import pyatspi` fails.** `_state_active()` wanted one
constant from pyatspi, and on both boxes the module raises `AttributeError`
on import -- a *broken* install rather than a missing one, which no "is it
installed" check would catch. So `active_window()` raised
`CapabilityUnsupported` from inside a capability the backend had already
advertised: `supports(Capability.WINDOW_STATE)` answered `True` while every
call through it failed. `wait_window_focus()` and `focus_window()` sit
directly on top, so both were unusable on these desktops.

Fixed by reading the state *names* through `_node_state_names`
(`"ACTIVE" in names`) rather than comparing against pyatspi's constant --
the decision `expanded`/`expandable` already made, for this exact reason.
`element_at()` had the same one-constant dependency and got the same
treatment; `extents()` had already routed around it.

**3. An unversioned GI import, found while fixing the above.** Two helpers
did `from gi.repository import Atspi` with no `gi.require_version("Atspi",
"2.0")` first. PyGObject warns about this, and the warning is not cosmetic:
loading the typelib unversioned leaves `gi.repository` in a state where a
later, perfectly correct `from gi.repository import Gio` in another backend
dies with `TypeError: metaclass conflict`. The portal backend catches that
and reports **"PyGObject is not installed"** -- a message pointing nowhere
near the cause. Reproduced in one process: touching the atspi helper first
made the portal backend unusable for the rest of the run. Both helpers now
require the version first.

**Result.** All three platforms reach `all controls verified` with zero
control failures: GhostBSD/FreeBSD 15 (0 stalls), Debian 13 (8), COSMIC (9).
Every one of those stalls was absorbed by `BackendCallTimeout`'s bound
rather than hanging the run, which is the first real workout that has had.

## Omarchy / Hyprland: the first wlroots compositor run against (2026-10-13)

Hyprland and niri were both on record above as never having met a live
compositor. This closes half of that, and it is the entry with the least to
report, which is the result: **pyguitest needed no changes whatsoever.**

The box is Omarchy (Arch), Hyprland on Wayland, driving the same Qt
torture-test fixture — 702 widgets, 105 verified controls — that the other
five platforms run. It reached `all controls verified`.

`connect()` composed
`hyprland+atspi+input:wtype+capture:grim+clipboard:wl-copy+imagesearch:compare`
unaided, and **every window capability came from `hyprland`**: list, state,
activate, minimize, geometry, placement, resize, `pid` and at-point. This is
the backend whose tests, until now, replayed recorded `hyprctl` output against
a sandbox where no Hyprland existed; the shape those tests assumed was right.
`pyguitest` with no subcommand already printed `compositor wlroots (Hyprland)`
and listed `hyprctl`, and `hints.py` already knew Arch's package names, so
nothing in the library had to be taught about this platform — the answer to
"does the doctor need teaching" was no, by inspection and then by running it.

**Pointer injection here is a permission, not a protocol.** `/dev/uinput`
exists but is root-owned and the account is not in the `input` group, so
`POINTER_MOVE`/`POINTER_BUTTON` are absent and the pointer-free strategy —
AT-SPI action clicks, Tab-seeking for real focus — applies, as it does on
COSMIC and Debian. The difference is that here it is recoverable: `sudo
usermod -aG input <user>` and a re-login would unlock the full pointer-driven
path. On COSMIC and Debian no permission change can help. pyguitest diagnoses
this unprompted, in those words, which is what the capability model is for.

**A platform difference worth keeping.** `Element.focus()` sets focus on
Hyprland — measured, `focused=True` afterwards — on an element that 70 Tab
presses never reached. On COSMIC and the local GNOME desktop the same call was
measured *not* to move real keyboard focus, which is why the fixture's drivers
seek focus by Tab first and verify before typing. Same call, same backend
family, different answer per compositor: the reason a driver checks rather
than assumes.

**What this run does not cover.** niri, still, speaking a variant of the same
IPC shape and installed on none of these machines. Pointer input on Hyprland,
for the permission reason above rather than any protocol one. `window_events()`
was not subscribed to here; sway's live run is what covers that call.

## niri on KaOS: the last compositor, met at last (2026-10-14)

niri was the only desktop in the support list that had never met a live
session: sway left "Not run live" on 2026-09-22 and Hyprland on 2026-10-13,
and this closes the family. The box is KaOS, niri 26.04, Wayland.

**The window backend works, and its tests had the shape right.** `connect()`
composed `niri+uinput+clipboard:wl-copy+imagesearch:compare` unaided, and
`pyguitest` with no subcommand printed `compositor wlroots (niri)` and listed
`niri` among its tools without being taught anything. Exercised live:
`windows()` (`title='~' app_id='kitty' pid=1189`), `activate_window()`,
`active_window()`, `screens()` (`Screen(0, 1280x800 'Virtual-1')`). Until this
run those code paths had only ever replayed recorded `niri msg` output against
a sandbox where no niri existed; the shape that stand-in assumed was right.

**One real bug, of the worst kind.** `is_window_viewable()` answered **False**
for the kitty window that was focused, alone on its output, on the active
workspace and filling half the screen -- a wrong answer rather than a
refusal. It read `tile_pos_in_workspace_view`, on the stated assumption that
"niri gives a tile a position within the workspace view exactly when it is on
screen". niri 26.04 reports that field as null for an ordinary tiled window:

    "layout": {"pos_in_scrolling_layout": [1, 1], "tile_size": [640.0, 772.0],
               "window_size": [640, 772], "tile_pos_in_workspace_view": null,
               "window_offset_in_tile": [0.0, 0.0]}

Reading the workspace instead would get the opposite case wrong, because a
window scrolled out of the view sits on an active workspace just the same.
The fix uses both: a tile position means visible; a null means hidden only
where niri gave some *other* window on that workspace a position, which
proves the field is in use; and where nothing on the workspace has one, the
answer comes from whether that workspace is being displayed. Verified live
afterwards -- True, where it had been False.

**`geometry()` still refuses here, and that is correct.** Without a pixel
position there is nothing to compute one from. Only its explanation changed:
it used to assert the window was scrolled out of the view, which was not what
had happened. `window_at()` consequently answers None over a window that is
visibly there on such a session, because a window with no rectangle cannot be
hit-tested -- documented at `_rect`, where that is decided, rather than left
to be discovered.

**What this run does not cover.** Widgets. KaOS packages neither dogtail nor
pyatspi and ships no at-spi2-core, wtype, grim or pip by default, so the
accessibility half needed a root install that is the box owner's to make. A
setup script was left at `~/setup-pyguitest-niri.sh` on that machine; the
pacman half and the venv (dogtail 2.1.0, evdev 2.0.0) are in place, and
`gtk3` is the last piece -- dogtail's `utils.py` runs
`gi.require_version("Gtk", "3.0")` unconditionally at import, so without the
Gtk-3.0 typelib `import dogtail.tree` raises "Namespace Gtk not available",
pyguitest swallows that as a missing optional dependency, and the session
composes without `atspi` at all: input worked, widgets were invisible. Worth
knowing for any Qt-only distribution. Capture is also absent (no `grim`),
though the Screenshot portal is offered as the route.

**`/dev/uinput` is writable here through its ACL** (`crw-rw----+`, the account
in `seat` but not `input`), so with `evdev` installed niri gets a real pointer
*and* keyboard -- `POINTER_MOVE`, `POINTER_BUTTON`, `KEY_EVENT` and
`TEXT_ENTRY` all true. That is a better input story than COSMIC or Debian,
where no permission change helps.

*Corrected 2026-11-04:* the four capabilities were true, but "true" here
meant *declared* -- the device was created -- and no click was checked.
When one finally was (the widget half had arrived by then: the gtk3
typelib is in, `atspi` composes), every click landed at two thirds of its
x and three quarters of its y, because the uinput device had been
declared for the 1920x1080 fallback on this 1280x800 output: the wlroots
branch of the screen-size lookup knew only `swaymsg` and `hyprctl`, and
KaOS has neither. niri's own `Outputs` request is now the source, and the
pointer lands where it is sent -- 22 of 22 placed controls clicked, in
the census described under the native-Wayland geometry caveat above.
The same run showed `connect()` from an ssh shell composing *without* the
niri backend: the greetd-started niri carries no `XDG_CURRENT_DESKTOP`,
so the `compositor wlroots (niri)` line above had come from a terminal
niri itself spawned, and a shell with only `NIRI_SOCKET` reported
`compositor other`. `NIRI_SOCKET` is now a wlroots signature on its own.

## Hyprland changed its dispatch syntax, and what was left after fixing it (2026-10-14)

Omarchy had reached `all controls verified` on 2026-10-13. A day later the
same fixture, same driver, failed with `STATUS CHECK FAILED: 27
interaction(s) did not report` -- every one of them a control reached by
Tab-seeking, each showing the status line of the *previous* control, meaning
the interaction never happened at all.

**One rung down, every window control had stopped working.** The backend
sends `<command> <params>,address:0x...`, the syntax Hyprland has taken for
years. Current Hyprland parses a dispatch as Lua:

    hyprctl dispatch focuswindow address:0x6284119cfb40
    error: [string "return hl.dispatch(focuswindow address:0x6284..."]:1:
           ')' expected near 'address'
     -> Note: dispatch in lua is a shorthand for hl.dispatch(...), your
        syntax might need to be updated.

The daemon answered with an error string, nothing happened, and nothing
raised -- so `activate_window`, `move_window`, `resize_window` and
`minimize_window` had all become silent no-ops. With no window ever focused,
every key `wtype` sent went nowhere, which is the 27 failures.

The Lua API was learned by asking the daemon rather than guessing, through
`hyprctl repl`, whose error messages enumerate what each dispatcher accepts:

    hl.dsp                 -> cursor, dpms, event, exec_cmd, ..., focus, window, workspace
    hl.dsp.window          -> close, float, move, resize, set_prop, ...
    hl.dsp.focus({...})    -> direction, monitor, window, urgent_or_last, last
    hl.dsp.window.move     -> direction, x+y(+relative), workspace, into_group, out_of_group
    hl.dsp.window.resize   -> positions (x & y) or keep_aspect_ratio

`window = "address:0x..."` targets a specific window on any of them, which
none of the error messages mention and all of them accept. Verified through
pyguitest's own API after the fix: `move_window(w, 640, 480)` then
`resize_window(w, 1100, 820)` produced `(640, 480, 900, 700)` and
`(540, 420, 1100, 820)`, where before the fix the window did not move at all.
Which syntax a daemon wants is discovered from its reply, so older Hyprland
keeps working from the same code.

**Focus still cannot be had on that session, and it is not pyguitest's.**
Ruled out, in order: the dispatch syntax (fixed, and `move`/`resize` prove
the channel works); a missing keyboard (`at-translated-set-2-keyboard`,
`main: true`); a lock screen (no lock process, no session-lock layer);
`noinitialfocus` window rules (none, and `misc:focus_on_activate` is true);
the cursor sitting outside the window (moved to (900, 500), inside it, with
`input:follow_mouse` at 1); and `hl.dsp.focus` being wrong (accepted, with
every selector form, and ineffective).

What remains is visible in the window's own record: with the fixture the only
window on the workspace, Hyprland reports it at **`focusHistoryID: 1`**, not
0. Something that is not a window holds position 0 -- a layer surface, of
which this desktop has two, both owned by the shell (pid 1204:
`omarchy-background` and `omarchy-bar`). While a layer surface holds keyboard
focus, no window can take it, `activewindow` answers `Invalid`, and injected
keys go to the shell. An Escape sent through `wtype` did not release it.

Two things follow. `wait_window_focus` is right to return False there, and a
driver that discards that answer turns one diagnosable condition into 27
failures -- all six drivers now check it. And the way out on that box is a
real pointer: `/dev/uinput` is `crw-------` root-only there, with no ACL and
the account outside `input`, so `sudo usermod -aG input <user>` plus a
re-login would let pyguitest click the window, which is how focus normally
transfers away from a layer surface. On the niri box the same device carries
an ACL and is writable without any group change, which is why niri got a
pointer and Omarchy did not.

## Replaying a recording for the first time, and the three bugs it found (2026-10-14)

pyguitest-recorder has recorded and regenerated for a year; nothing had ever
*replayed* what it wrote. Doing it on GhostBSD against the Qt torture-test
fixture found three defects in one sitting, each of which made a generated
script unreplayable, and none of which recording or regeneration could have
revealed.

**1. A scope anchored to a name that was not an identity.** The script opened
with `gui.element(role="page tab list", name="Displays")` and died on
`ElementNotFound` within seconds. Qt publishes a tab bar's accessible Name as
its *selected tab's* label, with an empty description, so "Displays" was a
reading of what happened to be selected while recording. Measured on the live
fixture: three tab bars answered 'Alpha', 'One' and 'Buttons & Toggles', and
selecting the Displays tab renamed the third to 'Displays'. The generator now
refuses that role as a `within=` anchor, the way it already refused nameless
ancestors.

**2. Lookups that resolved into another application.** `gui.menu_item("Help")`
was emitted unscoped, and the accessible tree on a real desktop spans every
running process:

    scoped to the fixture frame : pid 12037, extents (245, 61, 56, 31)
    the script's unscoped call  : pid 1663, /usr/local/bin/mate-panel, no extents

The replay was clicking the desktop panel's Help menu. The recorder rejects a
wrong-pid hit-test while *recording* and says so in its notes; the script it
wrote carried no such scoping. Every generated lookup is now scoped to the
window-ish ancestor the recording saw, a dialog winning over the frame behind
it, with the `gui.button`/`gui.checkbox` sugar kept since every element
factory takes `within=`.

**3. A window binding that silently reassigned a scope binding.** With every
lookup scoped, the frame named "TortureTest" bound as `torturetest_2` and a
later `expect_window("TortureTest")` chose the same identifier and overwrote
it, so `within=torturetest_2` was handed a `Window`. pyguitest refuses that
outright -- "within= takes an Element, not a Window" -- which is how it was
caught. Latent for as long as the reservation ran one way only: the ancestor
binder reserved window names, the window binder did not reserve ancestor
names.

**And one that is not a library bug: an action click on a modal control
deadlocks.** The driver clicks with the pointer; the recorder watched a
pointer click and emitted an accessible-action click, and for a control that
opens a modal dialog those are not equivalent. `gui.button("About
TortureTest").click()` never returned -- AT-SPI answered "Did not receive a
reply", because Qt's bridge does not reply until the modal loop does. The
same shape reproduced on Windows/UIA, where `gui.button("Save As").click()`
returned `0x80131505`, a timeout. Regenerating with `--click-via pointer`
replays the route that was actually recorded and avoids both. It is an
argument that the `auto` default produces unreplayable scripts for any
modal-opening control.

**Where the replay got to.** From dying at line 56 to reaching line 576 of
908 -- two thirds, through buttons, checkboxes, text fields, combo boxes,
menus and dialogs. It does not finish, and the reason is outside pyguitest:
dogtail's `_find_all_descendants` walked the fixture's 702-widget tree, wedged
for over 90 seconds, and the process took `SIGSEGV`. An untraced run of the
same script instead hung until `timeout` killed it at 30 minutes (exit 124).
COSMIC showed the same class of failure the same day, a core dump inside
`get_child_count`. `BackendCallTimeout` bounds a *hang*; nothing in-process
survives a segfault in a native dependency, so this is recorded as a
dependency fragility rather than fixed.

**A performance note worth keeping.** 72 of the script's lines are
`wait_for_idle(pid, timeout=10, interval=0.2)`, and on this box most of them
burn the full ten seconds rather than returning early, because the fixture's
Qt process rarely looks idle. A recording of six and a half minutes therefore
replays far slower than it recorded, which is a property of the sync points
the generator inserts rather than of any one call being slow.

## Replaying on Windows, and why a machine-made recording replays badly (2026-10-14)

The same loop on Windows 11/UIA, against the same fixture, with the three
generator fixes and `--click-via pointer` in place. It got further each time
something was fixed and never to the end, and the reasons are worth more than
the distance.

**A click on a *closed* combo box resolves to the item it displays.** The
script carried five lines of the shape

    gui.element(role=Role.LIST_ITEM, name="100%", within=torturetest_2).select()

and died on the first one: `ElementNotFound`, because selecting a list item
needs the popup open and at replay time it is not. What the recording
actually saw was a click on the *combo box*, whose current value "100%" UIA
publishes as a `LIST_ITEM` child, so the hit-test answered with the child.
This is the same trap the fixture documents for combo boxes and that
`Session.dropdown()` was fixed for in 0.17.0, arriving from the other
direction. Telling, and the reason this is recorded rather than fixed: the
recording *also* captured the `Down` and `Return` that actually changed the
value, so those five `.select()` lines are redundant as well as wrong.
Removing them let the replay continue, which is how the next finding was
reached.

**The timings a machine-driven recording produces are too tight to replay.**
With those lines gone the script reached line 261 and failed on
`expect_window("Open File")`. The trace shows why:

    [  23.5s] line  256 (+  1.0s) gui.menu_item("File", ...).click(via="pointer")
    [  23.5s] line  257 (+  0.0s) gui.move_mouse(torturetest_x + 203, ...)
    [  23.5s] line  258 (+  0.0s) gui.click()

The menu is opened and the item under it clicked in the same instant, so the
coordinate click lands before the menu has rendered and selects nothing.
Nothing is wrong with the generator's inference here: it inserts the waits it
*observed*, and the recording it observed was a torture-test driver clicking
at machine speed while the recorder ran several seconds behind. A human
recording the same sequence leaves gaps to find. This is the sharpest thing
the exercise taught: **a recorder is a fidelity instrument for human input,
and recording a machine driving the same application produces a script that
is accurate about what happened and not replayable as-is.** Both halves of
that matter -- every name in all three recordings checked out (see below) --
and neither is a defect to fix so much as a property to know.

**What the recordings got right.** Checked against the fixture's own
`EXPECTED_CONTROLS` and its source, across all three recorded platforms:

| Recording | Distinct names | Verified controls | Other real widgets | Unexplained |
|---|---|---|---|---|
| GhostBSD (x11) | 29 | 11 | 13 | 1 |
| Windows (win32) | 84 | 40 | 38 | 1 |
| macOS (macos) | 70 | 49 | 14 | 3 |

Not one fabricated name in any of them. The "unexplained" entries all resolve
on inspection: a tab's own long description string, Windows' `System` window
menu, two table-cell coordinates, and `Academy Engraved LET` -- a font the
macOS font chooser offered, which exists on that machine and in no source
file. Scoped lookups, from the fix above: 45, 184 and 57 respectively.

**macOS is the third and last platform that can be recorded at all**, since
capture exists only for `x11`, `win32` and `macos`. Its own run reached
`all controls verified` bar one control, `Undo History`, which reported the
previous control's status line -- the container route was right but it clicked
the row the undo stack's index already sat on, so nothing moved and nothing
was emitted. `drivers/linux.py` had learned that on the same control; the
macOS driver now skips the selected row too.

## A passing torture-test run can cover a fraction of the fixture (2026-10-14)

Three platforms printed the same `all controls verified` on the same day over
very different amounts of the fixture:

| Desktop | Screen | Actable controls on the first tab |
|---|---|---|
| Omarchy / Hyprland | 1920x1080 | 17 |
| Debian 13 / GNOME | 1920x1080 | 17 |
| GhostBSD / X11 | 1024x768 | 13 |
| Pop!_OS / COSMIC | 1280x800 | 7 |

The drivers drop any expected control whose rectangle falls below the status
bar, which is the right call -- a control that is not on screen cannot be
clicked -- but they then verified what was left and printed a verdict that
reads identically to a full pass. GhostBSD's X server offers no mode above
1024x768 (`xrandr` lists 1024x768, 800x600, 640x480 and a maximum of
1024x768), so raising it needs host-side VirtualBox work rather than anything
inside the guest.

Five of the six drivers now print `PARTIAL COVERAGE: N expected control(s)
are outside the visible window` alongside the count they already printed, so
a run over part of the fixture says so. The verdict line is deliberately
unchanged: the controls that were driven really were verified, and treating
"fewer controls" as a failure would make the drivers useless on a small
screen rather than honest about one. `drivers/macos.py` structures the skip
differently and was left untouched rather than patched blind.

## XTest input on a real X11 session: the regime the Mutter run could not reach (2026-11-02)

**Fedora 45, `examples/_xtest_input_validate.py`, 22/22** — inside a private
Xvfb (`1280x900x24`, its own session and accessibility buses), with the `x11`
backend forced.

This closes the caveat on the XTest entry in [Not run live](#not-run-live)
above. That entry records 2 of 21 checks against Mutter and explains why the
19 failures were the probe's design meeting a compositor that routes injected
events by its *own* focus, not the X server's — leaving the script's premise,
that an X window given `XSetInputFocus` really receives what is injected,
sound in principle and measured nowhere. The script's own docstring said as
much: "the design is still sound as an instrument on any compositor where an
X window can genuinely take input focus (a real X11 session, or possibly
KWin/wlroots under XWayland -- unmeasured)."

On a bare X server with no compositor arbitrating focus, the premise holds and
every assertion lands:

- **`input focus is the probe window: True`** — the one precondition the
  Mutter run could not establish, and everything below depends on it.
- **Pointer: 3/3 moves delivered, each as exactly one `MotionNotify`, and
  `pointer_position()` reads back each target exactly.** The "exactly one" is
  what this run showed, not what the check requires: `_validate_pointer_move`
  passes on *any* motion arriving, since a server free to coalesce or split
  motion would otherwise fail a probe about delivery. This is also the
  regime where that readback is unconditionally trustworthy, rather than
  accurate-over-an-X-surface and silently stale elsewhere as it is under
  XWayland.
- **Buttons: press, release and `click()` arrive in order, as button 1, and
  `is_button_pressed()` tracks held and released.** The tier-6 state query
  answering correctly is the half XWayland cannot promise.
- **Keys: `press_key`/`release_key("a")` deliver keysym `a` with
  `is_key_pressed()` tracking it, `type_text("pyguitest")` arrives whole and
  in order, `type_text("X")` arrives upper-case with Shift in its modifier
  state (`0x1`), and `send_keys("^(a)")` arrives as `a` with Control in its
  modifier state (`0x4`).** On Mutter this last one could only be inferred
  from readline's behaviour in a terminal; here it is read off the event.

So the "XWayland: reaches X11 clients only" note stays exactly as written —
it is about XWayland, and this run is not one. What the two runs now say
together is that `X11Backend`'s input half is correct where an X window can
hold focus, and that on Mutter the limitation is in *aiming* rather than in
injection.

**What this does not cover.** No compositor is running, so nothing here says
how KWin or a wlroots compositor routes XTest under XWayland — still
unmeasured, and still flagged as such above. The probe is a raw X window, so
no toolkit's own key handling is exercised. The harness for it is not in the
repository: it was a throwaway Xvfb wrapper, and the script needs only a real
X server with no window manager, which `Xvfb` plus a private `dbus-run-session`
provides in about a second. Note that a window manager *is* needed to
exercise `move_window`/`resize_window` from the same script, since those go
through `_NET_MOVERESIZE_WINDOW` and do nothing without one — those claims are
covered by the sway and GNOME harnesses instead.

## Launching a native macOS application as one: TextEdit, end to end (2026-11-05)

**macOS 26.7 (Tahoe), real TextEdit, every check green** — the live half of
`tests/test_macapp.py`, whose own docstring points here. The two measured
failures that motivated `pyguitest.macapp` first, reproduced deliberately on
this box before the fix existed:

- `start_app([".../TextEdit.app/Contents/MacOS/TextEdit"])` — the binary,
  exec'd the way example 04 launches gedit — was **killed with SIGKILL at
  launch**: exit status 137, deterministic across repeated runs, no crash
  report written, no window. The measured shape of launch-constraint
  enforcement, whatever the exact kernel path.
- `start_app(["open", "-a", "TextEdit"])` launched the app, but the
  `Application` tracked `open` itself: `pid` named a process that exited
  within a second (`returncode` 0), `is_running()` answered False under a
  live window, and `terminate()` left the real TextEdit — a different pid —
  running, measured by `pgrep` after the call.

With the bundle launch in place, on the same box, the same day:

- **All three spellings launch and track the real process**: the bare name
  (`["TextEdit"]`), the bundle (`["/System/Applications/TextEdit.app"]`),
  and the bundle's own binary — the one that used to die — each produced an
  `Application` whose `pid` matched `pgrep -x TextEdit` exactly.
- **The lifecycle means what it says now**: `is_running()` True under the
  window; leaving the `with` block really quit the app (`pgrep` empty);
  `restart()` produced a fresh instance (new pid, old one gone) — new
  instances every time, so nothing reactivates a copy the caller does not
  own.
- **`wait_for_window(pid=app.pid)` found the window every time, titled
  `'Untitled'`** — the title that makes name-based waiting fail silently for
  a document-based app, and the reason the `pid=` filter exists.
- **A typed round trip landed**: with the input backend composed in
  (`connect(backend=["macos", "macquartz"])`, TEXT_ENTRY True), text typed
  at the focused window came back out of TextEdit's own AX tree.

**What this does not cover.** One application, Apple's own, on one box: a
third-party (non-SIP) bundle has not been tried, so whether the direct-exec
SIGKILL is specific to `/System/Applications` bundles is unmeasured — moot
for the fix, which never execs the binary, but open as a fact. `returncode`
on this path is 0 for any observed exit by design (launchd is the parent;
the real status is not observable from here), and that caveat is asserted in
the unit tests rather than here.

## Launching a Windows packaged application as one: Calculator, end to end (2026-11-05)

**Windows 10 22H2, real Calculator, every check green** — the live half of
`tests/test_winapp.py`, same day and same shape as the macOS TextEdit entry
above. The measured failure that motivated it first, reproduced
deliberately before the fix existed:

- `start_app(["calc.exe"])` launched a Calculator, but the `Application`
  tracked the System32 stub: `is_running()` answered False with
  `returncode` 0 within three seconds of a live window, the window's pid
  did not match `app.pid`, and `app.terminate()` left the Calculator
  running — a different pid, confirmed by `tasklist` after the call. The
  Windows twin of `open -a`.

With the AUMID launch in place, on the same box, the same day, driven from
the interactive session through the usual Scheduled-Task path:

- **Both spellings launch and track the real process**: the bare AUMID
  (`Get-StartApps`' `Microsoft.WindowsCalculator_8wekyb3d8bbwe!App`) and
  the Explorer spelling (`shell:AppsFolder\<AUMID>`) each produced an
  `Application` whose `pid` matched the running `Calculator.exe` exactly.
- **The lifecycle means what it says, with real exit codes**: `stop()`
  genuinely ended the instance this session started and returned 1 —
  `TerminateProcess`'s code, read off the process handle, not a sentinel;
  `restart()` produced a fresh instance (new pid, old one gone); leaving
  the `with` block stopped the Explorer-spelling instance the same way.
- **Popen kwargs are refused loudly**: `env=` raised the documented
  ValueError naming the limitation, rather than being dropped.
- **The frame-host fact, measured**: the Calculator's window reported
  `ApplicationFrameHost.exe`'s pid, not the app's, so
  `wait_for_window(pid=app.pid)` answers None for a UWP-hosted window —
  find those by `title`. Measured on a UWP app specifically; a packaged
  full-trust (desktop bridge) app owns its windows and was not among what
  this session drove, so `pid=` is documented as the filter to prefer
  where it works rather than as broken for everything packaged. The `pid=`
  filter works as intended for classic executables (the same session
  verified `notepad.exe` end to end by pid), and the lifecycle calls act
  on the real application regardless.
- **The adapter's own unit tests ran on real Windows**: the suite on the
  box (2302 passed, 84 skipped) includes the four handle-backed
  `PackagedAppProcess` tests, which only execute on `nt` — including the
  real-exit-code assertion.

**What this does not cover.** One packaged application, Microsoft's own,
on one Windows 10 box; Windows 11 (whose `notepad.exe` is itself
store-packaged) has not been tried. The single-instance reactivation
behaviour — an already-running instance's existing pid coming back — is
documented from the API's contract and one accidental encounter with a
leftover instance, not from a dedicated measurement; the creation-time
check that now refuses to adopt such an instance is therefore reasoned
from `GetProcessTimes` and unit-tested, with its live encounter still
owed. No desktop-bridge (packaged full-trust) application has been driven
either, which is why the window-lookup guidance distinguishes the hosted
case it did measure from the one it did not.

## The review fixes to both application-launch paths (2026-11-06)

**macOS 26 Tahoe (Darwin 25.6.0) and Windows 10 22H2, both green** — the
live half of the fixes made to the two modules above after review. Each item
is the thing that was actually wrong, measured working:

- **The case-variant bundle executable, on a real system app.** The old
  text comparison against `CFBundleExecutable` sent
  `/System/Applications/TextEdit.app/Contents/MacOS/textedit` to `Popen`,
  the exact path measured earlier as SIGKILL-at-launch. The volume was
  confirmed case-insensitive (the variant `os.path.exists`), and the
  `samefile` check now resolves it to the bundle — while a helper beside
  the executable still does not.
- **The `kqueue` exit watch, against a launchd-owned process.** The watch
  registered on a real TextEdit launch, answered `None` while the app was
  up, reported the exit within 0.1s of `terminate()`, and stayed latched
  afterwards. A pid nothing may watch (`999999`) correctly falls back to
  the `os.kill` probe.
- **The disowned launch cleans up after itself.** `launch_bundle(timeout=0.001)`
  raised, and the application it had already asked for *was* seen running
  (`pgrep` found it) and was then terminated by the completion handler 0.2s
  later — the leaked-window shape, closed. Repeated with `pgrep` before,
  during and after: nothing left behind.
- **A finite Windows timeout is no longer a sentinel.** `timeout=4294967.296`
  and `timeout=4294967.295` both used to convert into a wait Windows reads
  as zero or as forever; both now keep waiting past five seconds, as a
  ~fifty-day timeout should, and the same wait returns the real exit code
  (1) promptly once the process is killed. An ordinary `timeout=1.0` still
  raises `TimeoutExpired` at 1.00s, and a 5,000,000-second wait was still
  blocking after six seconds and then resolved on the kill — so the slicing
  neither expires early nor delays the signal.
- **`terminate()` on an already-exited packaged process no longer raises.**
  The process was killed out from under the adapter and `terminate()`
  returned silently, with the real exit code preserved.
- **Repeated activate/stop cycles, with COM balanced.** Four full
  activate-terminate-wait cycles ran back to back on one thread, each
  reporting its own pid and the real exit code, after the
  `CoInitialize`/`CoUninitialize` pairing was corrected. Nothing in Python
  can observe the apartment's reference count, so what this shows is that
  balancing it did not break activation.

Two things this deliberately did **not** show. Calculator's second
activation returned a *new* pid rather than its existing one, so the
single-instance reactivation the creation-time check exists for still has
no live encounter — what the run does establish is the absence of false
positives: a freshly activated instance was never mistaken for a
pre-existing one, across six separate activations. And `adopt_existing=True`
was exercised, but on an instance that was itself fresh.

The unit suites for all three touched modules were also run on both boxes
(`test_macapp.py`, `test_winapp.py`, `test_app.py`): green on each. One
test of mine was genuinely wrong and Windows caught it — a planted
extensionless file is not executable there, since `PATHEXT` decides, so the
PATH-search assertion now checks the search path handed to `shutil.which`
and the file-planting variant is POSIX-only.

## macOS input in automatic composition, and a cross-platform replay matrix (2026-11-06)

The question was whether a script recorded on one desktop drives the *same
controls* when replayed on another, and the measurement was built to answer it
without taking a script's exit status as evidence: one Qt fixture of pinned
size, with every control's accessible name set by hand, writing a JSONL
journal of each interaction it actually received. A recording's journal
against a replay's journal is the verdict — which matters, because a
coordinate click that lands on the wrong widget still exits zero.

Recorded on Linux Mint (X11, XRecord) and on Windows 10 (win32 hooks),
then each generated script replayed on seven desktops: Mint X11, GhostBSD
X11, Ubuntu GNOME under XWayland, COSMIC, Hyprland, Windows 10 and macOS 26.7.

**What this found in pyguitest.** `macquartz` was registered `opt_in`, and it
is the only input backend on macOS, so a plain `connect()` there reported no
`KEY_EVENT`, `POINTER_BUTTON`, `POINTER_MOVE`, `POINTER_SCROLL` or
`TEXT_ENTRY` — the one platform of the three whose input backend was left out
of automatic composition. Every script pyguitest-recorder generates opens a
plain `connect()` and then `gui.require(...)`, so each raised
`CapabilityUnsupported` on its first statement and drove nothing at all. The
flag guarded the constructor's PostEvent *request*; that moved behind
`request=True` and the flag went, which is what `macos` had already done with
Accessibility. Verified after the change: a plain `connect()` composes
`macos+macquartz+capture:screencapture+clipboard:pbcopy` and reports the
input capabilities, and a Mac without the PostEvent grant still reports none
of them, so `require()` refuses by name rather than letting an injected event
go nowhere.

Checked for regression on the other six, since the factory now runs
everywhere: on Mint, Hyprland and GhostBSD `_macquartz_factory` answers None
as it must, the composed backend string is unchanged, and all five non-macOS
boxes still replay the whole sequence.

**Where the replay matrix stands.** Ten of fourteen box-and-direction
combinations drive all six controls in the recorded order. Mint X11, GhostBSD
X11, Ubuntu GNOME/XWayland, Hyprland and Windows 10 pass from both recording
origins; the two scripts render identical calls.

The two that do not, and why:

- **COSMIC** drives five of six, losing the text field every run. `focus()`
  reports the field focused and `set_text` lands its text there, both
  confirmed by reading the element back; what goes missing is the Return that
  commits it. Not the window activation before it — all three orderings were
  0/3 here and 3/3 on Mint — so it reads as a keystroke-delivery race on this
  compositor and is not yet explained.
- **macOS** drives three of six and then cannot find the page tab. Qt's AX
  bridge publishes a tab as a bare `AXRadioButton` under an `AXTabGroup`,
  with an empty subrole, and a list row as an `AXRow` carrying no title at
  all — its text lives on a descendant `AXStaticText`. Reporting the tab as a
  `page tab` is affordable (four radio buttons in the whole window, so the
  parent read is bounded to a rare role) but it would change `Element.role`
  on this platform, and `pyguitest-torture-test`'s macOS driver filters tab
  children on `role == "radio button"` and documents that as a platform fact.
  So it is a coordinated change rather than a patch, and it is not made here.

**One platform behaviour worth recording on its own.** On macOS, two
accessible actions issued less than about 200ms apart are observed by the
application **out of order**. Reproduced with both elements resolved in
advance so the calls are back to back: at a 0ms and a 50ms gap the later
action's effect is journaled first, every time; at 200ms the order is
correct. `AXUIElementPerformAction` returns in about 2ms and the effect is
delivered on the application's own runloop, so a push button's press can land
after a check box's toggle that was asked for later. It does not change which
controls are driven, but ordering between two rapid actions is not guaranteed
there — which is an argument for the recorder emitting the waits it observed
rather than compressing them away.

## Closing the gaps the replay matrix left open (2026-11-06)

The [matrix entry above](#macos-input-in-automatic-composition-and-a-cross-platform-replay-matrix-2026-11-06)
left two desktops short: COSMIC drove five of six controls and macOS three.
Both were root-caused by measurement rather than reasoning, and both are
fixed. Every box-and-direction combination now drives all six.

**COSMIC was losing every key that was not typed text.** The symptom was a
`set_text` whose committing Return never arrived. It was not timing — no
delay up to three seconds helped — and not keyboard focus, which was proved
by typing an ordinary character into the same field straight afterwards and
watching it land. What separated it was comparing the two paths: `type_text`
followed by Return committed every time, and `set_text` followed by Return
never did. `type_text` goes through `wtype`; so, it turned out, did
`tap_key`. On this compositor `wtype -k Return` exits zero and nothing
receives it, while its typing arrives normally — and `uinput`, which can send
the key, was sitting in the same composite shadowed by it, because both claim
`KEY_EVENT` and composition order preferred `wtype`. Forcing the session to
compose `uinput` instead took the commit from none to every time, which is
what identified the shadowing as the bug rather than the compositor.

`ExternalTool.withheld_on` is the fix: a per-compositor, per-capability
withholding, because dropping `wtype` outright on COSMIC would have cost the
only keymap-safe way to type there. It keeps `TEXT_ENTRY` and gives up
`KEY_EVENT`. Verified afterwards on the box: `KEY_EVENT` served by `uinput`,
`TEXT_ENTRY` still served by `input:wtype`. sway and Hyprland are untouched,
and Hyprland — which had always passed — still does.

**macOS could not find a tab or a list row, and could not select either.**
Three separate things, measured from the AX tree directly:

- A tab is an `AXRadioButton` inside an `AXTabGroup`, and a list row an
  `AXRow` inside an `AXList`. Neither carries a subrole — both were empty —
  so the container is the only thing distinguishing them from an ordinary
  radio button and a table row. `role="page tab"` and `role="list item"`
  therefore matched nothing at all on a Mac.
- The `AXRow` publishes an empty title, description *and* value. The text a
  person reads sits on an `AXStaticText` child, so a row plainly visible on
  screen had no accessible name to be found by.
- `Element.select()` wrote `kAXSelectedAttribute` and refused where none was
  published — which is every Qt tab. A Qt list row publishes no press either,
  so only its rectangle is left.

Reading those two roles in context costs one parent read, and only for an
element whose own role is one of the two — four `AXRadioButton`s in the whole
fixture window. `select()` now ends at `click()` for the roles whose
activation is their selection, which already knew to try `AXPress`, a value
write, the selected write, and then the rectangle. A push button still
refuses to be selected.

`pyguitest-torture-test`'s macOS driver read tabs as `radio button` and
documented that as a platform fact; it now accepts either spelling, so it
works against both sides of this change.

**What is left is not a defect but a property worth knowing.** On both
Windows and macOS the order in which an application *observes* two
accessible actions issued in quick succession is not guaranteed. Measured:
macOS inverted a button-then-checkbox pair at a 0ms and a 50ms gap, every
time, and ordered it correctly at 200ms — `AXUIElementPerformAction` returns
in about two milliseconds while the effect is delivered on the application's
own run loop. In the full replay macOS inverted that same pair by 83ms and
Windows inverted a radio-then-row pair by 78ms, though Windows ordered the
button-and-checkbox pair correctly even back to back, so it is pair-dependent
there rather than universal. All six controls are driven on every desktop
either way; a test whose *meaning* depends on the order of two rapid actions
needs a wait between them, which is also why a recorded script keeps the
pauses the recording observed rather than compressing them away.

## A dead process's pipe does not report the same errno on Windows as on POSIX (2026-11-07)

`Application.restart()` closes the pipes of the process it is replacing, and
a process that has already exited makes that close fail. The guard for it
used to be `except BrokenPipeError`, which is correct on POSIX and silently
wrong on Windows. Measured on both, closing the `stdin` of an exited child
after writing enough to fill the pipe buffer:

| Platform | Exception | errno |
|---|---|---|
| Debian (CPython 3.13) | `BrokenPipeError` | 32 (`EPIPE`) |
| Windows 11 build 26200 (CPython 3.13) | `OSError` | 22 (`EINVAL`) |

Windows raises the base `OSError`, **not** a `BrokenPipeError` -- so no
`except BrokenPipeError` can catch it, however the code is arranged, and
`restart()` on Windows propagated the close failure of a process it had
already successfully replaced. `stdout` and `stderr` closed clean on both
platforms; only the write side faults. The guard is now a frozenset of both
errnos, so a close failure that means something else still raises.

## COSMIC with an X server present: the window family picks the blind member (2026-11-07)

Measured on Pop!_OS 24.04 / cosmic-comp over ssh, with the session's own
environment supplied by hand -- `XDG_RUNTIME_DIR`, `WAYLAND_DISPLAY`,
`DBUS_SESSION_BUS_ADDRESS`, `XDG_CURRENT_DESKTOP=COSMIC`, and **`DISPLAY=:0`**.
That last one is the whole entry: a real COSMIC session sets it (read out of
`cosmic-panel`'s own `/proc/<pid>/environ`) and runs Xwayland, so a script a
user starts from a terminal on that desktop composes `x11` as a member. Every
previous COSMIC round here was driven over ssh *without* it, which composes no
`x11` at all -- so the configuration this file has been validating is not the
one a person sitting at the desktop gets.

With `DISPLAY` set, members are `['cosmic', 'input:wtype', 'uinput',
'clipboard:wl-copy', 'x11']` and the window family splits:

| capability | `provider()` | `_window_family_provider()` |
|---|---|---|
| `WINDOW_LIST` | `cosmic` | **`x11`** |
| `WINDOW_GEOMETRY` | `cosmic` | **`x11`** |
| `WINDOW_MINIMIZE` | `cosmic` | `cosmic` |
| `WINDOW_RESIZE` | `x11` | `x11` |

Two separate faults follow, and only one of them is fixed.

**Fixed: an operation reached a member that cannot read the handle.** With one
`zenity` window open, `cosmic.windows()` named it and the composite then
handed that cosmic-issued `Window` to `x11`:

```
geometry             -> WindowNotFound: window is gone: 'int' object has no attribute 'get_geometry'
is_window_viewable   -> WindowNotFound: window is gone: 'int' object has no attribute 'get_attributes'
```

"Window is gone" for a window that was on screen. Routing a window operation
to the member that *issued* the window (`CompositeBackend._route_window`,
0.24.0) answers both correctly against the same live window:

```
geometry             -> (490, 118, 300, 200)
is_window_viewable   -> True
```

**Open: `windows()` itself comes from the member that cannot see the
windows.** `_window_family_provider` prefers a lister that can also *place*
windows, which on this desktop means `x11` -- and `x11` cannot see native
Wayland clients at all:

```
composite windows()  -> []
cosmic.windows()     -> ['ComposeProbe']
x11.windows()        -> []
```

So on a COSMIC desktop as a user actually has it, every window lookup finds
nothing. `niri` on KaOS shows the identical split (`WINDOW_LIST` and
`WINDOW_GEOMETRY` provided by `niri`, family `x11`), measured the same day
with no window open, so the blindness there is structural rather than
demonstrated.

The rule exists for a real crash in the other direction -- on Xfce, AT-SPI
won `WINDOW_LIST` and `move_window` then handed an AT-SPI frame reference to
X11Backend, which died inside python-xlib (see the Xfce entry above). What
distinguishes the two cases is whether the losing member is an *authoritative*
window source for its own desktop: a compositor backend serves
`WINDOW_AT_POINT` or `WINDOW_EVENTS` (`_COMMON` carries the first, `cosmic`
and `niri` both carry them), and AT-SPI serves neither. Deferring the override
when the normal provider serves either would fix COSMIC and niri without
reopening Xfce -- **not done here**, because it changes which member lists
windows on every multi-member desktop and the Xfce box was down on the day.
Validate it there before trusting it.

> **Closed 2026-11-29.** That is the fix that landed, validated on the
> Xfce-shaped composition the paragraph above asked for -- see
> [The window family, asked whose answer to trust](#the-window-family-asked-whose-answer-to-trust-2026-11-29).
> The COSMIC and niri measurements here are still the last ones taken on
> those desktops, both of which predate the fix.

## WINDOW_CLOSE and WINDOW_MAXIMIZE, live across the fleet (2026-11-12)

The two new window operations, driven end to end on real desktops the day
they were written. The fixture is a GTK3 window whose `delete-event` handler
vetoes the close and raises a "Save changes?" dialog when its check button is
active -- so both directions of `close_window`'s contract are observable: a
clean window must go away, and a dirty one must prompt *instead of* going
away.

**Mint (Cinnamon, X11).** `close_window` → the fixture logged the manager's
`WM_DELETE_WINDOW` arriving as an ordinary delete-event, the clean window
closed (`wait_window_close` True), and the dirty one stayed with pyguitest
itself then finding the `Save changes?` dialog by title. `maximize_window`
grew the window from its 640x480 to the full work area, `is_window_maximized`
read True, restore cleared it.

**COSMIC (native Wayland, `windows` + `atspi` members, so cosmic owns the
window family).** Same two close directions through the toplevel manager's
`close` request -- the request the backend's header had documented as "bound
but not surfaced" since the file was written. The maximize run found a real
bug the unit fakes cannot see: the *write* visibly took (the geometry grew to
the work area) while a poll of `is_window_maximized` answered False for as
long as nothing else drained the socket -- the compositor pushes the state
array, but pushed events sit unread until something reads. The fix is the
same `_refresh()` every sibling read makes, and the regression pin is a
`_refresh`-call assertion, because the test harness's event delivery bypasses
the socket and cannot catch it any other way.

**niri (KaOS).** `CloseWindow` closed a real kitty window -- the first window
write this backend serves beyond resize and activate, niri having no
minimize but a perfectly good close.

**GNOME (Ubuntu 26.10, Shell 51, both extension eras).** Before the
extension update: the running 0.4.0-era copy has none of the new methods,
and the backend composed normally with both capabilities absent and typed
refusals -- the probe's graceful-degradation contract, live. After installing
0.6.0-close-maximize and a reboot: both capabilities advertised, the full
maximize/read/restore cycle ran, the clean close went away and the dirty
close prompted. This run also exercised the corrected maximize era-bridge
against the Mutter that disproved the first draft: the live Meta-51 GIR
shows `Meta.MaximizeFlags` *survives* while `maximize()` lost its argument
and `get_maximized()` is gone (the break is Mutter 49 by upstream window.h;
48.0 still has both old forms) -- so the era is probed by `get_maximized`'s
presence, and the state is read through the `maximized-horizontally`/
`-vertically` properties, which exist in every era.

**macOS (Sequoia 15.8.1).** `close_window` pressed a real TextEdit window's
AX close button and the window went away. WINDOW_MAXIMIZE is withheld here
by design -- zoom is not maximize -- and the suite pins that.

**Windows 10 (native).** The full win32 test file passed on the real
platform, and `IsZoomed`/`PostMessageW` resolve against the real user32 with
`SW_MAXIMIZE` = 3. Both calls have since been driven against live
interactive windows — a Scheduled Task with `/IT`, because an SSH shell is
Session 0 and has no desktop — on two Notepads holding differently named
documents, so "which window is in front" has an answer:

- `close_window` posted `WM_CLOSE` to a window with unsaved text and
  Notepad put up its own *Save changes?* prompt instead of exiting, which
  is what distinguishes the graceful route from a kill: the post reached
  the application's window procedure and the application decided. Declining
  the save let the client exit of its own accord (code 0) and the window
  went; the same post to a window with nothing unsaved exited straight
  away, with no prompt. Posting to that handle again raised
  `WindowNotFound`.
- `maximize_window` zoomed the target (`IsZoomed` true, 864x597 → 1168x840)
  and `maximize_window(maximized=False)` cleared it.
- **The `SW_MAXIMIZE`-activates side effect does not happen.** It was
  recorded here, and in three docstrings, as a documented Windows-only
  behaviour callers had to work around. Three trials, alternating which
  Notepad was maximized while the other held the foreground, sampling
  `active_window()` at 0.1s, 1s and 3s after the call: nine samples,
  `IsZoomed` true in all three trials, and the foreground window unchanged
  in all nine. Cross-process activation is what Windows' foreground-change
  restrictions refuse, and another application's window is the only kind
  pyguitest maximizes. The docstrings now record the measurement and tell
  callers to depend on neither direction.

Still unit-only there, and now for a known reason: `close_window`'s split
between `ERROR_ACCESS_DENIED` and `ERROR_INVALID_WINDOW_HANDLE`. The live
run above never reached it — `_hwnd` resolves the handle first and raises
`WindowNotFound` for a window that has gone, so the only way into the error
branch is a post that fails on a window `_hwnd` accepts, i.e. the UIPI
refusal from an elevated window. That needs an elevated target this suite
does not create.

~~Not yet run live: sway and Hyprland close (no box up; the Hyprland Lua
spelling `hl.dsp.window.close` is from the daemon's own enumeration recorded
in this file), kdotool close (KDE box down; `windowclose` is in kdotool's
documented command set -- the same README whose explicit "MISSING:
maximized_vert, maximized_horz" is why KWin gets WINDOW_CLOSE and not
WINDOW_MAXIMIZE).~~ — **all three closed 2026-11-14.** Each was driven by
opening a real client, calling `close_window`, and then asking the
compositor whether the window had gone *and* the client whether it had
exited of its own accord: a non-negative exit code is what distinguishes
the graceful toplevel-close these backends promise from a process being
signalled.

| Backend | Session | Client | Window gone | Client exit |
|---|---|---|---|---|
| `sway` | private headless sway 1.12 on Ubuntu 26.10 | `foot` | yes | 1 |
| `hyprland` | live Omarchy session | `foot` | yes | 1 |
| `kdotool` | live Fedora 44 KDE session | `konsole` | yes | 0 |

Each composed the backend under test (`sway+atspi+input:wtype+uinput`,
`hyprland+atspi+input:wtype+...`, `kdotool+atspi+uinput+...`) and reported
`WINDOW_CLOSE` supported before acting. The sway run is also proven
non-vacuous: with `close_window`'s `_command(window, "kill")` replaced by a
`return None`, the same probe reports the window still listed and the
client never exiting. The headless sway was private to the run — the script
refuses to start without `wtype`, because a uinput device created against a
seat-less sway would type into the live desktop instead.

~~Still not run live: the Windows `WM_CLOSE` post and the
`SW_MAXIMIZE`-activates side effect against a live interactive window, which
is the paragraph above this one.~~ — **both run 2026-11-17**; the `WM_CLOSE`
post behaves as documented and the activation does not happen at all. See
the Windows 10 paragraph above.

## The PR #77 review round, live (2026-11-17)

Three of that round's fixes are about what a desktop does rather than what
the code says, so each was driven on a box, and each with its opposite
arranged on the same running application — a fix that only ever sees the
case it repairs has not been tested.

**macOS (Sequoia 15.8.1): two AX windows on one rectangle.** A window
handle here is a CoreGraphics window number, and the AX element behind it is
found by matching the frame rectangle — the only join the two APIs offer,
and not an identity. Three TextEdit documents were placed on three distinct
rectangles: `close_window` resolved one and closed it. Two of the remaining
windows were then moved onto a single rectangle (both already 360x280, so
one move collapsed them) and the same `close_window` refused with
`CapabilityUnsupported`, naming the shared rectangle as the reason — and
left **both** windows open, which is the point: the old code pressed
whichever close button it found first, so the neighbour's document could go
instead. The unambiguous close in the same run is what makes the refusal
mean something other than a resolver that never works.

**Ubuntu 26.10 (private headless sway): clicking a modal-dialog opener.**
The Qt fixture's `Save As…` menu item runs `QFileDialog.getSaveFileName` in
its action handler, which spins its own event loop, so a **synchronous**
AT-SPI `DoAction` cannot get its reply until the dialog closes — and holds
the accessibility connection while it waits. Three things were measured
before anything was changed, each with the dialog confirmed open and the
action call confirmed still blocked:

- `click()` raised dogtail's `ActionNotSupported` ("Did not receive a
  reply") 12.3s later, about an action that had already opened the dialog;
- an uncached read issued meanwhile took **11.7s**, landing only when the
  action's own timeout released the connection (reads afterwards: 2.0–2.6s)
  — so calls serialize behind a pending action;
- and once that abandoned call was in place, **nothing reached the dialog**.
  Scoped inside the dialog's own frame — the fixture has five `Cancel`
  buttons and 325 text fields of its own, so an unscoped lookup proves
  nothing — its filename field stayed `untitled.txt` when typed into, its
  own `Cancel` button's accessible click did not close it, and Escape did
  not either, in four runs of five. Reads inside it worked throughout.

That last one was first taken for a compositor flake and nearly recorded as
one. It was not: dispatching the *same* action asynchronously, with no
pyguitest change at all, made the same dialog fully usable — which is what
identified the abandoned synchronous call as the cause rather than the
dialog, the toolkit or sway.

After the fix, same box and fixture, repeated across several runs:
`click()` returns in **1.5s** instead of raising at 12.3s, an enumeration
issued while the handler is still running takes **2.6s** instead of 11.7s,
the dialog is in the accessible tree, **it can be driven and dismissed** —
its own `Cancel` button closes it every time — and an ordinary non-blocking
push-button click behaves exactly as before, which is the negative control:
a fix that had merely stopped reporting action failures would show up here.

One correction to an earlier draft of this entry, which claimed typing into
the filename field and Escape as settled after-results because they both
worked in the run it was written from. They are not settled: across later
runs typing reached that field sometimes and not others, and Escape closed
the dialog sometimes and not others. **Keyboard delivery to this particular
Qt file dialog is unreliable on this compositor independently of the fix** —
measured separately, three trials, where one Escape did not close it in 15s
and nor did a second, while its own Cancel closed it immediately. What the
fix settles is the part that was never intermittent: before it, *nothing*
reached the dialog at all, its own Cancel included; after it, the dialog is
reachable and dismissable. That is also why the torture driver now presses a
dialog's own cancel control rather than trusting Escape.

**The asynchronous dispatch, swept across the fleet.** The change is in the
shared AT-SPI backend, so one compositor proves nothing about the rest. Two
questions per desktop, and the first matters most: the route is *optional* —
if the accessibility bus cannot be dialled, `_perform_action` falls back to
the synchronous call and the fix silently does nothing there. A sweep is the
only way to know it engages.

Driven against a purpose-built app rather than a fixture, so the same probe
runs everywhere regardless of which toolkits a box has: one button whose
handler calls `QDialog.exec()` — a nested event loop *inside* the handler,
the same shape as `QFileDialog.getSaveFileName` — one whose handler returns
at once as the negative control, and a label read through AT-SPI to confirm
a click landed rather than trusting what the automation says about itself.

| Desktop | Session | Address source | Blocking click | Enumeration while blocked |
|---|---|---|---|---|
| Ubuntu 26.10 (GNOME/Mutter) | wayland | `org.a11y.Bus.GetAddress` | 0.1s | 132 buttons, 0.9s |
| Fedora 44 (KDE/KWin) | wayland | `org.a11y.Bus.GetAddress` | 0.0s | 116 buttons, 0.9s |
| Pop!_OS 24.04 (COSMIC) | wayland | `org.a11y.Bus.GetAddress` | 0.0s | 3 buttons, 0.0s |
| Omarchy (Hyprland) | wayland | `org.a11y.Bus.GetAddress` | 0.0s | 3 buttons, 0.0s |
| KaOS (niri) | wayland | `org.a11y.Bus.GetAddress` | 0.0s | 3 buttons, 0.0s |
| Linux Mint 22.3 (Cinnamon) | **x11** | **X11 root-window property** | 0.7s | 91 buttons, 1.4s |
| GhostBSD 26.2 | **x11** | **X11 root-window property** | 0.0s | 11 buttons, 0.8s |
| Debian 13 | wayland | `org.a11y.Bus.GetAddress` | route only — see below | |

Seven of the eight ran the full behavioural check and every assertion passed
on every one: the route opened, an ordinary click still landed, the click on
a modal-opening handler returned **without raising**, the dialog opened, an
enumeration issued meanwhile answered in at most 1.4s, and the dialog was
reachable and dismissed through its own button with the handler then
completing. Against the synchronous route the same call raised after 12.3s
and the same enumeration took 11.7s.

**What that sweep did *not* exercise, found by instrumenting the dispatcher
rather than trusting the green results.** The first version of this probe
drove a push button whose handler opens the dialog, and reported the click
returning in 0.0s — which cannot be a reply from a handler that has not
returned. Wrapping `_dispatch_action` to record, per call, whether a reply
landed settled it: **Qt answers a button's `DoAction` before running its
handler.** Ten ordinary clicks replied in 21–35ms, and so did the blocking
one. So no button can reach the no-reply path whatever its handler does, and
that path — the one this fix is *for* — had been exercised only by the
original sway measurement.

Closed by giving the probe app a **menu item** wired to the same handler,
which is the control Qt invokes synchronously. That asymmetry is also why
the defect first appeared on `Save As…` and never on a button. Re-swept:

| Desktop | 10 ordinary clicks | Menu-item dispatch | Reply | Raised |
|---|---|---|---|---|
| Fedora 44 (KDE) | 21–31ms | 1.504s | none | nothing |
| GhostBSD 26.2 | 21–39ms | 1.502s | none | nothing |
| Linux Mint 22.3 | 22–144ms | 1.516s | none | nothing |
| KaOS (niri) | 21–46ms | 1.501s | none | nothing |
| Omarchy (Hyprland) | 21–104ms | 1.501s | none | nothing |
| Pop!_OS (COSMIC) | 21–35ms | 1.514s | none | nothing |

Six desktops, both X11 boxes and the BSD among them, each showing the
dispatch running the full settle window with no reply and `click()`
**returning rather than raising** — which is the behaviour the fix adds
where dogtail's `ActionNotSupported` used to surface. The ordinary-click
column is the other half of the answer: the reply does reach the private
main context, in tens of milliseconds, so the settle window costs nothing on
an action that replies. An earlier worry that every click might pay 1.5s —
if the connection read its messages on a context nothing here iterates —
is measured false.

Two things the sweep settled that no single box could. **The X11
root-window-property branch of `_a11y_bus_address` is now exercised** — on
Mint and on GhostBSD, the only sessions where `WAYLAND_DISPLAY` is unset and
libatspi reads the property rather than asking the session bus; every
Wayland box takes the `gdbus` branch and can never reach it. And
**GhostBSD's runtime path has a different shape**
(`/var/run/xdg/<user>/at-spi/bus_0` against Linux's `/run/user/1000/...`),
which is the non-Linux case the address parsing had never seen.

Debian 13 is route-only: its one PyGObject-capable interpreter has no
PySide6, so it can drive but cannot host the probe's own app. The route
check there opened a connection like the rest.

**macOS (Sequoia 15.8.1): the same question, answered the other way.**
`macos.py` calls `AXUIElementPerformAction` directly — synchronous, and with
no bound of its own — so the obvious worry was that a modal handler blocks
it the way the AT-SPI call was blocked, and that the fix above was only half
a fix. Measured rather than inferred, with TextEdit's `Open…` (a modal
panel) driven through its accessible action: `click()` returned in **0.0s**
and did not raise, the panel appeared, all three AX reads afterwards
answered, and Escape dismissed it on the first attempt. AppKit does not keep
the AX call waiting on the menu action, so there is nothing to fix here and
the asynchronous dispatch belongs in the AT-SPI backend alone. Windows is
not measured here: UI Automation specifies `Invoke` as returning without
waiting for the action to complete, which is the same shape as this result.

While that fixture was open, two findings about the torture-test contract
rather than pyguitest. The second of them was first written up here as a
contract error on the strength of a measurement that was real but aimed at
the wrong element, so it is recorded with the correction rather than
quietly amended:

- The File menu's `Open…` and `Save As…` were in **neither**
  `MENUS.dialog_items` nor `skip_items`, so the menu walk clicked them as
  ordinary leaves and left a modal `QFileDialog` standing over every later
  leaf. A real gap, and the cascade those sets exist to prevent. Fixed, with
  a test that walks the real menu bar and asserts every declared name is an
  item the app has.
- `FIXTURE.dialog_buttons` naming `Save As` looked like a phantom: a
  `gui.element(role="push button", name="Save As")` lookup opened no window
  in 9s. **That was the wrong button.** The toolbar publishes its `Save As…`
  action as a push button named `Save As` — Qt strips the ellipsis — and
  that one is wired to `getSaveFileName`, while the Image Search page also
  carries a handler-less `_save_like` look-alike under the identical name.
  Two published buttons, one inventory entry, and enumeration order decides
  which a driver resolves; the lookup had returned the inert one. Undeclaring
  it on that basis made a torture run leave a `Save File` dialog standing,
  which surfaced as keyboard focus sitting on it while an unrelated control
  was driven. Restored, and the ambiguity documented at the contract — which
  also explains why that control's failures were always intermittent.

**Ubuntu 26.10 (uinput): a key-up that fails mid-`type_text`.** The verdict
is read from the kernel's own key state for the device pyguitest created —
`EVIOCGKEY` through evdev's `active_keys()` — rather than from anything
pyguitest reports about itself. A *transient* fault is the one that matters:
a device that refuses a release forever cannot be unwound by anyone, and an
earlier version of this probe failed every `KEY_B` key-up including the
handler's own retry, which made the fix look broken. With one injected
key-up failure the kernel was left holding nothing, after two key-up
attempts; with the releases sharing a single `suppress` block again, the
same probe left the kernel holding code 48 (`KEY_B`) after one attempt — a
character key stuck down for every client on the seat. The key-*down*
failure case is in the same run and passes both ways: nothing was pressed,
so no key-up may be invented.

**Ubuntu 26.10 (private headless sway): a command sway refused.** Every
sway command carries its own `success` flag, and the socket transport handed
the reply back for callers to discard. A window killed out from under its
handle — the real race, a window going between a `windows()` call and the
command built from it — now raises `WindowNotFound` ("no window with id 5 to
kill"), and so does `activate_window` through the same path, which shows the
check is not special-cased to close. With the reply discarded again, both
calls returned **silently**: a close that never happened, reported as one.
A live window still closes in both versions.

**Fedora 44 KDE (Wayland): a KWin script that fails halfway.**
`_load_and_run_script` loads the window-events script, then builds a proxy
for it and calls `run`; only the closer returned at the end unloads it, and
that closer is never created when something in between raises. Judged
against KWin's own `isScriptLoaded`, not a mock — and the oracle was
verified first: false before, true after a successful load, false after the
closer runs. With the script proxy made to refuse (a failure *after*
`loadScript`, the only kind that can leak), the call raised
`BackendUnavailable` and `isScriptLoaded` answered false: unloaded on the
way out. With the `if loaded:` block stripped from the deployed copy, the
same probe left `isScriptLoaded` true — the script resident in the
compositor for the life of the session with nothing holding a handle to it.
Restored afterwards and confirmed by checksum, with no script left loaded.

## GNOME/Mutter: what an accessible action opens arrives without an input serial (2026-11-18)

Two behaviours of the same shape, both found by driving the Qt torture
fixture on Debian 13 (GNOME Shell, Mutter 48, Qt 6.12) and both confirmed on
Ubuntu 26.10. Neither is a pyguitest defect and nothing in the library
changed for them; they are recorded because an automation that opens menus
and dialogs through `Element.click()` on a GNOME desktop will meet them, and
each looks like a flaky driver until it is measured.

The mechanism is one fact about Wayland. A compositor grants a client focus
or a popup grab against the **serial of a recent input event** the client
received. A real click or key press carries one; a `DoAction` over AT-SPI is
a D-Bus call and carries none. So an opening that originates in an
accessible action asks the compositor for something it has no serial to
justify, and Mutter's policy on both counts is to decline.

**A menu opened by `Show Menu` after a chord is dismissed before it shows.**
Qt gives every popup an `xdg_popup` grab against its last input serial.
Mutter honours that grab only if the serial is the pointer's implicit grab,
the last key *release*, or a key press still held down — and a chorded key's
press is evicted when the next key event arrives. So after `Ctrl+Tab` (or a
shifted letter), the next action-opened menu gets `popup_done` and closes
with no item ever `SHOWING`; after a lone `Escape` or `Tab` it stays open.
Predicted from the Mutter and qtbase sources and confirmed live on five
counts; a plain retry can never recover it, and one real key tap before the
action can. KWin, Hyprland and COSMIC never dismissed the grab across the
same fleet sweep. The fixture's walk now taps `Escape` before its first
action-opened menu — a driver's concern, since the library has no business
inventing keystrokes.

**A dialog opened by an action is not given focus; the same dialog opened by
a key is.** Measured with the fixture's own `Color Picker…`, `Font Picker…`,
`Save As…` and `Open…`, each watched through `active_window()` and the
dialog's AT-SPI states for 4–5 s after it appeared:

- opened through the menu item's accessible action, the two pickers sat
  `MODAL SHOWING VISIBLE` with the **main window still `ACTIVE`** for the
  whole watch (one run of three took focus at once); the file dialogs took
  it at once or about 3 s later; a `QMessageBox` took it at once. The same
  leaves failed the same way on an idle box ten minutes later, so this is
  not load;
- opened by `Down`×N and `Return` through the same menu, all four were
  `ACTIVE` in the first poll that listed them, four of four.

Everything pyguitest reports here is what the compositor did: the dialog is
in the tree, reachable, and closes through its own `Cancel` (Escape does not
close the Qt pickers either way — see the PR #77 entry above). What is
missing is keyboard focus, so a `wait_window_focus()` on such a dialog can
legitimately time out, and keystrokes meant for it will land in the main
window. A driver that must type into an action-opened dialog on GNOME should
`focus_window()` it first — and act on the `bool` it answers, since it never
raises on its own: a `False` here is the compositor declining again, and the
keys that follow would land in the main window just the same — or open the
dialog with real input. The torture driver's
strict focus check records each occurrence as a failure by design, and the
two GNOME boxes carry it as a documented condition.

The 0.26.1 asynchronous dispatch is what made this visible at all: before
it, the synchronous call on these leaves raised after libatspi's timeout, the
walk passed over them without a word, and every earlier "clean" Qt run on
Mutter had never reached a modal dialog. A pass that is read as evidence
needs to name what it drove.

## The second PR-review round: a bus-name wait with no way to wake it (2026-11-19)

The review's KWin finding is about a wait, and a wait is a thing a mock
cannot judge: the harness that covered it returned from
`iteration(True)` the moment it ran out of callbacks, which is exactly what
a real main context does not do. Driven against real Gio and GLib on the
development box's own session bus instead — no KWin and no window, since
`connect=False` builds only the bus half of the backend, which is the half
the finding is about.

The mechanism first, on its own: a private `GMainContext` pushed as
thread-default, a `GLib.timeout_source_new(120)` attached to it, and a
`while not fired: ctx.iteration(True)` loop. The blocking iteration woke on
the timeout after 0.122s and `is_destroyed()` answered true after
`destroy()`. `MainContext.get_thread_default()` answers None with nothing
pushed, which is what makes the fallback to the global default context the
ordinary path.

Then `_host_service` itself, three ways:

| case | before | after |
|---|---|---|
| nothing pushed as thread-default | owns the name | owns the name, 0.00s |
| a private context pushed as thread-default | **hung** — killed at 120s | owns the name, 0.00s |
| a second process while the first holds the name | refused | refused, 0.00s, "another instance may already be running" |

A fourth case, the deadline's own, measured the same way with only
`bus_own_name` faked -- it hands back a subscription id and never calls a
single callback, which is a wedged bus daemon as seen from here. The wait
ended at **5.00s and 5.02s** (no context pushed, and with one pushed) on the
development box and at **5.01s and 5.05s** on the KDE box, each with the
`BackendUnavailable` the five-second deadline is for. That refusal now says
which of the two failures it was: a name another session holds is answered in
about 70ms, so a refusal that took the whole deadline is a bus that said
nothing at all, not an instance to go looking for.

The middle row is both halves of the finding in one run. Gio delivers
`bus_acquired`/`name_acquired` on the context that was thread-default when
`bus_own_name` was called, so a wait that iterates the *global default* one
is handed nothing to dispatch — and because `iteration(True)` blocks until
some source is ready, and the only source that could have woken it was on
the other context, the five-second deadline checked between iterations never
got a look in. Not "times out after five seconds": hangs, for as long as the
session bus stays quiet. With the deadline attached to the context the
callbacks arrive on, the same case owns the name immediately, and a bus that
never answers reaches the `BackendUnavailable` the deadline was always meant
to produce.

## The second review round, driven on the fleet (2026-11-19)

Four of that round's fixes change what a *desktop* does rather than what the
code says, so each was driven on a box with its opposite arranged in the same
run, and two of them were measured against the code they replace.

**Two windows one ranking cannot tell apart (KWin and COSMIC).** A fixture of
one process with two toplevels, same title, same size, at different positions
— two documents of one editor. Both compositors list them exactly so: KWin at
(440, 213) and (467, 229), both 400x328; COSMIC at (440, 118) and (488, 166),
both 400x336. The frames themselves report (0, 0, 400, 300) for SCREEN and
WINDOW alike, the Qt-on-Wayland shape, so each is placed by a listing — and
the ranking scores both listings identically for *both* frames, `(0, 28)`
each, a tie between two different rectangles.

| | KWin | COSMIC |
|---|---|---|
| before | both widgets placed at **(451, 252, 378, 247)** | both at **(451, 165, 378, 247)** |
| | — the same rectangle, inside the *first* window, for widgets that are in two different windows | — likewise |
| after | both refused, naming two windows it cannot tell apart | both refused |
| with the sizes made distinct | each widget placed in its own window: (451, 252) and (478, 268) | (451, 165) and (459, 213), differing by exactly the windows' own offset (8, 48) |

The last row is what says the refusal is not placement switched off: a tie the
ranking *can* break still places both frames, each by its own window.

**The join's two sides, on a Mac (Sequoia 15.8.1).** Driven over one TextEdit
run: a lone window took a move and a resize and read them back (120, 120,
420, 320), its AX match resolved unambiguously, no twin was counted on the
window server's side, and its title was its own. A second document was opened
and the two placed apart — each kept its own title — and then moved onto one
rectangle, where both titles went empty, a twin was counted for each handle,
and `close_window` on either was refused naming the shared rectangle. No
*write* can separate them, which is the refusal working, so the pointer and
keyboard did: a click inside the rectangle and Cmd-W closed the front one, and
the survivor's title came back, its twin count went to zero, its AX match
resolved again, a move was accepted again, and `close_window` closed exactly
it. The case the new server-side count exists for — a shared rectangle where
AX reads only one of the two frames — cannot be arranged on a live Mac; what
is live here is that the count itself answers correctly both ways, which is
what decides whether a write is aimed.

**The KWin script sweep (Fedora 44 KDE, Plasma 6).** Three questions, each
measured against KWin rather than reasoned about:

- *Can two copies coexist?* Three `loadScript` calls with the same path
  returned three distinct ids, and `unloadScript` removed one per call:
  `(removed, still loaded)` across four rounds was (True, True), (True,
  True), (True, False), (False, False). So one unload is not a sweep.
- *Does a second copy do harm?* With the service hosted and one extra copy
  planted, a single dialog's open and close arrived as **four** events —
  `new, new, close, close` — against two with one copy. And a copy that
  outlived its session still delivers to the next session that owns the
  name, which is the predecessor case.
- *Does the loop clear what one unload did not?* Two copies planted, the
  backend brought up over them, and `isScriptLoaded` asked after the
  session closed its own: with the loop, nothing left loaded; with the
  single unload this replaces, **a copy survived**. Each window change in
  both runs still arrived once, because a copy planted while no service was
  ever up stays quiet — the duplication needs the predecessor state above,
  which is exactly the one the loop guards.

**Overlapping buttons, captured live (KWin, evdev capture of uinput input).**
R8's premise is that releases arrive out of press order, which only a capture
can say. Left down, right down, right up, left up, injected at the kernel seat
and captured by the recorder's own Wayland backend: `press 1 @2202.018, press
3 @2202.218, release 3 @2202.419, release 1 @2202.720` — and the normalizer
emitted the **right** button's click first, which is the queueing order that
used to hand the first click a bound earlier than its own press.

**No new failure class where placement is used hardest (Debian 13, GNOME).**
The Qt torture fixture, 104 controls declared, driven on the branch: the same
four toolkit-unreachable names, 41 menu leaves, no un-dispatched leaf, no
dialog opened-but-not-reported, and three action-opened dialogs that never
took keyboard focus — the documented Mutter condition, a subset of the four
that round recorded, which is the per-dialog intermittency already written
down. The recorder's full X11 pipeline is green too: on GhostBSD, against its
own private Xvfb, 89 raw events captured, the generated script named its
controls, `validate: clean`, the recording re-rendered identically, and the
replay ran clean against fresh windows.

**The macOS capture check's stop-chord verdict.** The real run reports the
chord and answers OK, with the replay passing — so reading capture's own stop
recognition raises no false alarm. With that one fact removed (capture
recognises no stop press, which is what a Ctrl-C leaves behind) the same run
reports "the run ended without capture seeing it" and fails, where the old
check printed "the recorder stopped on the two Escapes" and could still
answer OK on a recording that validated clean.

## The third review round, driven on the fleet (2026-11-19)

**Window events read from inside a pushed context (Fedora 44 KDE).** The
backend constructed with a private `GMainContext` pushed as thread-default,
and a dialog opened and closed while `window_events` was asked for events:
`new` and `close` both arrive. On the code this replaces the loop ran on the
global default context, where Gio delivers none of this service's calls.

**A copy of the script loaded from another path is invisible to the sweep,
and the measurement that proves it.** KWin keys a loaded script by the
*path* it was loaded from, so the probe deployments of one afternoon --
`/tmp/pgt-r2/src`, `/tmp/pgt-r2/old/src`, `/tmp/pgt-r2/oldatspi/src` -- each
registered their own plugin name, and a sweep of one cannot see the others.
Two of those copies were still resident (their files long deleted; KWin had
already compiled them) and every window event was arriving **twice** for
both the old code and the new. Cleared by unloading each name explicitly,
after which one copy answers once and a second copy doubles it again, as the
earlier measurement had it. Worth knowing twice over: it is the duplication
the sweep exists to prevent, reproduced by accident, and it is a trap for
any deployment that unloads by path.

**The two refusals, measured on a real session bus.** A sweep query that
cannot be answered is not the same as one there is no method for, and this
module cannot read a GLib error *code* -- PyGObject is the dependency it may
be missing -- so it matches the error name in the text. What Gio actually
produces, driven here against the development box's own bus: a method the
service does not have is `g-dbus-error-quark: GDBus.Error:org.freedesktop.
DBus.Error.UnknownMethod: Invalid method call (19)`, and a call that ran out
of its 200ms budget against a deliberately slow service is `g-io-error-quark:
Timeout was reached (24)`. The first classifies as "no such method" and keeps
the single best-effort unload; the second does not, and is retried for the
sweep's budget before refusing. Both strings are pinned in the tests.

**And the name is now a constant, measured before it was trusted.** The gap
above is a property of naming a script by its path, which is what the
one-argument `loadScript(path)` does. KWin's two-argument
`loadScript(path, pluginName)` takes a name instead, and the four things that
decide whether that is safe were asked of Plasma 6 directly:

| question | answer |
|---|---|
| does the two-argument form load? | yes, script id `0` |
| what does `isScriptLoaded` answer about? | the **name** (True); the path answers False |
| a second load under a name already loaded | **`-1`** -- KWin's duplicate check refuses it |
| another path under the same name | `-1` as well |
| one `unloadScript(name)` | clears it |

The third row is the one that changes the story: under a constant name a
second copy cannot be registered at all, so the duplication this sweep was
built to prevent is impossible for a session that got as far as loading --
confirmed end to end, with a service hosted and a second copy attempted
while it ran: refused with `-1`, and one event per window change throughout.
The `-1` is also why the load now checks for it rather than building a proxy
for `/Scripting/Script-1`, a path nothing sits at.

Three end-to-end runs on the live session, each with its own dialog: plain;
with a predecessor's copy planted under the **path** name, which is what a
version of this package that named scripts by their path would have left and
what a sweep of the constant alone cannot see (so both names are swept); and
with a copy planted under the **constant** name, the ordinary
SIGKILLed-session case. One event per change in all three, and nothing left
loaded under either name after each.

The rest of the round's KWin work was re-driven on the same session and
holds: the ownership wait owns the name in 0.00s with and without a pushed
thread-default context, refuses a second instance in 0.00s ("it answered that
org.pyguitest.KWinEvents is taken"), ends at 5.01s on a bus that never
answers ("the session bus did not answer the request within 5.0s"), and
`window_events` dispatches inside a pushed context.

**macOS (Sequoia 15.8.1), the join and the activation.** One TextEdit run,
twenty-three checks, and two of them are the round's own:

- **A minimized sibling on one rectangle is counted as a twin.** The
  visible window's handle, the minimized one's rectangle: the count that
  reads the full server list answers yes where the visible-only count
  answered no, which is what keeps `close_window` off the wrong window.
- **`AXRaise` on a minimized window answers success and leaves it
  minimized.** So an accepted raise is not proof the window came forward --
  `activate_window` returned normally for a window that is not on screen and
  takes no keys, and `focus_window` reported True. Refused now; restoring
  the window and activating it again works in the same run.

The rest of that run is the round-2 story again, unchanged by the full-list
twin scan: a lone window moves, resizes and closes and keeps its own title;
two documents on one rectangle lose their titles and refuse every write; the
pointer and keyboard separate them; and everything lifts for the survivor.
Two traps the run turned up, both the probe's rather than the library's: a
killed TextEdit **restores its documents** on the next launch, stacked on one
rectangle, so a probe that counts windows at startup must close the extras
first (the pointer-and-keyboard way, since no write can aim at them); and the
Cmd-W that does that only lands if the click really made TextEdit frontmost,
which is worth verifying rather than assuming.

## Cross-platform role coverage, driven on the fleet (2026-11-25)

The round that made `role=` mean the same thing on every backend it could,
and say so where it cannot. Each claim below is live-session tested on the
named desktop through the code that shipped it; the full working log is a
dated audit note outside the repo.

**Three at-spi2 versions, one renamed role.** The role vocabulary was
enumerated on at-spi2-core 2.56.2 (Debian 13), 2.60.7 (KaOS) and 2.62.1
(Fedora 45): 132 names each, and on all three exactly one `Role` constant
has no live counterpart — `push button`, the one the alias table carries.
All three already emit the new spelling, so the rename predates 2.56.2 and
the old spelling survives only in recordings and scripts. `popup menu` is a
live role beside `menu` on all three, which is what `Role.POPUP_MENU` and
`MENU_ROLES` exist for.

**macOS, against Finder's real tree (macOS 26, Tahoe).** With a home-folder
window open: `role="tree item"` finds 192 outline rows that previously read
back `table row` (a `table row` search now finds none of them, which is the
other direction of the same rule); `role="table cell"` finds 696 `AXCell`s
that previously fell through to a spelling nothing could search for;
`role="menu bar"` answers through the promoted constant. The camel bridge
was proven on a role this package deliberately does not map: Finder
publishes one `AXRadioGroup`, `Element.role` reads it back as
`radio group`, and a search for exactly those words finds exactly it.

**Windows 10, fixtures in separate processes.** A MessageBox is found by
`role="dialog"` and refused by `role="window"`; an `ES_PASSWORD` edit is
found by `role="password text"` and refused by `role="entry"`, whose
search returns only the plain edit beside it; a WPF toggle button is found
by `role="toggle button"` and refused by both push-button spellings while
the Win32 button beside it stays a push button; and the documented
label-divergence reproduced — a STATIC reads `text`, a `label` search
honestly finds nothing here.

**The managed-dialog read had to come from below UIA.** Measured first: a
WPF `Window.ShowDialog()` and a WinForms `Form.ShowDialog()` both answer
`IsModal` False — through `GetCurrentPropertyValue` and
`WindowPattern.CurrentIsModal` alike, with the pattern present — so UIA
never says a managed dialog is one. The signal matrix over four live
windows (a plain top-level, a MessageBox, both managed modals) showed what
does: the `#32770` class and the `WS_EX_DLGMODALFRAME` style on the native
side, and for the managed side the owner that `ShowDialog` disables. With
`_hwnd_is_dialog` reading those off the element's own HWND, an *owned*
WinForms modal and an *owned* WPF modal both read and search as `dialog`
while their disabled owners stay windows. **Known limitation, measured
rather than guessed:** an *ownerless* managed modal disables nothing — its
owner is 0, it wears no dialog frame, its class is generic — so nothing
observable anywhere calls it a dialog, and this package reports the
`window` every API sees rather than inventing one.

**One X11 recording, every compositor.** A pyguitest-recorder script made
on X11 (one element-named click, one raw screen coordinate, a
`require(...)` naming `WINDOW_LIST` and `POINTER_MOVE` among seven) was
replayed three times per configuration across the live fleet: Debian GNOME
and Ubuntu GNOME (X11 and native Wayland each), COSMIC, KDE Plasma and
Hyprland (Wayland), Mint (X11), and niri (both) — 27 runs, 27 passes. KWin
and Hyprland passed with no XWayland display reachable at all, so their
window lists came from this package's own compositor-native providers, not
from an X fallback. The one shape still unmeasured is a Wayland session
with no XWayland *and* no window-list provider; no box in the fleet is
currently configured that way.

## Three more roles closed, and one keystroke, driven live (2026-11-25)

The follow-on round to the one above, each fix measured before it was
written and proven after.

**`role="switch"` on macOS (macOS 26, System Settings).** The Desktop & Dock
pane was read raw first: eleven `AXCheckBox` elements whose subrole is
`AXSwitch`, and in the same pane a plain `AXCheckBox` with no subrole ("In
Stage Manager") — so the subrole is exactly the line between a switch and a
checkbox. Through the shipped code, an unscoped search of the running
Settings processes found 18 switches, every one reading back `switch`, while
the plain checkboxes still read `check box`. (Noted in passing, not a defect:
System Settings presents several `AXApplication` elements — a content-bearing
one and childless remote-view helpers of the same name — so a search scoped
`within=` an app element found by name can land on a childless twin; an
unscoped search walks them all and is unaffected.)

**`role="check menu item"` on Windows (Windows 10).** Measured over a Win32
menu bar and a WPF menu, reading each item's patterns directly: a WPF
`IsCheckable` MenuItem answers the Toggle pattern whether checked or not —
the stable, capability-shaped signal — while a plain item does not; the
classic Win32 menu proxy answers *neither* Toggle nor SelectionItem even on
a checked or `MFT_RADIOCHECK` item. So a checkable item is a MenuItem that
publishes Toggle, and that is all UIA can tell: classic items stay `menu
item`, and `radio menu item` has no Windows spelling. Through the code: the
two WPF checkable items read `check menu item` and a check-item search found
only them; the three classic items read `menu item` and were refused by it.

**The uinput `\r` keystroke (Debian GNOME, through the real seat).** A
non-vacuous pair: the deployed character table raises on `\r` before the fix
and answers Enter after, so the before/after is load-bearing. Then
`type_text("a\r\nb")` driven through composed uinput into a live entry
produced `ab` with one blank line between — a CRLF arriving as two Returns,
exactly as `type_text`'s contract documents, where before it raised.

**Element-level action on niri, non-vacuously (KaOS, niri).** The one
compositor whose AT-SPI `Element.click()` had never been shown to *do*
anything live. A Qt check box was clicked through the accessible action and
its `checked` state read back: False before, True after one click, False
after a second — flipped both ways, so the action is known to land rather
than merely not raise.

## `label` and `text` told apart on Windows (2026-11-25)

The cross-platform split this release had left documented rather than fixed.
at-spi calls a static caption `label` and a text body `text`; UIA has one
Text control type (50020) for both, and it used to map to `text`, so a
Windows caption read `text` and `role="label"` found nothing — the reverse
of Linux, and the one role a Linux recording's `role=Role.LABEL` could not
replay on Windows.

Measured first, over four caption kinds and two bodies: a Win32 STATIC, a
WPF TextBlock and a WPF Label are all control type 50020 with
`IsTextPatternAvailable` **False**; a read-only WPF TextBox is Edit (50004,
already `entry`) and a read-only RichTextBox is Document (50030, already
`document frame`). So no caption publishes the Text pattern and no body is
control type 50020 — the property is the clean line between the two. The
`GetCurrentPattern(Text)` call was measured to lie here (a non-null wrapper
on a caption that does not support the pattern), which is why the property,
not the pattern fetch, is the read.

Through the shipped code: a Win32 STATIC, a WPF TextBlock and a WinForms
Label all read `label` and a `label` search found all three; the read-only
TextBox stayed `entry` and was refused by the label search; and a `text`
search returned none of the captions. So 50020 is `label` by default and
`text` only when the Text pattern is genuinely available — a behaviour
change for a Windows caller that searched `role="text"` for a caption, which
now answers to `role="label"` as on every other backend.

## The review round that re-measured its own fixes (2026-11-25, evening)

A deep automated review of the whole branch produced seven findings; each
was measured rather than argued with, and three were right.

**The Text pattern is not a caption/body discriminant — UWP says so.** The
label split above originally kept `text` reachable for a Text control that
genuinely publishes the Text pattern. Measured across the Settings app:
twelve of twelve UWP TextBlock *captions* publish it, so the pattern
separates frameworks, not kinds. Control type 50020 is now `label` flatly —
live, a Win32 STATIC and real UWP TextBlocks all read and search as
`label`, and a `text` search answers empty, the same honest no-producer
shape as `switch`. In the same round `UIA_IsDialog` (30174) was measured
and declined: it answers True exactly where the `#32770` class already
does, on every dialog shape tried.

**A refined role has to carry its behaviour with it.** Three places keyed
behaviour on the old spelling: macOS `checkable` listed `check box` but not
`switch`, so every switch silently stopped answering True — fixed and read
back live (a real switch answers `checkable` True, `checked` False); the
press-is-selection set listed `table row` but not `tree item`, so an
outline row's `select()` fell to a typed refusal — the set carries the new
name, pinned by test on the same mechanism a list item has always used
live; and `choose()`/`options()` searched `menu item` alone on every
backend, which walked past a checkable entry — on Windows because it now
reads `check menu item`, and on Linux it always had, a pre-existing gap the
round surfaced. `Role.MENU_ITEM_ROLES` names the trio and all three
backends search it in one walk, with behavioural tests on the UIA and
AT-SPI sides.

## PR #82 review: two more, verified against the code (2026-11-25)

A second automated pass on the opened pull request raised two Minor
findings, both correct.

**An acronym-cased unmapped AX role could not be searched for.** The inverse
bridge rebuilds a `_camel_words` spelling into an AX name by capitalizing
each word, which cannot recover an acronym: `AXHTMLContent` reads back `"html
content"` and the bridge rebuilds `AXHtmlContent`, so a search for `"html
content"` missed the live `AXHTMLContent`. The predicate now also matches an
unmapped spelling against the role each visited element reads back as —
paid only for a search whose spelling no table produces, and only on
elements the raw filter already rejected. The bridge stays for the names
that *do* round-trip, which is what keeps an old recording's pre-mapping
`"cell"` finding what is now `AXCell`. Both halves are pinned by test,
including that an absent unmapped role still returns nothing.

**A stale docstring still promised the Text-pattern split.** One bullet in
`uia.py`'s module docstring described `Role.TEXT` as reachable through
Text-pattern refinement — true of an earlier draft, falsified by the UWP
measurement that flattened the mapping. Corrected to state that UIA Text
maps to `label` flatly and `text` has no Windows spelling, matching
`_UIA_ROLES` and the tests.

## A capability claimed with nothing to carry it out, on six desktops (2026-11-28)

A truthfulness pass over the declarations themselves: for each capability on
each backend, is it *detected at runtime*, or *asserted* because the platform
is assumed to provide it? `scripts/capability-audit.py` reads them statically,
because `win32`, `uia`, `macos` and `macquartz` cannot be constructed off
their own platforms and a live call would only ever report one machine.

Neither answer is wrong by itself. An assertion is correct whenever building
the backend proves the capability — `x11` confirms the XTEST extension before
it exists at all, so its input claims cannot be false, and this run *cleared*
two suspicions on exactly that ground: `macquartz` reads
`post_event_allowed()` live and withdraws every input capability when
PostEvent is not granted, and `x11`'s XTEST check raises
`BackendUnavailable`. An assertion is wrong when the backend can exist while
the capability does not.

**What it found.** X11 declared `WINDOW_PLACEMENT`, `WINDOW_RESIZE`,
`WINDOW_MAXIMIZE` and `WINDOW_CLOSE` unconditionally, and all four are EWMH
client messages a *window manager* performs. `_moveresize`'s own docstring had
recorded the consequence since it was measured on a bare Xvfb: the message
goes nowhere, nothing errors, and the window never moves — while both
capabilities stayed declared. `supports()` answered yes, the call reported
success, and nothing happened, which is the one failure a capability set
exists to prevent, because at the call site it is indistinguishable from
success.

**Measured both ways, which is the part that matters.** A bare `Xvfb` with no
manager withholds all four and keeps the four this backend performs with
direct X requests — activate, lower, minimize and title-set, which need no
manager and whose withholding would be the opposite error. Then the same reads
against a real manager on six sessions:

| session | window manager | detected | the four |
|---|---|---|---|
| Linux Mint 22.3, X11 | cinnamon/muffin | yes | kept |
| GhostBSD 26.1, X11 | xfwm4 | yes | kept |
| Pop!_OS/COSMIC, XWayland | COSMIC's own | yes | kept |
| Debian 13, XWayland | Mutter | yes | kept |
| Windows 10 | — | n/a | n/a |
| macOS 26.7 (Tahoe) | — | n/a | n/a |

Four distinct window managers, none of which lost a capability. The unit-test
fake had been answering as though a manager were always present, which is how
the gap survived; it now has an explicit bare-server case, and the new tests
fail with the fix neutralized.

**And then the probe itself was too credulous.** A review pass pointed out
that reading only the root takes a *stale* property at face value: a manager
that exits without tidying up leaves it behind, and the four would go back to
succeeding while doing nothing. EWMH has a second half for exactly this — the
manager sets the same property on the window it points at, pointing at
itself — so both are now read, and a reference that does not point back, or
names a window that has gone, is no manager. All four sessions above were
re-measured after the change, since a stricter probe that rejected a real
manager would have been a worse bug than the one being fixed; all four still
report a manager and keep all four capabilities.

**The second finding was a question the API could not answer.** `uinput`
declared `TEXT_ENTRY` while being unable to promise the characters asked for.
Two limits, and the first is the one easy to understate: injecting below the
compositor means the session's own layout decides what a scancode produces,
so `type_text("Hello")` arrives as something else on AZERTY or Dvorak with no
error — which `input.md` has documented all along. Non-ASCII is the second,
and raises rather than typing the wrong thing, since no key position produces
an accented letter. The capability is *not* withdrawn, because typing works
on the layout most sessions have and withdrawing it would make those suites
skip work that runs; instead `Session.keymap_safe` answers the narrower
question, read off whichever member actually provides `TEXT_ENTRY`.

Confirmed live per route, and the interesting row is Debian: `uinput` wins
`TEXT_ENTRY` there *even with `x11` composed*, so the honest answer is False
on a session that can still type.

| session | composed | `TEXT_ENTRY` from | `keymap_safe` |
|---|---|---|---|
| Debian 13 | `atspi+uinput+x11` | uinput | **False** |
| Linux Mint 22.3 | `capture:gnome-screenshot+x11` | x11 | True |
| GhostBSD 26.1 | `atspi+input:xdotool+…+x11` | xdotool | True |
| Pop!_OS/COSMIC | `input:xdotool+x11` | xdotool | True |
| Windows 10 | `uia+win32` | win32 | True |
| macOS 26.7 | `macos+macquartz+…` | macquartz | True |

**What this run does not settle.** No session here had *no* window manager
except the synthetic Xvfb, so the withholding path is proven against a real X
server but not against a real desktop someone uses that way. Fedora 44 KDE,
KaOS/niri, Omarchy and Ubuntu were powered off. And the audit's remaining
queue is untouched: the wlroots IPC backends declare window operations
unconditionally across compositor versions whose dispatch syntax has changed
before, the `Tool*` backends treat a tool being present as the tool working —
the COSMIC capture blacklist exists because that is not always true —
`InputCaptureBackend` declares `INPUT_CAPTURE` flatly while its capture half
is unproven, and the RemoteDesktop portal's four input capabilities are
consent-dependent.

**Two of that queue have since moved (2026-12-14).** `AtspiBackend`'s
WINDOW_ACTIVATE is answered above — measured on GNOME and on X11, and now
verified rather than asserted. The `Tool*` entry, the wlroots
version-dependent dispatch, `InputCaptureBackend`'s flat `INPUT_CAPTURE` and
the portal's consent-dependent input all remain untouched.

**A generalised fallback was tried for that queue and withdrawn.** The shape
was `CompositeBackend` failing over to the next provider on a delegated
`CapabilityUnsupported` and caching the refusal, which is the contract
`_grab` applies to capture — so a tool that is present and broken would stop
taking the session's capability down. A review round found three defects in
it and the worst is decisive: the library raises that one exception type for
both "this member cannot do this capability" and "this member cannot do it
*for this argument*", and `NiriBackend.geometry` raises it per *window* (a
window with no `tile_pos_in_workspace_view`). Caching that refusal would
have excluded niri from later geometry calls, routing a different native
niri window to `x11`, **which cannot see native Wayland windows at all** —
strictly worse than the problem it was for. Telling the two apart needs a
distinction at every raise site, which is a design change and not a release
fix; and a version narrow enough to be safe would have had to exclude the
window family, which is where the case that prompted it lives. So the honest
fix is the one below: the *declaration*.

## The window family, asked whose answer to trust (2026-11-29)

Closes the open half of
[COSMIC with an X server present](#cosmic-with-an-x-server-present-the-window-family-picks-the-blind-member-2026-11-07),
which identified a fix and declined to make it: deferring the
placement-preferring override for a member that serves `WINDOW_AT_POINT` or
`WINDOW_EVENTS` "would fix COSMIC and niri without reopening Xfce — **not done
here**, because it changes which member lists windows on every multi-member
desktop and the Xfce box was down on the day. Validate it there before
trusting it." That validation is what this entry is.

**The rule.** `_window_family_provider` prefers a member that can *place*
windows for the four capabilities a lister and a window-control member both
offer, because a `Window` is backend-private and the member that lists has to
be one that can also move. That is right against AT-SPI, which reads frames
out of the accessibility tree. It is wrong against a compositor's own
interface, which can list every window on the session while having no
move/resize request at all — and on a Wayland session with Xwayland the
placer provably cannot see the windows it was handed the listing for.
`_WINDOW_AUTHORITY` is the discriminator: a member answering "which window is
under this point" or publishing a window event stream knows the session's
whole stacking order, which only the compositor's interface carries. AT-SPI
answers neither.

**Why that is narrow by construction, not by hope.** Every shipped member
serving either authority capability also serves `WINDOW_PLACEMENT` — `x11`,
`win32`, `macos`, `gnomeshell`, `sway`, `hyprland`, `kdotool` — so the
override returns before the new clause is ever reached. The exceptions are
`cosmic` and `niri`, the two desktops the bug was measured on, and
`kwinevents`, whose capabilities are `WINDOW_EVENTS` alone so it is never the
provider of a family capability in the first place.

**Measured live on the Xfce-shaped composition, which was the blocker.**
GhostBSD 26.1 on a real `Xorg :0`, session type x11 and `compositor none`,
driven over ssh with `DISPLAY` and the session bus supplied from the
session's own `~/.dbus/session-bus/*-0`. Its window manager today is **marco**
(the box runs MATE; the 2026-11-28 audit above recorded xfwm4 on it, so the
session had been switched between the two runs) — what matters is that it is
the same *composition* xfwm4 produced, with no compositor-specific window
backend anywhere in it:

```
composed: atspi+input:xdotool+capture:import+clipboard:xclip+imagesearch:compare+x11
atspi   -> (neither authority capability)
x11     -> WINDOW_AT_POINT
WINDOW_LIST / WINDOW_STATE / WINDOW_GEOMETRY / WINDOW_ACTIVATE  -> x11
```

So the deferral does not fire, `windows()` is still issued by `x11`, and the
end-to-end round trip the original Xfce entry recorded still holds against a
real `pluma`: found by title, geometry read back, `move_window(50, 60)` plus
`resize_window(700, 500)` settling at `(50, 61, 700, 500)`, activate,
viewable both ways, and `window_at` hitting the same window.

**Non-vacuous, by A/B on the same box in the same session.** Unmodified
`main`, deployed beside it and swapped in for one run, answered
`(50, 61, 700, 500)` and `WINDOW_LIST -> x11` identically. The one-pixel `y`
is therefore marco placing a frame rather than a client area, not this change
and not a regression — xfwm4 settled exactly, and a window manager is entitled
to the difference. On the unit side the ten tests covering the rule fail
without it, the window list coming back `[]` where it should name the window.

**The fix direction, measured on both desktops it serves.** Both boxes came up
later the same day, and the same A/B ran on each: the build under test and
unmodified `main`, same session, same windows, swapped one file between runs.

Pop!_OS 24.04 / cosmic-comp, session environment taken from `cosmic-panel`'s
own `/proc/<pid>/environ` -- including the `DISPLAY=:0` the bug needs -- with
two `zenity` windows open:

| | unmodified `main` | under test |
|---|---|---|
| `WINDOW_LIST`/`STATE`/`GEOMETRY`/`ACTIVATE` | `x11` | **`cosmic`** |
| `composite.windows()` | **0 windows** | **2 windows** |
| `declares WINDOW_PID` | **True** | **False** |
| `active_window()` | **None** | `'SecondProbe'`, and last in the list |

`cosmic.windows()` named both throughout and `x11.windows()` was empty
throughout, which is the premise rather than the finding. Every window on that
desktop was unfindable before and is drivable after.

KaOS / niri 7.1.13, which runs `xwayland-satellite` and exports `DISPLAY=:0`
as well, with three windows open: identical in shape -- `x11` to `niri`, `0`
windows to `3`, `active_window()` from `None` to the activated window, last in
the list. **And `WINDOW_PID` stays True there**, because niri publishes a pid
and fills it (1253, 924, 1360 on that run) where COSMIC publishes none. That
is the withholding rule discriminating rather than firing blindly, which is
the half a unit test cannot show.

**Fedora 44 KDE, as the control.** `kdotool` places windows, so the deferral
must not fire -- and the A/B diff there is **empty**: byte-identical reports
from both builds. The `kwinevents` -> `kdotool` re-homing round trip, the one
existing behaviour the new ambiguity guard could have taken away, still works:
`wait_for_window` returned a window issued by `kwinevents` carrying a KWin
UUID, and `geometry()` answered `(0, 738, 1280, 62)` through `kdotool`. Worth
recording about that session: it composes no `x11` member at all, so the
pre-existing `WINDOW_PID` claim described above is reasoned there rather than
reproduced -- it needs a Plasma session that does compose `x11`, and this one
does not.

**And the typed refusals, against the real library rather than the fake.**
GhostBSD, real python-xlib on a real `Xorg :0`: all six control calls plus
`geometry`, each given a `zcosmic`-shaped integer and a KWin-shaped UUID
string, refused with `WindowNotFound` naming "not an X11 window handle
(int|str)" -- eighteen calls, no untyped exception among them. The control
condition held too: a window genuinely destroyed (started and killed by the
probe) reported `window is gone: BadDrawable`, not the foreign-handle message.
That is the one fix whose unit test leans on a double that had to be corrected
mid-round, so the library's own answer is the evidence that matters.

**And what it leaves open rather than closes.** `move_window` on a window
`cosmic` issued still has nowhere to go: COSMIC's protocols carry no
move/resize request, and `x11` cannot read a `zcosmic_toplevel_handle_v1` id,
so `_route_window` re-homes what it can and raises `WindowNotFound` where the
handle has no counterpart. That was true before this change; what changes is
that it is reachable at all, having been masked by a window list that was
always empty.

**That `WindowNotFound` had to be made true.** A CodeRabbit pass over this
change pointed out that the sentence above described the *read* paths only:
`_unreadable` was wired into `geometry`, `is_window_viewable`,
`is_window_maximized` and capture, and into none of `move_window`,
`resize_window`, `activate_window`, `lower_window`, `set_window_title` or
`minimize_window` — so the same foreign handle raised a typed refusal on a
read and a bare `AttributeError` on a move, which nothing catching
`PyGUITestError` can see coming. All six now share the wrapper
(`X11Backend._controlling`), with a control case pinning that a *destroyed*
window still answers "window is gone" rather than being collapsed into the
foreign-handle message. Thirteen assertions fail without it, every one of
them an `AttributeError`.

**Three more findings, from a CodeRabbit pass over this change (2026-11-29).**
All three say the same thing from different directions: the compositor's
window list carries less than x11's, and some of what is missing was promised
elsewhere. None is visible in a unit test written to the same understanding as
the code, which is why they are recorded here rather than only in the
changelog.

- **`WINDOW_PID` was claimed with nothing to carry it out.** The composite's
  `capabilities` is a union, so `cosmic`+`x11` answered `supports(WINDOW_PID)`
  from x11 while every window came from `cosmic`, which publishes no pid:
  `find_windows(pid=...)` filters on `Window.pid` and silently matched
  nothing. Withheld now unless the member that lists windows serves it
  (`_WINDOW_LISTER_BOUND`), with `providers()` following so the table cannot
  name a member for a capability `supports()` denies. **Pre-existing, and
  wider than COSMIC**: `kdotool` declines `WINDOW_PID` as well, so every X11
  Plasma session has carried the same false claim.

- **The bottom-to-top ordering contract could not be kept.** `windows()`
  promises it and `find_window()` reads only the last entry, so order decides
  which of two same-titled windows a lookup returns. COSMIC lists toplevels
  in announcement order and niri by window id; neither protocol publishes
  stacking at all, so the answer was "whichever opened first". Both do
  publish which window is activated, which is the one position the tie-break
  uses, so that window is moved to the end and the rest keep the compositor's
  order. The residual is documented rather than papered over: with nothing
  activated, two same-titled windows are separated by neither stacking nor
  focus.

- **Placement of an Xwayland window looked like a regression and is not
  one** — it is an operation that never worked on those sessions, now saying
  so. The reasoning was that placement has only `x11` to dispatch to while
  the window comes from the compositor, so every move would go through
  `_rehomed`'s title-and-`app_id` match, and `app_id` can differ across an
  Xwayland boundary. Measured on COSMIC with an `xmessage` window, both
  members reported the same title *and* the same `app_id` (`'Xmessage'`), so
  the match succeeds. What the same run exposed is in the entry below: the
  move returned success and moved nothing, because the session's X window
  manager does not honour the message. The re-homing hazard is real in shape,
  unreached in practice here, and still guarded.

**So what this release actually changes on those desktops:** a window that
could not be found at all can now be driven, and an operation that reported
success while doing nothing now refuses by name. Both directions move toward
the same thing, and neither is silent.

**And two findings the first round's fixes created, from a second pass
(2026-11-29).** Both were introduced by the three above, which is the reason
to re-review a change rather than only its subject.

- **The typed refusal did not cover the EWMH routes.** `ClientMessage`'s
  `window` field is packed as an integer *during construction* in python-xlib
  0.33, so a KWin UUID string raised `struct.error` before the new wrapper
  was entered -- and `_unreadable` would have called it "window is gone"
  rather than a foreign handle. The four routes now read the handle first,
  inside the wrapper. The deeper fix is in the test double: it had accepted
  any `window`, so the suite reported this path covered while real
  python-xlib refused it. It now refuses a non-integer window the way the
  library does, and 13 assertions fail without the ordering change -- the
  "fake written to the same understanding as the code" failure, caught on
  itself.

- **A re-homed window could be the wrong window.** `_rehomed` trusted a
  unique title-and-`app_id` match in the destination member's list, and on a
  COSMIC session a native Wayland window and an Xwayland one can share both:
  `cosmic` lists the pair, `x11` lists only the second, so a move of the
  first silently moved the other and reported success. Worse after the
  ordering fix, not better, since the activated window is the one
  `find_window` hands back. The issuer is now asked how many windows it sees
  with that identity (`_ambiguous_at_source`) and anything but one withdraws
  the substitution. A member that cannot list windows leaves the question
  open rather than closed -- `kwinevents` is the case, and there the handle
  needs no translation anyway, since it and `kdotool` speak the same UUIDs.

**A third pass found one more, and refuted one (2026-11-29).** The fix for the
wrong-window substitution was itself incomplete: counting the issuer's matches
does not notice that **a handle outlives the window it names**. Close the
COSMIC window, leave a same-titled Xwayland one open, and the issuer's single
match is the survivor -- matched uniquely at the destination as well -- so the
stale handle borrowed its identity and the move succeeded on a window nobody
named. The match now has to carry the same backend-private handle it was
asked about.

The refuted one was worth checking rather than dismissing: it asked whether
the activated-window ordering actually reaches the call a script makes, or
only the backend method. Traced end to end -- two same-titled toplevels
announced `[A, B]` with A activated, through a real `CompositeBackend` with
`x11` composed alongside, through `Session.find_window` -- the composite does
not reorder what the lister returned, `windows()` comes back `[B, A]`, and
`find_window` answers A. There is now a test on that whole path rather than on
`CosmicBackend.windows()` alone, which is where the question had a point: the
backend-level tests could all have passed with the composite undoing the work.

## A running window manager that had not agreed to the work (2026-11-29)

Found by measuring a claim this file had made on reasoning. The 0.32.0 entry
above predicted that placing an **Xwayland** window on COSMIC or niri would be
refused, because placement has only `x11` to dispatch to while the window now
comes from the compositor, and the re-homing between them matches on `app_id`,
which can differ across an Xwayland boundary. Both halves of that turned out
to be wrong, and the second one wrong in an interesting way.

**The app_ids agree.** On Pop!_OS/COSMIC with an `xmessage` window -- a pure
X11 client, so Xwayland -- `cosmic` and `x11` reported the same title and the
same `app_id`, `'Xmessage'`, so `_rehomed`'s match succeeds and hands `x11` a
drawable it can read. The hazard is real in shape and was not reached here.

**And then the move did nothing, and said it had worked.**

```
geometry before: (607, 118, 67, 88)
move_window   -> returned without error
geometry after:  (607, 118, 67, 88)
```

Driven against the `x11` member directly, with a window `x11` itself issued,
so neither the composite nor the re-homing is in the picture: `moved: False`.
A raw `configure(x=200, y=210)` was ignored too, so it is not the EWMH
message's shape or its gravity. **This predates the window-family change
entirely** -- what that change did was make it reachable, by listing windows
where the list had been empty.

**Why 0.31.0's handshake could not see it.** That release withheld the four
manager-dependent operations when no manager is running, decided through
`_NET_SUPPORTING_WM_CHECK`. These sessions have a manager by that test:

| session | `_NET_WM_NAME` of the check window | hints | MOVERESIZE | WM_STATE | the two maximized states | CLOSE |
|---|---|---|---|---|---|---|
| Pop!_OS/COSMIC | `Smithay X WM` | 24 | **no** | yes | yes | **no** |
| KaOS/niri | `xwayland-satellite` | 5 | **no** | yes | **no** | **no** |
| Linux Mint 22.3 | `Mutter (Muffin)` | 84 | yes | yes | yes | yes |
| GhostBSD 26.1 | `Metacity (Marco)` | 68 | yes | yes | yes | yes |

"Is there a manager" and "does that manager honour this message" are different
questions, and a Wayland session's Xwayland shim is exactly where they diverge:
it exists to give X clients a root window and selection handling, not to
reposition them -- the Wayland compositor owns that, and not over X.

**The fix is the manager's own answer.** EWMH requires a compliant manager to
list every hint it supports in `_NET_SUPPORTED`, so each of the four now
requires its message to be advertised (`X11Backend._advertises`):
`_NET_MOVERESIZE_WINDOW` for placement and resize, `_NET_CLOSE_WINDOW` for
close, and for maximize all three of `_NET_WM_STATE` plus the two maximized
states -- the mechanism existing is not the same as maximize being one of its
states, which is the distinction niri's five-hint shim lands on.

Measured after the change, on the same four sessions: COSMIC withholds
placement, resize and close and keeps maximize; niri withholds all four; Mint
and GhostBSD keep all four, so a real manager is untouched. And the call a
script makes:

```
move_window -> CapabilityUnsupported: WINDOW_PLACEMENT is unsupported on
               cosmic+input:wtype+uinput+clipboard:wl-copy+x11
```

An absent or unreadable `_NET_SUPPORTED` is read as withholding, the way the
handshake reads a failure, and for the same reason: of the two wrong answers,
claiming an operation that silently does nothing is the one a caller cannot
recover from. A manager that honours a message it does not advertise loses the
operation and refuses by name, which is recoverable.

**What this does not settle.** Xfce, KWin on X11 and i3 were not measured, so
the claim that advertisement tracks reality holds for two real managers rather
than for every one. A manager that honours `_NET_MOVERESIZE_WINDOW` without
listing it would lose placement here; nothing in the fleet behaves that way,
and EWMH says nothing may.

**The other two platforms, since this change is in `composite.py` (2026-11-29).**
The window family and the `WINDOW_PID` withholding live in code every platform
shares, so Windows and macOS are exposed to them even though the desktops the
fix is about are Linux. Both were A/B'd the same way, and both come back
**identical** between the build under test and unmodified `main`:

| | composed | lister | `WINDOW_PID` | `windows()` |
|---|---|---|---|---|
| Windows 10 | `uia+win32` | `win32` | **True**, kept | 0 (ssh is Session 0) |
| macOS 26.7 | `macos+macquartz+capture:screencapture+clipboard:pbcopy` | `macos` | **True**, kept | 3, all three pids filled |

Both are positive controls for the withholding rule rather than tests of it:
each platform's lister fills `Window.pid`, so the capability must survive, and
it does. The macOS run is the non-vacuous one -- three windows listed with
three pids -- where Windows over ssh has no desktop to enumerate and so proves
only that the two builds agree. Neither platform has a member that serves the
authority capabilities while lacking `WINDOW_PLACEMENT`, so the family
deferral cannot fire there either, and the provider table confirms it: every
window-family capability resolves to the one window member.

**What stays unmeasured, and is worth saying plainly.** The advertisement
check above is confirmed against two real window managers, Mutter/Muffin and
Metacity/Marco. Xfce's xfwm4, KWin on X11 and i3 were not measured: of the
boxes up that day, only two had a window manager installed at all and the one
with a second (Mint, which has metacity alongside muffin) has no Xvfb to run
it on, so testing those would have meant installing packages onto a test box
rather than measuring one. A manager that honours `_NET_MOVERESIZE_WINDOW`
without listing it would lose placement here; EWMH says a compliant manager
lists what it supports, and nothing in the fleet behaves otherwise.

**And one hazard that is now unreachable rather than unmeasured.** The
wrong-window substitution `_ambiguous_at_source` guards cannot be staged on
this fleet any more: it needs `_rehomed` to run for a placement call on COSMIC
or niri, and placement is withheld on both of those sessions by the
advertisement check above, so the call refuses before reaching it. The guard
stays because the shape outlives the session that exposed it, and its coverage
is the unit tests plus the KDE round trip that proves the path it deliberately
leaves alone still works.

**And what the check costs, which is the part a correctness fix can quietly
get wrong (2026-11-29).** `capabilities` is read on every dispatched call --
`CompositeBackend._delegate` asks `_window_family_provider`, which reads every
member's set -- so anything this does lands on every click. Timed against a
live X server on Linux Mint, best of 400 per call, with unmodified `main`
bracketed between two runs of the branch:

| | `main` | first implementation | after |
|---|---|---|---|
| `x11.capabilities` | 0.14 ms | 0.89–1.21 ms | **0.05–0.13 ms** |
| `pointer_position()` | 0.41 ms | 0.53 ms | **0.45 ms** |

Broken down: one `get_full_property(_NET_SUPPORTED)` is 0.136 ms and one
`intern_atom` is 0.045 ms -- python-xlib caches neither -- so five names and
three property reads came to 0.79 ms. The atom numbers are interned once for
the connection's life and the property re-read at most once a second, which is
sound because the hints a manager supports cannot change without the manager
being replaced. `_has_window_manager` is deliberately left live: a manager
*starting* against a bare server is the case it exists to notice, and it is
two reads rather than four.

What stays slightly dearer is `gui.supports()` -- the composite's own
`capabilities` now also resolves the window lister, so a member's set is built
more than once per call. That is a cold path `_delegate` does not take, which
is why `pointer_position()` comes back to parity while `supports()` does not,
and it is left rather than contorted.

## What the pull request's own review caught (2026-11-29)

Five findings on PR #86, all on code this round added. Four were real and are
fixed; one was real in substance with a proposed remedy that would have been
worse than the problem.

**The hit-test resolved a tie the opposite way from the list.** The
activated-last ordering went into `windows()`, and `window_at()` takes its
candidates from `_windows_with_geometry()` -- a separate override on both
`cosmic` and `niri`, left unsorted. Since `window_at()` takes the *last*
window covering the point, two overlapping same-titled windows had the list
naming the activated one and the hit-test naming whichever the compositor
announced last. Both backends now take the order from one helper, so the two
cannot drift again, and each has a hit-test case with overlapping rectangles
where the activated window is *not* last in the source order -- which the
single-window hit-tests that were there could never have caught.

**Every control path that sends a no-reply request reported success for a
window that was gone.** `ConfigureWindow`, `ChangeProperty`, `UnmapWindow`
and `SetInputFocus` expect no reply, so python-xlib cannot raise at the call
site; the server's error arrives later and the default handler prints it.
Reproduced on a private Xvfb against a window destroyed a moment earlier:

```
lower_window               -> returned with no error
set_window_title           -> returned with no error
minimize_window            -> returned with no error
activate_window            -> returned with no error
```

-- each with `X protocol error: <class 'Xlib.error.BadWindow'>` on stderr.
With a per-request handler passed and a flush before returning, the same four
on the same Xvfb now answer
`WindowNotFound: window is gone: <class 'Xlib.error.BadWindow'>`. The test
double was the reason this looked covered: it accepted an `onerror` argument
and ignored it, so no error ever arrived. It now delivers one when a test
asks for it, and four assertions fail without the fix.

**And one where the review was right about the hazard and wrong about the
cure.** The suggestion was that where the issuer cannot list windows, a window
should be resolved by its shared KWin UUID and never substituted by title.
That assumes the two members share a handle namespace, which is true on KDE
and false in the case the method exists for: an events-only issuer on COSMIC
hands out `zcosmic` ids that `x11` can never match, and requiring handle
equality there disables the translation entirely -- four existing tests, among
them the live-found geometry case this file records, fail against that rule.
What was adopted instead is the half that is sound everywhere: a candidate
carrying the same handle is now preferred over any name match, so where the
namespaces *are* shared the window is found by identity even against a
same-titled twin. The residual is documented at the call site rather than
closed: where the members share a namespace, a window closing between the
event and the call can still be replaced by the one other window sharing its
title and app_id, and `_ambiguous_at_source` closes that for every issuer that
can answer.

**The fifth was a flake in a test this round wrote**, not in the code: the
cache-reuse test read `capabilities` five times against the real clock, so a
scheduling delay longer than the cache window would have refreshed the
property legitimately and failed the single-read assertion. The clock is
frozen for that test now; the expiry test moves `_advertised_at` back instead
and needs no patch.

## A full cross-platform review, and the class scale 1 had been hiding (2026-12-07)

A review of this package and the recorder, read slice by slice against the
code rather than driven at a desktop, so the ladder above matters more here
than usual. Most of what it found is **unit-tested** and
**non-vacuously proven** against fakes. Several slices went further and are
**live-session tested**: X11 against a real server, two deliberately
rescaled desktops, a pair of window managers of opposite kinds, macOS 26.7,
Windows 10 19045 and niri 26.04. And three fixes are deliberately left at
**not yet verified** — they are named at the end, because a round this size
is exactly where an unverified fix gets quietly read as a tested one.

**X11 was live, and non-vacuously so.** Every one of the nine findings in
`x11.py` was reproduced on a real X server before the fix and re-run after,
with the fault injected or the fix neutralized to prove the pass was
load-bearing: `move_window(w, 0, 0)` on a window advertising
`_GTK_FRAME_EXTENTS (30, 30, 24, 41)` raised "window is gone" for a window
that never went anywhere, and sends cleanly now; `type_text` on a `pl`
layout refused the `ś` the server has a key for, and resolves it to keycode
39 at the third shift level — AltGr, not Shift, which is where that layout
binds it; `ä` on `us(intl),ru` typed `q` from core-map index 4, and
is now either typed correctly or refused by name where the character lives
only in a group that is not active; `window_at(100, 100)` named a minimized
window stacked over the one a click would reach; a layout switched with
`setxkbmap de` mid-session kept typing the old keycodes, `z` arriving as
`y`, where the server itself had already moved the key from 52 to 29; a
destroyed window leaked a raw Xlib error out of the cursor read and printed
a protocol error to stderr that the handler was supposed to have collected;
one application window with a mapped child listed as two windows and the
child won the hit test over its own parent; and a minimize unmapped the
window, which a window manager reads as a withdraw — the real wire message
is `WM_CHANGE_STATE` now, observed, with the window left mapped.

**The class that had never been visible, driven live at last.** Every box
in the fleet runs at scale 1, where a compositor's logical units and its
hardware pixels are the same number. Three paths mixed the two — COSMIC's
region capture, its `screens()`, and the crop the screenshot portal and the
command-line tools go through — so all three looked correct in every live
round recorded in this file before this one. Two boxes were then rescaled
for the first time:

- **Fedora 44 / KWin 6.6.4 at 150%**, against a fixture painting a grid
  whose colors encode their own logical coordinates, so a crop *names* the
  rectangle it came from. Four regions, each compared pixel-for-pixel with
  a hand-computed device rectangle: **no pixel differing**. Neutralized,
  the same four returned content from half the offset at half the size, one
  of them missing the labelled box it was aimed at entirely. A 100x80
  logical region returns 151x121 physical pixels (origin floored, far edge
  ceiled). This is also the path that proved the composite's borrowed
  envelope necessary rather than merely tidy: bare `logical_envelope()`
  answers None on KDE, because that probe is Mutter's, so on KDE the loan
  is the *only* source there is.
- **Pop!_OS / COSMIC at 200%.** A 100x80 logical region returns 200x160
  with **667 of 667 sampled pixels** identical to the full buffer at the
  computed offset; the old math matched **0 of 180** and decoded to a
  rectangle at half the offset and half the size. A region past the logical
  edge is now refused by name where it used to return the middle of the
  screen under a zero exit. `screens()` reports 640x400 at scale 2, and
  right-aligning a window by subtracting from the old answer landed a full
  screen width past the output's real edge.

**What that left, and what closed it.** COSMIC read its scale from
`wl_output.scale`, an integer by protocol, so COSMIC at 200% was measured
correct while COSMIC at a *fractional* scale was described wrongly — and the
fix was always going to be binding a protocol rather than changing the
arithmetic. **Closed 2026-12-08** by binding `zxdg_output_manager_v1`, whose
`logical_size` is exact at any scale; measured at an actual 150% in the third
pass below. Neither Mac bears on it: Tahoe reports `0.75x` but captures 1:1,
so it is not a HiDPI backing store.

**The two fixes that were inert or harmful, which only a second window
manager could tell apart from working.** Both map-state fixes assumed a
manager that iconifies by unmapping. Mutter and Muffin do not — the window
stays `IsViewable`, with only `WM_STATE` and `_NET_WM_STATE_HIDDEN` to say
otherwise. So on GNOME and Cinnamon, the largest X11 desktops, the
`window_at` check never changed its answer (A/B sides byte-identical, the
original bug still live), and iconifying *without* fixing the restore
turned "restorable but unlisted" into "listed but unrestorable" —
`MapWindow` being a protocol no-op on a window the manager never unmapped.
Caught by running the same fixture under Muffin and under a nested
metacity, which does unmap: the metacity column was correct before and
after, which is what made the Muffin column legible as broken. Restore now
sends `_NET_ACTIVE_WINDOW`, gated on the manager advertising it, and both
were re-measured on both managers.

**Four findings this round corrected in itself.** Validating a fix is also
validating the claim that motivated it, and four did not survive:

- **kscreen rotation was not a defect.** The claim was that `size` is the
  unrotated panel mode, so a portrait monitor reported landscape. KScreen
  reports `modes[currentModeId].size` unrotated but the top-level `size`
  **with rotation already applied** — measured, output turned left at 150%:
  `size` 800x1280, mode 1280x800, KWin laying out 533x853. The "fix"
  therefore swapped a second time and reported landscape for a portrait
  display; it is reverted, and the tests that passed it were built by
  flipping one field on a landscape capture, a report KScreen never emits.
  Rounding settled too: KWin rounds in both orientations, and
  `kscreen-doctor -o` is the only thing that ceils.
- **The AT-SPI role drift does not exist at 2.62.2.** The claim was that
  at-spi2 2.61 renamed an editable field's role from `text` to `entry`.
  Measured on at-spi2-core 2.62.2: the raw role is `text` (61) for Qt 6.12,
  GTK 3.24 and GTK 4.24 alike, and nothing on the desktop publishes raw
  `entry`. The `entry` came from *this package's own shim* reading back
  through `Element.role`. The fix stands for a different and better reason —
  `choose` was the one place comparing a raw spelling instead of asking the
  matcher — and on Qt the pre-fix path leaks dogtail's `ActionNotSupported`
  rather than the `ElementNotFound` first claimed.
- **The macOS modifier flags fix nothing observable.** Mouse events really
  were posted without the held flags. But on macOS 26.7 a shift-click
  range-select and a cmd-click multi-select in Finder's list view select
  exactly the same rows with the stamp and without it, read back through
  `AXSelectedRows`; a listening `CGEventTap` sees byte-identical flags
  either way; and stamping the flag with no modifier key posted at all
  range-selects on its own. The window server merges the held state
  regardless. Kept for the module's own per-event invariant, not for a
  defect.
- **The Windows search-scope crash is latent, not observed.** On Windows 10
  19045 a `FindAll` against a dead container answers `S_OK` with an empty
  or NULL array — a Win32 `#32770` dialog, a WPF window and a UWP frame,
  closed gracefully and terminated, five combinations — and the NULL is
  already absorbed further in. The HRESULT the fix classifies is what UIA
  documents; the branch is verified by injecting it, and is specific enough
  that a genuine `E_FAIL` still refuses.

**What the live runs found that the review had not.** Three defects, none
of them regressions from this round: `is_window_viewable` on niri answered
False for the very window `active_window()` named as focused, because a
floating window always carries a tile position while a tiled one never
does, so one floating dialog — the default KaOS login — poisoned every
tiled window on the workspace (fixed, and scored 6 of 10 against a pixel
oracle where the old condition scored 4). On niri 26.04 no tiled window
reports a position in any arrangement, so the branch that would decide
"scrolled out of view" cannot fire there at all, and True therefore means
"not known to be hidden" — now stated as such. And on an X11 session with
no window manager, an application whose window sits at (0, 0) has
open-popup detection silently switched off, because the coordinate-trust
check cannot tell a window genuinely at the origin from a toolkit reporting
window coordinates as screen ones; the overlay query itself was proved
healthy, it is simply never called. That last one is **not yet fixed** — it
predates this round, it plausibly affects a maximized window on a real
desktop too, and the heuristic it lives in was itself validated live in
0.33.0, so it earns its own round rather than a hurried patch.

**The measurement that was owed, taken.** Hyprland's `screens()` divides
the pixel count `hyprctl` reports by the scale and read no `transform`, and
whether that was wrong turned on a question neither API answers for the
other. Omarchy came up, so it was asked: VGA-1 at 1920x1080, scale 1, turned
90 degrees through the only route this Hyprland allows -- `hyprctl keyword`
refuses with "keyword can't work with non-legacy parsers", because Omarchy
configures monitors in Lua, so the turn went in as a `transform = 1` on the
pinned `monitors.lua` rule followed by `hyprctl reload`. The answer is
decisive and is the *opposite* of KScreen's: `hyprctl monitors -j` still
reported `width=1920 height=1080` with `transform=1` beside it -- the
unrotated panel mode -- while a maximized window on that same desktop
measured 1056x1870, a portrait layout. `screens()` therefore reported
landscape for a portrait display.

Fixed by swapping the axes on the odd transforms, and A/B'd on the turned
output: the fix answers `1080x1920`, which agrees with the window; with the
swap removed it answers `1920x1080` again. So both halves of this round's
rotation work now rest on a reading rather than a rule -- KScreen's `size`
arrives pre-rotated and must not be swapped, Hyprland's does not and must
be. The 0.35.0 development build that swapped KScreen's would have been
right here and was wrong there, which is the whole argument for measuring
each API rather than generalizing from one. The config was restored
byte-exact and the output returned to `transform=0`.

**Headless sway 1.12, the one compositor this round reached without a box.**
`scripts/headless-sway-session.sh` gives a private session on the
workstation, so the sway paths were measured rather than reasoned, with
`foot` as the client. What it settled: `swaymsg -t subscribe -m '["window"]'`
printed nothing for a full 1.5s while the same call with `tick` added
answered in 0.9ms, which is what makes the CLI subscription's registration
confirmable at all; `SwayCLI.subscribe()` returned at 1.0ms with the child
registered, and no `swaymsg` child survived `close()`. A window event queued
ahead of a `GET_TREE` on one shared socket was *not* misread — the request
matched the frame type, answered a real tree, held three event frames, and
delivered the first of them to the subscription afterwards, which refutes
the review finding that claimed otherwise and would have had the scan moved
back before the subscribe, reopening the gap this round closed. And the
stale-window wait was reproduced end to end: before the fix
`wait_for_window` answered `Window('ProbeA2')` in 0.1s and `geometry()` on
it raised `WindowNotFound`; after it, `None` for a window that closed and
the real window with valid geometry for one that opened in the same gap and
stayed.

**Open, found while refuting that finding.** The i3 IPC has no unsubscribe,
so on the shared-socket fallback sway keeps sending events to the primary
connection after the consumer is gone, and every later request appends them
to a queue only the event generator drains: measured 4 frames per window
open and close, reaching 12 across three rounds with nothing draining them.
Small dicts, so it grows rather than breaks, but a later subscription on
that connection is handed the stale backlog. The clean fix needs a reliable
teardown point — the subscribe would have to prime its generator the way the
CLI transport primes its parser, because closing a never-started generator
runs no cleanup and an early return from `wait_for_window` is exactly that
case — which is a redesign of the handshake split rather than a patch.

**And two defects in the tests rather than the code.** The macOS suite was
not hermetic: `make` patched `ApplicationServices` and `Quartz` into
`sys.modules` but left `AppKit` alone, so the application-order tests read
the host's real `NSWorkspace` — passing on Linux, where there is no AppKit,
and failing on the one platform they describe. And a Windows debug-output
test asserts against a note whose text depends on which input tools the
host happens to have, so it fails on any machine whose only discovered tool
is keymap-unsafe. Both are fixed at the seam rather than in the individual
tests.

**What the round says about the suite rather than the desktops.** Two
findings were defects in a stated contract that no test compared the code
against — the shape the 2026-11-26 round named and added four conformance
tests for. Two more arrive here: every backend exposing `window_events` is
now asserted to be a lazy generator, after this round's subscribe-before-scan
fixes to five of them left the six that implement it split three subscribing
at call time and three at first read, under one public pass-through
documented without naming a platform; and the recorder's key vocabulary is
now checked name by name against this package's X11, Windows and evdev
resolvers, after a chord over a shifted character was found to generate
`plus` — a name `uinput`, `win32`, `macquartz` and the portal transport all
refuse outright, where `x11` and `eiinput` take it. Both would have caught
their findings with no desktop at all.

**Still not verified, stated plainly.** One fix in this round changed code
that no live session has exercised. It is listed here rather than left to be
inferred from the entries above, because a round with this much live work in
it is exactly where an unverified fix gets quietly read as a tested one:

- **COSMIC at a fractional scale.** Measured now rather than reasoned, and
  the limit is real: with the output at an actual 150%, `wl_output.scale`
  reports **2** — the ceiling, not 1.5 — so `screens()` answers 640x400
  where the compositor's logical space is 853x533, out by the 1.333 ratio
  between the two. The window list says the same thing independently in the
  same breath: a COSMIC Terminal window on that desktop reported a geometry
  852 units wide at x=1, which cannot fit a 640-wide screen, and the
  compositor had moved it to x=1 because the logical width really had
  become 853. Every crop derived from that size is out by the same factor.
  **The fix is still owed**, and it is not arithmetic: `wl_output.scale` is
  an integer by protocol and cannot carry 1.5, so a source that does has to
  be bound. `cosmic-randr` reports "Scale: 150%" correctly on that same
  session, so the compositor publishes it somewhere this client does not
  yet look. 200% remains exact, and is what the capture measurements above
  were taken at.

- **A group switch the backend cannot see, on X11.** **CLOSED 2026-12-08 --
  see the third pass below.** The measurement that defined it stands as
  written and is what the fix was built against. Found by an external
  review of the round rather than by use, and **pre-existing rather than a
  regression**: nothing in `x11.py` or `xkb.py` queries XKB *state*. A
  layout-group switch emits `XkbStateNotify`, not `MappingNotify`, so the
  keymap refresh cannot see it and the flattened map is unchanged — with
  `us(intl),ru` configured and `ru` made active, `type_text("q")` resolves
  keysym 0x71 to keycode 24 at index 0, asks for no modifiers, and the
  application receives **й**. That is a silently wrong character, which is
  the one invariant the typing work claims to hold, and 0.34.0 did the same
  thing. The refusal added this round covers the mirror case — a character
  that lives only in an inactive group — and not this one. Closing it needs
  the active group read from the server and the resolution done against that
  group's levels; python-xlib offers no route, having no XKB extension
  module at all (`Xlib.ext` ships only `ge`), so it means binding
  `libxkbcommon-x11`'s `xkb_x11_state_new_from_device` beside the
  libxkbcommon this package already loads. Too large to bolt onto this
  release, and named here rather than left to be rediscovered.

**Two fixes left this list by measurement during the round**, and what they
measured is worth keeping beside the one that did not. The **macOS
covering-surface hit test** was run over a real open menu on 26.7: Finder's
File menu drawn across *Calendar's* window, where `window_at` answers
Calendar — the wrong application, which was the old code's input — and
`element_at` now answers Finder's `menu item 'New Finder Window'` where the
old body answered Calendar's own covered widgets. The Dock guard was
measured rather than reasoned: its entry is `layer=20` at
`(0, 0, 1920, 1080)`, and disabling that guard alone made `element_at`
answer None for every ordinary window point on the desktop. The
**recorder's Wayland interrupt path** was measured against real evdev
devices on COSMIC: a 400-event backlog with a producer still typing drained
as 402 events in 1.49s with the bound and 5043 events still arriving at a
16s safety cutoff without it. The end-to-end leg — SIGINT, then a burst —
did reproduce the defect once, recording a post-interrupt character into the
saved session, but only once in several attempts: with no backlog the drain
finishes in microseconds and nothing can race it, so the decisive evidence
is the bounded-drain measurement rather than that run.

The macOS modifier-flag stamp was on this list until the Finder measurement
above moved it off: it is now measured, and measured to fix nothing
observable.

### A second pass: the slices this round had left unmeasured (2026-12-07)

The entry above was written knowing which of its fixes rested on fakes, and
a later audit of the diff made the list exact: `portal.py`, `kwinevents.py`,
`gnomeshell.py` and `win32.py` carried substantial code change and no live
measurement at all, the recorder had one live measurement across twelve
changed files, and niri's snapshot change had been reasoned rather than run.
Five boxes were up for a second pass -- Mint 22.3, Fedora 44 KDE, KaOS/niri,
Pop!_OS/COSMIC and Windows 10. GhostBSD, Debian, Ubuntu GNOME, macOS Sequoia
and Windows 11 were powered off, so `gnomeshell.py` and FreeBSD stay
unmeasured and are named again at the end.

**A defect, found with the application as the oracle.** The recorder ignored
Num Lock on X11. The core protocol makes Num Lock a second Shift over the
keypad exactly as CapsLock is one over a cased letter, and
`backends/x11.py`'s `_resolve_keysym` implemented the CapsLock half only --
so with Num Lock on, a keypad 7 was recorded as `KP_Home`. What makes this
worth the oracle is that both answers are plausible from inside the
recorder: `KP_Home` is a name every backend accepts, so nothing raised. The
application settled it -- Num Lock on, a bare keypad 7 injected through
XTEST put **`7`** in a QLineEdit while the recorder recorded `KP_Home`, so a
generated script pressed Home where the recording had typed a digit. Fixed,
and re-measured on the same session: the field still receives `7` and the
recorder now records `KP_7`. **Pre-existing, not a regression** -- the same
function at HEAD had the same gap, and this round only added the base keysym
to its return. Same shape as the X11 active-group bug below: a silently
wrong key, found only by asking something outside the code under test.

**What the first pass had got right, now measured.** The two base-keysym
rewrites this release is named for were driven live on the same box and both
hold: `Ctrl+Shift+equal` generated `^(+({equal}))` and `Ctrl+Shift+Tab`
generated `^(+({Tab}))`, the portable spellings, where the pre-fix path
produced `plus` and `ISO_Left_Tab` -- names `uinput`, `win32`, `macquartz`
and the portal transport all refuse. The keypad's *declining* case needed
the Num Lock fix above before it could be read at all, which is why it was
the one that surfaced a defect.

**`window_events` is now live on every backend that implements it and could
be reached**, which was the round's largest unmeasured surface -- five of
six, sway having been measured headless in the first pass:

- **niri 26.04.** The snapshot change was the named unit-only fix. A
  bounded read with nothing changing yields nothing, a window opened during
  the read yields exactly one `new` and no others, and `wait_for_window`
  still finds an already-open window through the snapshot `_changes` keeps.
  A/B'd by re-emitting the snapshot as `new` the way the pre-fix code did:
  the same quiet read then reports a spurious `new` for an already-open
  window. PySide6 is broken on that box (`libQt6Core` older than pyside6
  6.12 needs), so the probe window is `kwrite`; the first run read as a
  missing event until that was checked, which is the same harness error this
  box produced on its first live session.
- **KDE Plasma 6 / KWin.** A window opened during the read reports `new`
  and its close reports `close`, each reaching a Python-hosted GDBus
  service. This round's change here is that a subscribe *drops the backlog*,
  and that was measured directly: churn a window open and closed **before**
  iterating, and the subscription that follows replays none of it while a
  window opened afterwards still arrives. **One thing the laziness fix does
  not buy on KDE**, found while measuring it: `connect()` itself claims
  `org.pyguitest.KWinEvents` and loads the KWin script, because
  `KWinEventsBackend.__init__` hosts the service by design and the composite
  constructs it. So the generator is lazy and the resource is held anyway
  from the moment a session opens. Pre-existing and documented in the
  constructor, not a regression -- but it means the laziness invariant is
  real on sway, niri, win32 and COSMIC and inert here.
- **Windows 10 19045**, through a Scheduled Task into session 1, which
  `ProcessIdToSessionId` confirmed. Laziness measured where it is cheapest
  to measure: the thread count is unchanged by `window_events()` and rises
  only once the generator is iterated, so the hook really is installed at
  first read. Then `new 'Untitled - Notepad'` for a launched window, plus
  its focus and close, and a clean teardown at exit code 0. Both halves of
  `wait_for_window` separately: an already-open window answered in 0.0s by
  the scan, a window opened 4s into the call answered in 4.0s by the events,
  and an absent one returning None at its 6s deadline rather than hanging.
  Two of four task runs were killed mid-run with their buffered output lost,
  which is the Scheduled-Task flakiness the torture suite documented; the
  runs that completed are the ones above, and per-line `fsync` is what made
  them legible.
- **Pop!_OS / COSMIC.** Quiet read empty, a `new` for a window opened during
  it, and an absent window timing out at its deadline. The `new` arrives
  with an empty title -- the toplevel had not published one yet -- which is
  the protocol's behaviour and not a defect, but it is what a caller
  matching on title in an event stream has to expect here. **And a scare
  worth recording**: `windows()` answered `[]` on that desktop, which is
  what the 0.32.0 round fixed. It is not a regression -- the desktop simply
  had no application windows open, and with one `cosmic-term` running the
  same call lists it by title. A bare COSMIC session publishes no toplevel
  for its own panel or dock. Also measured, and not a defect either: a plain
  `connect()` there composes `atspi+uinput+clipboard` and reports
  `WINDOW_EVENTS` unsupported, because the COSMIC backend is reached under
  the registry name `windows`; there is no `cosmic` backend name and no
  `connect_cosmic()`.
- One caveat on COSMIC's `wait_for_window`: it answered in 0.2s for a window
  the test meant to open three seconds later, so a terminal left from the
  previous step satisfied the *scan* half. That leg is measured on Windows
  and niri and not here.

**Still not verified, and now for a reason the fleet can fix.** The two
items from the first pass stand -- COSMIC at a fractional scale, and the X11
active-group switch -- and two more are named by this pass rather than
discovered by it: **`gnomeshell.py`** (the sixth `window_events` backend,
and the largest single slice with no live measurement) needs a GNOME Shell
session, and **FreeBSD** needs GhostBSD; both boxes were powered off for
this pass, and nothing else in the fleet can stand in for either.
`portal.py` likewise stays unmeasured: its crop path was covered at KDE
150% in the first pass, but the expanded character-keysym table and the
non-blocking fill want a portal session that can answer a consent dialog
unattended, which no box in the fleet currently offers.

### A third pass, on the boxes the second could not reach (2026-12-08)

Debian 13 and GhostBSD came up, which are exactly the two the entry above
names as unreachable, so both of its named gaps are now closed.

**`gnomeshell.py` measured, and it is the cleanest of the six.** GNOME Shell
48.7 on Wayland, extension installed and enabled. Laziness is not inferred
here but counted: `_subscribe_window_events` is wrapped on the class before
any instance exists, and `window_events()` leaves the count at **0** while
the first read takes it to exactly **1** -- so the D-Bus match really is
added at first `next()` and only once. A quiet read with nothing changing
yields nothing; a window opened during the read yields `new` and then
`title` (the `new` carries an empty title, as COSMIC's does, with the real
one arriving on the following event); and the **close carries its title**,
which is the one claim in that docstring no other call could satisfy, since
by then the window is gone from `ListWindows`. Both halves of
`wait_for_window` separated cleanly for the first time anywhere -- 0.0s for
an already-open window through the scan, 4.2s for one opened four seconds
into the call through the events -- and an absent title returned None at its
deadline. **That completes the family: all six backends that implement
`window_events` are now live-measured**, sway headless in the first pass,
niri/KWin/win32/COSMIC in the second, GNOME here.

**x11.py's map-state work, on a third window-manager class.** The first pass
turned on Muffin not unmapping and a nested metacity doing so. GhostBSD runs
**marco**, MATE's metacity fork, on a real session, and it answers the
question directly: `map_state` goes 2 -> 0 across an iconify and
`_NET_WM_STATE_HIDDEN` appears, so marco is the unmapping class, and the
`_hidden` predicate reads it through both signals at once. Minimize then
reports `is_window_viewable` False while `window_at` at the same point falls
through to `Desktop` rather than naming the window a click cannot reach --
which is the defect that predicate exists for -- and the window stays in
`windows()`, because minimized is not gone. Restore brings back both the
viewability and the hit test. `move_window(w, -40, 200)` landed at x=2,
clamped by the manager and raising nothing, which is the signed-coordinate
mask doing its job on a negative value.

**The stuck-key fix, measured at the server rather than inferred.**
`query_keymap` on a second connection: one byte differs while `Shift_L` is
held through `press_key`, and every byte is back to its baseline after
`release_key`. Nothing left down.

**The recorder's end-to-end leg, which no pass had run.** Record and
generate were measured on Mint; replay never was. On GhostBSD the whole loop
ran with the application as oracle at both ends: Num Lock on, a keypad 7
injected through XTEST put `7` in a QLineEdit, the recorder recorded `KP_7`,
the generator wrote `gui.tap_key("KP_7")`, and **replaying that script put
`7` back in the field at exit 0**. Then the A/B that prices the Num Lock
defect, same session replayed twice: the fixed script leaves `field='7'` and
the pre-fix spelling -- `tap_key("KP_Home")`, which is what the recorder
actually produced before the fix -- leaves `field=''`, also at exit 0. A
script that runs cleanly and types nothing. The base-keysym rewrite was
cross-checked on this second, unrelated X server too: the chord generated
`^(+({equal}))`, not `plus`.

**`portal.py`, partially.** Its input transport still cannot be measured
unattended -- `connect(backend=["portal"])` blocks on a RemoteDesktop
consent dialog, and gnome-shell renders that dialog with no AT-SPI button
names, so there is nothing to answer it by except guessing at coordinates on
someone else's desktop. What *was* measured is the plumbing underneath: a
Screenshot portal request completed its round trip and raised
`PyGUITestError: the Screenshot portal failed with code 2` **promptly**,
rather than hanging, which is the behaviour `_fill`'s non-blocking write and
`_quit_in_context` exist to produce. The keysym table those fixes sit beside
remains covered only by the cross-repo parity test.

**COSMIC at a fractional scale: FIXED, and the last item this round owed.**
The gap was measured twice and never closed, because closing it needed a
protocol rather than different arithmetic. `zxdg_output_manager_v1` is that
protocol -- it publishes `logical_size` per output, is exact at any scale,
needs no permission, and cosmic-comp advertises it, which a registry dump
confirmed before any code was written. The backend binds it, prefers
`xdg_output.logical_size` over dividing the mode, and derives `Screen.scale`
from the ratio the two sizes actually stand in. Measured on Pop!_OS 24.04
with `cosmic-randr` putting the output to an actual 150%:

| | logical size | scale |
|---|---|---|
| with the fix | **853x533** | **1.5006** |
| neutralized (the old division) | 640x400 | 2.0 |

`wl_output.scale` still reads **2** throughout, which is the whole point --
the integer field cannot carry 1.5 and the fix stops asking it. The oracle
is the compositor's own window placement rather than the backend agreeing
with itself: a COSMIC Terminal on that desktop reported a geometry whose
right edge is 710 logical units, which sits inside the corrected 853-wide
screen and cannot fit the old 640-wide answer. A compositor without the
manager falls back to the division, exact at an integer scale, which is what
every release before this did. The output was returned to 100% afterwards.

**The X11 active-group bug: FIXED, and it was the most serious thing this
round surfaced without closing.** Measured first, with the application as
the oracle, which is what made it worth doing rather than reasoning about:
on FreeBSD 15.1 / Xorg with `us,ru` configured and `grp:alt_shift_toggle`
engaged, the group read goes 0 to 1 on the toggle and `type_text("q")` put a
Cyrillic **й** in a text field. A silently wrong character, exactly as the
entry above predicted.

The obstacle named there was real but solvable: python-xlib 0.33 ships no
XKB extension module, and `xkb_x11_state_new_from_device` wants an xcb
connection python-xlib cannot provide. Neither is needed -- `XkbGetState`
declared against `Xlib.protocol.rq`, the same machinery the shipped
extensions are written with, reads the group over the existing connection
in two requests (the protocol requires `XkbUseExtension` first). The
measured core flattening then generalizes rather than being re-derived:
group `g` owns indices `2g`, `2g + 1`, `4 + 2g` and `5 + 2g`, which at group
1 is the hard-coded table entry for entry -- so a single-layout desktop,
which is every box in this fleet by default, answers exactly as before.

Both halves measured live after the fix, on the same session:

| with group 2 (ru) active | before | after |
|---|---|---|
| `type_text("q")` -- a group 1 character | typed **й** silently | refused, naming "keyboard group 1 (us)" |
| `type_text("й")` -- the active group's own | refused outright | puts **й** in the field |

Two things found while measuring, neither a defect. The group **reset to 0
when focus moved to a newly opened window** on that desktop, which is why
the first attempt at the positive half read as a failure -- the toggle has
to come after the window is focused, and anything switching layout mid-run
should know it. And indices 6 and up stay deliberately unnamed in the
refusal: the earlier measurement found them to be group 2's AltGr pair on
one map and a third group on another, so naming a group there would be a
guess, and a test caught the version of this change that did.

**Fedora 19 came up too, and it earns its keep as the legacy target.** Xorg
1.14.4 and GNOME 3.8 from 2013, driven by a python-build-standalone 3.12
because the distro's own Python is 3.3. Three things only this box could
say:

- **The `XkbGetState` request added above works against a 2013 X server.**
  That was the compatibility risk in writing a raw request rather than using
  an extension module: `_active_group()` answers 0, the machinery reports
  itself usable, and the read follows a `grp:alt_shift_toggle` from 0 to 1.
  So the fix is not modern-Xorg-only, and the degradation path it carries
  for servers that refuse stays theoretical rather than load-bearing.
- **The group refusal fires here as it does on FreeBSD** -- with ru active,
  `type_text("q")` refuses naming "keyboard group 1 (us)".
- **The positive half cannot be tested here, and not because of the group.**
  `type_text("й")` refuses with "no keycode in the server's current keymap",
  which is a different limit entirely: `keysym_for_codepoint(0x439)` answers
  0, so the codepoint never becomes the legacy Cyrillic keysym and the
  arithmetic fallback asks for `0x1000439`, which no keymap carries.
  Pre-existing, documented as that function's limit when it was added, and
  unrelated to this round's group work. **The reason is the version, not the
  absence** -- libxkbcommon *is* installed here, `0.3.0-1.fc19` at
  `/lib64/libxkbcommon.so.0`, and `nm` confirms it exports
  `xkb_keysym_to_utf32` but **not** `xkb_utf32_to_keysym`, which arrived in
  0.6.0. F19's repositories offer only 0.3.0, so this is not something a
  package install closes. (A first reading of this said the library was
  absent, on the strength of an empty `ldconfig -p`; `ldconfig` is simply
  not on a non-root PATH there, so that grep was measuring nothing.)

**And a fourth window-manager class for the map-state fix, which is the one
that best explains why the predicate reads three signals.** GNOME 3.8's
mutter **keeps an iconified window mapped** -- `map_state` stays 2 -- while
setting `WM_STATE` to 3 (IconicState) and adding `_NET_WM_STATE_HIDDEN`. A
map-state-only check, which is what this backend had, would call that window
visible and hand a click to it. The API answers correctly instead:
`is_window_viewable` False, `window_at` at its centre returning None rather
than naming it, and the window still in `windows()` because minimized is not
gone; restore puts all three back. With Muffin and modern Mutter (mapped),
metacity and marco (unmapped), and now a 2013 Mutter (mapped, Iconic), the
fix is measured across both behaviours on four managers. This run also
corrects a reading from the pass above: marco's `WM_STATE` was reported there
as None, which was the query using the wrong property type -- asked properly
here, `WM_STATE` is populated.

**The group read's cost, measured because the first version of it asserted
instead.** That change read the active group on every character resolution,
and its own docstring claimed the round trip was "far below" the cost of the
XTEST events around it. It is not: on FreeBSD 15.1, 220 characters took
**50.6 ms** with the read stubbed out and **100.3 ms** with one per
character -- typing **doubled** -- because a single `XkbGetState` round trip
is 186 us against the ~230 us a whole character otherwise costs. Pinned to
one reading per public call the same string costs **56.9 ms**, 4.9 ms over
the baseline, which is inside the noise of one round trip. Once per call is
also the correct unit rather than a compromise: the group that matters is
the one in force when the caller asked, and nothing resolved a layout switch
mid-string before this existed either. Three tests hold the line -- one read
per call, a nested pin keeping the outer reading, and the pin released even
when typing raises, since a stuck pin would freeze the group for the session
the way a stuck modifier freezes a chord.

**A ten-box torture sweep against the working tree, as the regression check
for both of this round's new fixes** (they touch `cosmic.py` and `x11.py`,
which every box exercises). Every platform reproduced its documented
baseline, and **Windows 11 is a new row** -- it had never been in the matrix:

| Box | Result |
|---|---|
| KaOS / niri | `all controls verified -- 102 driven of 104`, exit 0 |
| Omarchy / Hyprland | 92 driven, 10 clipped, exit 0 |
| macOS Tahoe 26.7 | 89 driven, 10 clipped, exit 0 |
| Linux Mint (Cinnamon/X11) | 80 driven, 25 clipped, exit 0 |
| Windows 10 19045 | 77 driven, 29 clipped, exit 0 |
| **Windows 11 26200** | **74 driven, 29 clipped, exit 0 — first run on this box** |
| Fedora 44 KDE | 70 driven, 33 clipped, exit 0 |
| Pop!_OS / COSMIC | 11 driven, 91 clipped, exit 0 |
| GhostBSD / MATE | exit 2 from the documented incomplete walk only |
| Debian 13 / GNOME | exit 2, two status checks — the dead-uinput caveat below |

Nothing in any log but the expected `KeymapWarning` on the uinput boxes, and
each box's doctor line shows it composed the backends it should. Fedora 19
cannot run the suite at all: no PySide6 wheel exists for glibc 2.17.

**A CodeRabbit round over both repos, and it caught a half-done fix.** Of
fifteen findings on this package and five on the recorder, four were acted
on and the rest were answered with evidence rather than changes:

- **The region crop still used the integer scale** -- the most useful
  finding of the round, because it is the half of the fractional-scale fix
  that was missed. `logical_width` moved to `xdg_output`, so the
  containment check ran in true logical units, while the crop still
  multiplied by `wl_output.scale`: a 100x80 region at 150% was cut as
  200x160 where the rectangle it names is 151x121, and a region at the
  logical right edge scaled past the 1280-wide buffer and raised. Fixed to
  use `effective_scale`, covered outward and clamped, matching
  `capture._scale_region`. **Re-measured live at an actual 150%: the PNG is
  151x121 and the edge region returns 151x151 inside the buffer instead of
  raising**, with a full-screen capture still the physical 1280x800 and an
  integer scale cropping exactly as before.
- **The group pin spanned a `delay`** -- a narrower return of the very bug
  the group read was added for, since a paced `type_text` can run for
  seconds and a layout switch can land between characters. The fast path
  pins; a paced run re-reads, where the round trip is free next to the
  sleep.
- **A timed-out sway request's reply could be handed to its retry.** Type
  matching cannot skip a same-type frame, so a `get_tree()` that timed out
  and was retried answered with the window list from before the timeout --
  silently, which is worse than the timeout it followed. Abandoned replies
  are now counted per message type and discarded. The companion case, a
  read that gives up partway through a frame, leaves the byte stream out of
  step in a way counting cannot recover: that connection now refuses by
  name instead of failing later with "bad IPC magic" on an unrelated call.
  **Both halves measured against live headless sway 1.12**, and getting
  there needed a trick worth recording: a local unix socket cannot be
  starved by a deadline, because sway's reply is already in the socket
  buffer by the time `recv` runs -- deadlines down to 1e-7 seconds never
  timed out. So a relay sits between the client and `$SWAYSOCK` and holds
  the compositor's replies back, which makes real sway frames arrive late
  on command. With that: a `get_tree()` abandoned its reply
  (`_abandoned == {4: 1}`), a window was opened to change the tree, and the
  retry returned **the new window list** where the same run with the skip
  removed returned **the old one** -- the bug, live, on both sides of the
  A/B. Cutting a reply ten bytes into its fourteen-byte header then left
  the connection refusing with "no longer synchronised" rather than "bad
  IPC magic".
  **And the live run found a gap in the fix itself**: that header cut did
  *not* trip the first version of the guard, which watched only the body
  read. A loss in a header desynchronises just as completely, so the check
  moved into `_recv_exactly`, the one place both reads go through. A
  body-only guard is exactly the kind of thing a unit test written from the
  same assumption as the code cannot catch.
- **A recorder pump that outlived `stop()`'s bounded join** would drop its
  sentinel into the *next* recording's queue -- ending it the moment that
  thread returned, under a clean exit. `start()` refuses while such a
  thread is alive and forgets it once it is not.

Three findings were **refuted by measurement or by reading**, and one is
worth keeping because the reasoning is not obvious. The claim that fixed
core-map indices misread a key whose groups have different level counts is
*structurally* right and *operationally* wrong: with `us,de` configured,
German's AltGr levels really do land at indices 4 and 5, which this code
calls group 1's AltGr pair -- but `type_text("@")` with us active puts `@`
in the field, because pressing Level3 is exactly what makes the server emit
the keysym at that index whatever group it nominally belongs to. The code
computes modifiers, not semantics. Separately, the recorder's normalizer
does use `base_keysym` (the generated chord is `^(+({equal}))`, measured),
its Wayland caller does unpack all three return values, and PROFILE/FLOOR
and the pyproject floor are all on 0.35.

One was **declined with its evidence**: adding `Return` to the recorder's
`POPUP_DISMISS_KEYS` would break a deliberate, tested design. A recorder
running behind live input consumes keys *after* the toolkit has closed the
popup, so `test_a_key_that_works_a_menu_rather_than_closing_one_dismisses_nothing`
asserts the layout survives `Down/Up/Home/a/Return` even with the popup
already closed -- which is what keeps "File, Down, click New" working. The
residual it names is real and is already documented in that method, in both
directions.

**A second review round, on the PR itself (2026-12-08).** Sixteen findings;
fifteen acted on and one refuted. The three that mattered most were gaps in
*this round's own* new code, which is the pattern worth keeping: when a value
moves to a new source, every consumer of the old one has to move with it.

- **The COSMIC crop and `screens()` were wrong on a turned output.**
  `effective_scale` divided the mode width by the logical width, but
  `wl_output.mode` is hardware orientation and `xdg_output.logical_size` is
  transformed -- on a quarter turn those are different axes, so a 1920x1080
  panel at 100% read as scale 1.78. The transform was not being parsed at
  all; it is now, and `oriented_mode` swaps the axes using the same
  `_quarter_turned` rule Hyprland's `screens()` already used. A *region*
  crop on a turned output is refused by name rather than scaled: a correct
  scale still cannot place a rectangle on a rotated buffer, which needs a
  rotation, and a plausible crop of the wrong area is the failure this path
  was rewritten to stop.
- **Two holes in the abandoned-reply fix.** A body read that consumed
  nothing left the connection unmarked although its header was already
  gone; and `_events` drops non-event frames, so a stale reply swallowed
  there never spent its credit -- which made the *next* request discard its
  own good reply and wait for one that would never come.
- **The envelope scale was derived from one axis and checked against the
  other.** The envelope arrives already rounded, so a 1080x1920 panel at
  150.2% (reported 711x1263) predicted a height two pixels out and was
  refused -- and `fit_to_capture` then refused every region on that desktop.
  A scale consistent with both axes is accepted; a layout no single scale
  explains is still refused.

Four more were real and are fixed: a GNOME `wait_for_window` could return a
dialog that had already closed (sway guarded this and GNOME did not);
`timeout=0` on niri returned None for an already-open window, where
`Session._poll_until` calls its producer before testing the deadline and so
owes one check; niri's event-stream *acknowledgement* ignored the caller's
budget and could block for `DEFAULT_TIMEOUT`; and the KWin backlog sweep's
unconditional `clear()` dropped notifications that arrived during the sweep
-- now bounded by an ordered marker, a `Notify` this backend sends to its own
service, since D-Bus delivers that behind everything already delivered.

Three more in the sway transport: the SUBSCRIBE acknowledgement accepted any
non-event frame, so a late reply to a timed-out request confirmed a handshake
the compositor had not answered; the CLI reader mixed `select()` on the pipe
with `readline()` on the file object's buffer, stranding an event that
arrived with the startup tick; and a shared-socket subscription stayed
subscribed forever, queueing events for a consumer that had gone and handing
the backlog to the next subscription.

Two X11 ones: `minimize_window` chose the bare `UnmapWindow` whenever the
*EWMH* handshake was absent, which an ICCCM-only manager reads as a withdraw
-- the screen's `WM_S<n>` selection owner is consulted now; and the focus
climb returned the decoration frame where `windows()` reports the `WM_STATE`
client inside it, so the two identities could never compare equal on a
display with no `_NET_CLIENT_LIST_STACKING`.

**The group pin is now bounded in time rather than per call.** Pinning for a
whole call left a layout switched mid-string resolving the rest under the old
group; reading per character doubled the cost of typing. A reading is reused
for 50 ms, which covers about two hundred characters at the measured
per-character cost, so the overhead is under one percent and the staleness is
bounded by time instead of by string length. The read and the injection are
two separate requests and cannot be made atomic, so a switch landing between
them is a residual, stated as one.

**And one refuted by measurement**, already recorded above: that fixed
core-map indices misread a key whose groups have different level counts. With
`us,de` configured German's AltGr levels really do land at indices 4 and 5,
which this code calls group 1's AltGr -- and `type_text("@")` with us active
still types `@`, because the code computes which modifiers make the server
emit that keysym rather than which group the index belongs to.

**The PR round's fixes, measured (2026-12-08).** Seven of them were live-run
once the fleet came back, and the first is the one that needed it most.

- **COSMIC's rotation assumption was a guess, and it was right.** The fix
  assumes `wl_output.mode` stays in hardware orientation while
  `xdg_output.logical_size` is transformed -- and this round had already
  caught itself getting rotation backwards twice, Hyprland reporting the
  unrotated panel mode where KScreen reports a pre-rotated size, so the
  assumption had no business being trusted. Measured with `cosmic-randr
  mode Virtual-1 1280 800 --transform rotate90`: the mode stays **1280x800**
  while `logical_size` becomes **(800, 1280)**, so the swap is the right way
  round. A/B on that same turned output: `effective_scale` is **1.0000** with
  the swap and **1.6000** without, which is the `1280 / 800` the crop would
  have multiplied by. `screens()` reports a correct portrait 800x1280, and a
  region crop on the turned output is refused by name. The transform was
  returned to normal.
- **Restoring a minimized window takes focus -- measured, where the
  docstring had said "not measured".** On Mint 22.3 under Muffin and on
  GhostBSD under marco, with focus on window A, restoring minimized window B
  left focus on **B**. And it corrected the fix's own wording: both of those
  managers *advertise* `_NET_ACTIVE_WINDOW`, so neither takes the
  `MapWindow` path the docstring had claimed for metacity-class managers.
  The contract now says plainly that restore takes focus wherever the hint
  is advertised, which is every manager measured.
- **The KWin backlog marker round-trips.** It rests on D-Bus delivering a
  self-call behind what is already delivered, which was plausible and
  unproven. On a real Plasma 6 session `_discard_backlog` returned in
  **19.6 ms** against its 2 s sweep bound -- so the marker came back rather
  than timing out into the old unconditional clear -- and a window opened
  afterwards still arrived as `new`.
- **niri's two fixes.** `wait_for_window(..., timeout=0)` found an
  already-open window in **0 ms** where it used to answer None, and a 0.4 s
  budget returned in **0.49 s** where the unbounded acknowledgement read
  could block for the full ten-second `DEFAULT_TIMEOUT`.
- **The ICCCM question answers on a real server.** `get_selection_owner` on
  `WM_S0` returns a live owner on GhostBSD's marco, so the bare-unmap path
  is now chosen only where nothing owns the screen; minimize left the window
  unviewable and still listed, and restore brought it back.
- **The GNOME live-list guard costs the ordinary wait nothing**: an
  already-open window answered in 0.0 s, one opened four seconds into the
  call in 4.2 s, and an absent one timed out at its 5 s deadline.

What stays unmeasured is the defect *cases* rather than the fixes: a sway
frame lost mid-header, a dialog that closes between a GNOME subscription and
its scan, and a KWin notification landing inside the sweep are all races that
cannot be staged on a live desktop to order. Each is unit-tested with the
measured numbers, and the sway halves were driven through a relay against
live sway earlier in this entry.

**A second CodeRabbit round over the same branch (2026-12-08), and it is the
one that found the most.** Twelve findings, all of them in code written
*that day*, and two of them showed a fix of mine was simply wrong:

- **The capture scale cannot be read off either axis.** The first fix tried
  the width ratio and then the height ratio. Both counterexamples hold: a
  2048x1536 image of a 661x495 envelope has no valid scale on either ratio
  -- 2048/661 predicts a height of 1534, 1536/495 a width of 2051 -- yet
  3.1003 explains both, so a convertible desktop was refused; and for a
  1080x1920 image of a 710x1261 envelope the height ratio passes the slack
  check while the rectangle it produces runs past the image. Solved as an
  interval now: each axis admits a range of scales, the answer is a point in
  the intersection, and the rounding overhang is *clamped* rather than
  refused -- which it had to be, because even the 711x1263 case measured
  earlier in this entry needs a scale whose full-envelope rectangle is one
  pixel wider than the image.
- **Refusing only quarter turns was not enough.** Transforms 2, 4 and 6 --
  the half turn and the flips -- leave the dimensions identical, so
  `_quarter_turned` let them through, and a scale-only crop then returned a
  plausible rectangle from the wrong part of the image. Any non-identity
  transform is refused now.

Five were in the sway transport, all in machinery added hours earlier:
`request()` discarded another request's reply without spending its credit,
so a timed-out SUBSCRIBE acknowledgement consumed by a `get_tree()` left the
next `subscribe()` discarding its own; event frames read *before* a
SUBSCRIBE acknowledgement are the previous subscription's and were being
delivered as the new one's first events; `subscribe()` returned an unstarted
generator whose `finally` never ran when `wait_for_window` closed it unread,
leaving the subscription marked live; `os.read` splits a multi-byte
character wherever the pipe flushes, so the new line buffer needed an
incremental decoder rather than a per-chunk `decode`; and niri's
acknowledgement deadline was applied to each `recv` rather than to the whole
read, so a stream of fragments could keep a handshake alive past the budget.

The rest: a KWin marker delayed past its own sweep could be accepted by the
*next* sweep and slice its queue at a point that predates it (each sweep
carries a token now); GNOME's new live-list check could start a 5-second
`ListWindows` outside the caller's remaining budget; and two wordings of
mine overstated what the code does -- `_NET_ACTIVE_WINDOW` is a *request* a
manager may decline, and the restore branch turns on whether the hint is
advertised rather than on how the manager iconifies.

**And the lesson carried into the recorder**, which is what the round was
worth beyond the fixes: the same two-identities shape appeared there. The
recorder had been taught to *generate* a chord from `base_keysym` and left
*recognising* one by the resolved keysym, so a `--check-key
ctrl+shift+equal` -- named exactly as the generator writes it -- never
fired, while the same press generated `^(+({equal}))`. Fixed in
`chord_matches` and in the stop key, with the Num Lock mask already
re-read on a modifier remap and the recorder's other candidates (a sysfs
`readline`, the bounded evdev drains) checked and cleared.

**And a box fact worth more than a fix.** Debian's uinput delivery is dead,
re-measured here with an oracle rather than taken from the record: a
`type_text` into a focused Qt line edit left the field empty, with only the
usual `KeymapWarning`. It matters beyond that box, because the torture
suite's focus verdicts there are reported as "the dialog never took keyboard
focus, so Escape went elsewhere" -- and with no keyboard delivery at all,
that is indistinguishable from "Escape was never delivered". Those rows are
consistent with the GNOME action-dialog condition rather than evidence for
it.

## A review round whose own subject was the round before it (2026-12-09)

The same pull request, read again after its first round of fixes landed —
so every finding here is in code that was written to close a finding, which
is the state a review is least likely to reach and most likely to find
something in. Each fix carries a control condition — neutralise it, watch
the new test go red — which is the only way to tell a test that pins
behaviour from one that merely runs beside it. Where that control is a unit
one the entry is **unit-tested** and says so: a fake cannot establish for
the platform it stands in for that a pass is load-bearing, which is what
**non-vacuously proven** claims above. Three findings reach that tier, each
driven against the pre-fix build and the fixed build on the same live
session in the same run: the `WM_S<n>` screen fix below, and both of the
third round's, measured on a two-screen X server and on Plasma 6 Wayland.

**The shape that repeated.** Three backends had learned, in the round
before, to recheck a matched window against the live window list before
returning it. Each recheck is a *second* synchronous call, and each went
out carrying its backend's own ceiling rather than what was left of the
caller's timeout: five seconds on GNOME, five on KWin's `kdotool`, ten on
sway's IPC. The first round had guarded this by skipping the recheck once
the budget was *spent* — which is the easy half, and not the half that
bites: with any budget left at all, however little, the full ceiling still
applied. A `wait_for_window(timeout=0.1)` could therefore return after five
seconds, from inside the code added to make it honest. GNOME's call is
capped at the remaining time now; sway's and KWin's take the spent-budget
skip the GNOME one already had, and their docstrings say plainly that the
call itself is *not* capped and why. KWin's also stopped spawning one
`kdotool getwindowname` per open window to answer a question that reads only
handles.

**A deadline on the wrong loop.** niri's event stream recomputed its budget
once per *line*, and one line can cost several `recv()` calls. A peer
sending bytes with no newline among them therefore got a fresh full budget
for every fragment, and the read stayed open indefinitely under a deadline
that had long since passed — the one thing the deadline exists to stop. The
budget belongs to the line reader itself now, applied before every read and
before every line it hands over; the same pre-yield check went onto sway's
`swaymsg` reader, where a backlog taken in one chunk was otherwise delivered
in full regardless of the budget. This is the defect a *test* could not have
caught by inspection: the failure is a hang, not a wrong answer, so the test
written for it reads on a thread and asserts the thread finished.

**Live on a two-screen X server.** `minimize_window` consults the screen's
`WM_S<n>` selection owner to tell an ICCCM-only manager from no manager at
all — and asked about `WM_S0` whichever screen the window was on, while
`windows()` lists across every screen the display has. Driven against a real
`Xvfb :98 -screen 0 1280x1024x24 -screen 1 1024x768x24` with a window on
each screen and the `WM_S1` selection owned: the pre-fix build answers
"unmanaged" for the window on screen 1 — which sends the bare `UnmapWindow`,
a *withdraw*, on a managed window — and the fixed build answers "managed"
for it and "unmanaged" for the one on screen 0, which is the truth in both
cases. Both halves measured, on the same server, in the same run.

**Arithmetic, measured rather than reasoned.** The capture scale is solved
as an interval between two already-rounded sizes, and its midpoint can sit a
shade below the true factor: a 2048x1536 capture of a 546x410 envelope is an
exact 3.75, the midpoint is 3.749084, and the whole-envelope rectangle came
out 2047 wide — one column of the image lost from a region that asked for all
of it, with the clamp behind it able only to trim. A region covering the
envelope on an axis now reaches the image's edge on that axis, which needs no
arithmetic to know. The rule only ever extends, and that half is pinned by a
test of the function itself: `fit_to_capture` clamps straight afterwards, so
through the public path an extension and a plain assignment produce the same
crop and the mutation survives.

**And then a third round, on the second round's own code.** Twice over, a
fix had taught one call site something the gate above it still answered the
old way. Both are **non-vacuously proven**: driven live against the pre-fix
build and the fixed build, on the same session, in the same run.

*KWin read a scan that never ran as "the window is gone".* The recheck was
handed `''` by a `kdotool` that had timed out or failed to spawn — the same
answer a desktop with no windows gives — so the handle list parsed empty,
the matched window was listed nowhere, and the match was discarded: the one
reading the recheck's own docstring rules out, and the opposite of what
GNOME's does with the same failure. Measured on the Fedora 44 KDE box,
Plasma 6 on Wayland, with a `kdotool` on `PATH` that stalls past the
five-second ceiling so the real wrapper takes its real `TimeoutExpired`,
and a KWrite window opened a second into the wait so the match arrives on
the event stream rather than in the opening scan. The pre-fix build waits
out its whole thirty-second budget and answers None; the fixed build
answers the window in 10.0 s — five seconds of stalled scan, five of
stalled recheck — and `_handles()` reports None rather than an empty
desktop. The positive control, the same script with the real `kdotool`,
finds the window in 1.7 s. The `None` is pinned on the subprocess wrapper
itself rather than through an injected runner: every other test in that
file supplies the runner, which is exactly how this could have been fixed
in the recheck and left broken in production.

*X11 had two display-wide answers left to a per-screen question.* Asking
`WM_S<n>` about the window's own screen turned out to be one of three reads
behind a minimize, and the other two still went to the default root.
Measured on `Xvfb :98 -screen 0 1280x1024x24 -screen 1 1024x768x24`, with
the EWMH properties published from a separate real X connection and a
client window on each screen. With a manager on screen 0 and none on screen
1, the pre-fix build answers "managed" for the screen-1 window and leaves
it `IsViewable` after `minimize_window` — the client message went to a root
with nobody listening, and the `UnmapWindow` that would have minimized it
was skipped — where the fixed build answers "unmanaged" and leaves it
`IsUnmapped`. With screen 1's manager advertising `_NET_ACTIVE_WINDOW` and
screen 0's not, restoring the screen-1 window sends no activation at all
pre-fix, because the advertisement was read off screen 0 and the
`MapWindow` fallback does nothing to a window that is still mapped; the
fixed build sends exactly one, naming that window, and the manager
connection watching root 1 receives it. The unit test for the first of
these had masked the branch by patching the display-wide property off, so
the fix came with the reversed arrangement the old test could not see.

**And the finding that was about the suite rather than the code.** Nine test
files had `unittest.main()` sitting in the middle of them, and a tenth had
no such block at all -- so `python3 tests/test_portal_dbusmock.py` printed
not a line and exited 0, which a reader and a shell script both read as a
pass. Python runs a
module top to bottom, so everything defined below it was never collected —
`test_tools.py` ran six of its fifty-five tests and reported OK. `unittest
discover` imports the module instead of executing it and collects every
class, so CI was always complete and the gate was never wrong; the short
count was visible only to someone running the one file they were working on,
which is precisely when a green result is load-bearing. `test_style.py`
pins both rules now, next to the comment conventions. Several tests that
*were* running turned out to pass for reasons unrelated to their subject,
and each now says so in its own docstring: a GNOME wait answering from its
initial scan rather than from the event stream under test — all four of
those passed with event reading removed outright — a buffered-line test
whose writer exited, where EOF is itself readability; a UTF-8 split test
whose two bytes arrived in a single write, which even a per-chunk decoder
handles; a handshake test whose empty stream was also what success looks
like; an assertion raced against a server thread; and a read-count test that
depended on ten characters taking less than the 50 ms group pin, which on a
loaded machine they need not.

## AT-SPI reported a window activation that never happened (2026-12-14)

`AtspiBackend` declared WINDOW_ACTIVATE unconditionally and implemented it
as dogtail's `grabFocus` on the window's own accessible. Measured on two
sessions, with the active window read through a *different* mechanism than
the one under test — the session's own compositor member, never AT-SPI:

| Box | Session | grabFocus raised | Active window moved |
|---|---|---|---|
| Debian 13 | GNOME/Mutter (Wayland) | nothing | **no** |
| GhostBSD 26.2 | MATE/marco (X11) | nothing | **no** |

Two probe windows from one GTK process, the inactive one asked for by
AT-SPI, the verdict read from `gnomeshell` and `x11` respectively.

**The X11 row is the one that decided the fix.** The obvious reading is a
Wayland condition — a client cannot raise itself there, the compositor
decides — and this backend already gates its coordinate claims on exactly
that question. But X11 answers the same way, so the cause is not the session
type: a frame is not a focusable widget, and AT-SPI has no window-manager
authority to raise one with. Gating on `_screen_coords_trustworthy` would
have left the claim standing on every X11 desktop, still doing nothing.

So `activate_window` reads its own result back through `active_window`,
once per session, and the shape of that read-back is where the care is:

- The active window is read **before** the request as well as after. A
  target that is already active cannot evidence anything -- a grabFocus
  that does nothing passes the read-back exactly as a working one would --
  so an already-active target succeeds without marking the mechanism
  verified, and the next request that really does establish a transition is
  still checked.
- The two misses raise **different types, deliberately**. The first raises
  a plain `PyGUITestError`, which `Session.focus_window(attempts=5)` treats
  as this attempt failing and retries -- right for a request a compositor
  may simply have dropped. The second raises `CapabilityUnsupported` and
  withdraws WINDOW_ACTIVATE, which is the type `focus_window` reads as
  "asking is impossible", so it stops retrying there and reports once. A
  caller reading these apart therefore knows exactly when the retries stop:
  at the withdrawal, not before it. A manager that is merely slow, or
  refusing once under focus-stealing prevention, keeps its second chance.
- An **unknown** pre-request state is a third answer, not a pessimistic
  "inactive". A target that *is* already active whose pre-read timed out
  would, read as inactive, look like a transition -- and a recovered
  read-back would then latch the mechanism as verified on a grabFocus that
  changed nothing. Unknown does the request and verifies nothing.
- A `BackendCallTimeout` from the read-back propagates and leaves the
  verification *pending*. A reader that stopped answering is not evidence
  that activation works, and latching it as verified would skip the check
  for the rest of the session even after the reader recovered.
- The comparison is by window **identity**, not by title: two windows can
  share one, and a title match passes for an activation that moved focus to
  the other -- a false pass being worse than a false miss here, since it
  marks the check verified and nothing looks again.

Verified rather than withheld outright: the lever belongs to the toolkit,
and a toolkit and manager this has not met may honour it.

**The changed path itself, run live.** The measurements above are of the
*original* `grabFocus`, and the `Session.activate_window` checks beside them
route through `gnomeshell` and `x11` -- so the retry, the withdrawal and the
verify-once logic needed a run of their own, with `AtspiBackend` built
directly rather than reached through a composite. Two windows from one GTK
process, three steps:

| Step | Debian 13 GNOME | private X server, own a11y bus |
|---|---|---|
| already-active target | not reachable | **returns, `_activation_verified` stays False** |
| first miss | **retryable `PyGUITestError`**, still declared | same |
| second miss | **`CapabilityUnsupported`**, withdrawn | same |

**The already-active step is not reachable on GNOME**, and that is a fact
about the desktop rather than the rig: `active_window()` answered None there
with two probe windows mapped, because the Shell's own toplevel holds focus
session-wide -- the same split `focus_tracking_works` records. On a bare X
server with no shell, applications publish focus properly and AT-SPI named
`Activate Probe One` active, which is what makes the step testable at all.
That server is private (its own display, session bus and at-spi2 registry),
so nothing here touches a real desktop; the registry has to be started by
hand after `at-spi-bus-launcher --launch-immediately`, since systemd
activation is not available on a private session bus and starting only the
registry leaves `org.a11y.Bus` unclaimed -- and it has to be stopped again,
or each run leaves an orphaned `at-spi2-registryd` behind, which the first
attempt at this rig duly did.

**What a caller sees is unchanged, which was checked.** On both boxes
`Session.activate_window` still activates — `gnomeshell` and `x11`
respectively serve the window family, because the composite prefers a member
that can place windows. The refusal only surfaces where `atspi` is the sole
provider, and there it replaces a silent no-op. Unit tests cover the
refusal, the withdrawal and the verify-once cost, and all three fail against
a build with the read-back removed.

## Where a scaled capture starts, asked of four compositors that were said not to know (2026-12-14)

`desktop_region()` is the rectangle `locate_image` maps a match back
through. `kscreen` (KWin), `sway`, `hyprland` and `niri` answered `None` —
"the capture starts at (0, 0) at one logical pixel each" — which on a scaled
Wayland session is false by exactly the scale. This file listed them as owed
on the reasoning that each knew its outputs' sizes but not their positions,
and **that reasoning was wrong**: every one of them publishes an origin in
the same record as the size, and two of them were already being read for it
elsewhere in this package.

**What each compositor actually publishes, and in which units.** The unit
split is the whole of the work; the merge is one shared `layout_region`.

| Backend | Origin | Size | Divided by the scale? |
|---|---|---|---|
| `sway` | `rect.x/y` | `rect.width/height` | No — both halves are logical |
| `niri` | `logical.x/y` | `logical.width/height` | No — the key says logical |
| `hyprland` | `x`/`y`, logical | `width`/`height`, physical mode | The size only, after the quarter-turn swap |
| `kscreen` | `pos`, logical | `size`, physical, already rotated | The size only |

Hyprland and KScreen are the two that answer in two units at once, and a
rectangle built from a logical origin and a physical extent is wrong
*asymmetrically* on a multi-monitor layout: each origin already accounts for
its neighbours' logical widths, so over-scaling the extents stretches the
desktop past them rather than uniformly.

**sway, live, on a two-output headless session.** `WLR_BACKENDS=headless
WLR_HEADLESS_OUTPUTS=2` gives a real compositor with a real output layout
and no hardware — the same device the RandR rig is for `x11.screens()`. Four
configurations, each read back from `SwayBackend.desktop_region()` and
cross-checked against `swaymsg -t get_outputs` in the same run:

| Layout | `desktop_region()` | swaymsg |
|---|---|---|
| 1280x720 @1 at (-1000, -50) + 640x360 @2 at (280, -50) | `(-1000, -50, 1920, 720)` | same |
| the same with the second output disabled | `(-1000, -50, 1280, 720)` | same |
| one output, normalised, scale 1 | `(0, 0, 1280, 720)` | same |
| one output at 200% | `(0, 0, 640, 360)` | same |

Three facts came out of that session rather than from reading:

- **`rect` is logical on both halves.** Scaling one output to 2 took its
  `rect` from 1280x720 to 640x360 and left its *neighbour's* origin at the
  neighbour's own logical width. So nothing is divided on this backend,
  which is the opposite of `hyprland` reading the same kind of record.
- **sway does not normalise its layout to the corner.** `output <name>
  position -1000 -50` reported exactly that, and sway re-packed the other
  output to `(280, -50)` rather than shifting the layout back. An assumed
  (0, 0) corner would have placed every match 1000px to the right.
- **A disabled output reports zeros and a null scale.** `active: false`,
  `rect` all zeros, `scale: null`. `screens()` had been reporting it
  straight through — a zero-sized `Screen` carrying `scale=None`, a value
  every arithmetic caller divides by — and merged into a layout its zero
  rect drags the corner from (-1000, -50) back to (0, 0). `niri` and
  `kscreen` already skipped theirs; sway was the one that did not.

**The non-vacuous control, and the end-to-end consequence.** On the same
live session at 200%, `GUIBackend.desktop_region` — the inherited body these
four used to reach — answered `None` where the backend answered
`(0, 0, 640, 360)`. `grim`'s whole-desktop capture there is **1280x720**
device pixels, so the frame `locate_image` builds carries scale **1.0**
under the old reading and **2.0** under the new one. A match at image pixel
(1000, 500) lands at screen **(1000, 500)** under the old one — off a
640x360 desktop entirely — and at **(500, 250)**, half-sized, under the new.

**KWin, niri and Hyprland, on their own boxes.** Each run read the
compositor's own tool and the backend in the same process, and called the
inherited `GUIBackend.desktop_region` on the same live session as the
control — it answered `None` every time, against a backend answer that
matched the tool every time.

| Box | Session | Scale | `desktop_region()` | Tool says | 0.36.1 |
|---|---|---|---|---|---|
| Fedora 44 | KWin | 1 | `(0, 0, 1280, 800)` | same | `None` |
| Fedora 44 | KWin | **2** | `(0, 0, 640, 400)` | same | `None` |
| KaOS | niri | 1 | `(0, 0, 1280, 800)` | same | `None` |
| KaOS | niri | **2** | `(0, 0, 640, 400)` | same | `None` |
| Omarchy | Hyprland | 1 | `(0, 0, 1920, 1080)` | same | `None` |
| Omarchy | Hyprland | **2** | `(0, 0, 960, 540)` | same | `None` |
| Debian 13 | GNOME/Mutter | 1 | `(0, 0, 1280, 800)` | same | `None` |
| Debian 13 | GNOME/Mutter | **1.25** | `(0, 0, 1024, 640)` | same | `None` |
| Debian 13 | GNOME/Mutter | **1.4953** | `(0, 0, 856, 535)` | same | `None` |
| nested KWin | two outputs, both 1 | 1 | `(0, 0, 1280, 800)` | same | `None` |
| nested KWin | two outputs, **1 and 2** | mixed | `(0, 0, 1280, 800)` | same | `None` |
| nested KWin | the scaled one moved to x=1280 | mixed | `(0, 0, 1920, 800)` | same | `None` |

Every scale was set for the reading and **restored afterwards**
(`kscreen-doctor output.Virtual-1.scale.1`, `niri msg output Virtual-1
scale 1`, and on Omarchy a rewritten copy of `monitors.lua` put back and
reloaded), and each restored reading is in the table as that box's 100% row.
Omarchy's restore is checked rather than assumed: its `monitors.lua` pins
scale 1 on purpose — the file's own comment says the torture-test fixture
needs it, because pyguitest skips its rectangle checks on a scaled screen —
so the probe reads the scale back and removes its backup only once it is 1
again.

The two 200% rows are what make this non-vacuous rather than a tautology at
scale 1, and they land on opposite sides of the unit split: KWin's
`kscreen-doctor` still reported `size` as the **1280x800 mode** with
`scale=2` beside it, so the 640x400 answer is the division happening; niri's
`logical` block itself became **640x400**, so the same answer there is the
division *not* happening. A backend that divided niri's record as well would
have answered 320x200, and one that did not divide KWin's would have
answered 1280x800. Each is wrong in the other's direction, which is why the
two readings had to be taken separately rather than reasoned from one.

**Hyprland's 200% row proves its split, and it took a config edit to get.**
`hyprctl keyword` is refused by that box's Lua config parser ("keyword
can't work with non-legacy parsers. Use eval.") and `hyprctl eval` returns
a bare "ok" without echoing a value, so the scale cannot be set from a
shell at all — it was changed by rewriting a copy of `monitors.lua` and
reloading. What the row then shows is the split itself: `hyprctl monitors`
kept reporting `mode=1920x1080`, the physical mode, unchanged, with
`scale=2` beside it, while the answer halved to 960x540. So the division is
observably happening against this backend's own records, and a reader that
took `width`/`height` for logical units would have answered 1920x1080 for a
desktop half that size. KWin's row shows the same split through a different
API; niri's shows the opposite case, where no division is wanted.

**GNOME's scaled rows close the last one, and they are fractional.** 0.36.1
recorded GNOME as resting on `layout_size`'s arithmetic rather than a scaled
run, "that box has no command-line way to set one" — Mutter's own
`ApplyMonitorsConfig` is one, over the session bus, and its *temporary*
method (1) is a safety net under the restore because Mutter reverts an
unconfirmed temporary config itself. Two things came out of using it that an
integer scale could not have shown:

- **Mutter refuses the scale it advertises, when the advertised value is
  read rounded.** The mode offers `[1.0, 1.25, 1.495327115058899]`, and
  `ApplyMonitorsConfig` answers `Scale 1.495 not valid for resolution
  1280x800` for the three-decimal version. Pass the float it gave and it
  applies. Worth knowing for anything that drives a GNOME scale: the
  advertised list is exact, and printing it is what rounds it.
- **The rounding in `displayconfig.logical_monitors` is load-bearing, which
  is now measured rather than reasoned.** At 1.495327115058899 the divisions
  are **855.9999929845334** and **534.9999956153333**, so `int()` answers
  855x534 and loses a pixel off each edge, where `round()` answers the
  856x535 Mutter actually lays the desktop out as — and `desktop_region()`
  returned exactly that. The same reasoning `kscreen._logical` and
  `windows._logical` carry in prose, with a real compositor behind it.

The scale was returned to 1.0 and the reading repeated, which is the 100% row.

**KWin's `pos` is logical, and KWin says so itself.** The live KDE session
presents a single connector and KWin exposes no virtual-output method on
D-Bus, so a second head cannot be added to it. `kwin_wayland --virtual
--output-count 2` is a real KWin 6.6.4 rendering to a virtual framebuffer
with two outputs -- the KWin analogue of the headless sway rig -- and it runs
under `dbus-run-session` with its own `--socket`, because it wants to own
`org.kde.KWin` and the live session already does. On its own bus it gets the
name and `kscreen-doctor` started there talks to *it*; the live session was
confirmed untouched afterwards.

The discriminating reading is the third row, and it needed a witness that is
not this package's own arithmetic: a probe that derives the logical size as
`size/scale` and takes `pos` as given agrees with the code under test
whatever the truth is. `org.kde.KWin.supportInformation()` is that witness --
it prints each output's own Geometry, in the space KWin lays windows out in.
With the second output scaled to 2 and moved to x=1280, `kscreen-doctor`
reported `pos={'x': 1280} size=1280x800 scale=2`, and **KWin reported
`Geometry: 0,0,1280x800` and `Geometry: 1280,0,640x400`**. So the origin is
in *logical* units -- the second output sits at the first's logical width,
not at anything derived from pixels -- and the logical size really is the
mode over the scale, which is the pair this backend rests on. The source
chain below was the only evidence for the origin until this run; it now
agrees with the compositor.
libkscreen 6.8.4: `ConfigSerializer::serializeOutput` writes `pos` from
`Output::pos()`, which `WaylandOutputDevice` sets from
`kde_output_device_v2`'s `geometry(x, y, ...)` event — the output's position
in the global compositor space, the same quantity `wl_output.geometry`
carries and the same one `cosmic` already rests its origins on. KWin's own
`supportInformation()` prints that space directly: `Geometry: 0,0,640x400`
for the 1280x800 panel at scale 2 quoted in `kscreen.py`'s header. `size` is
separate from `explicitLogicalSize` in the same class, which is why it is
the one that gets divided. The single-output rows exercise the division rather than the origin; the origin's unit rests on
this chain, which the nested-KWin run above now corroborates directly, and
on the merge being shared with `cosmic`, whose origins were measured against
`xdg_output.logical_position` in 0.36.1.

**One application, two app ids, measured a second time — 2026-12-18.**
`_app_id_match` takes several ids because "a window's application id is not
the same string on both protocols … and neither is derivable from the
other", with `org.gnome.TextEditor` against `gnome-text-editor` as the
example. That rested on one reading (GNOME Shell 51.rc, gedit through
XWayland as `Gedit` and natively as `gedit`, recorded in
`generator/python.py`'s own comment). A second, on **Fedora KDE / KWin**,
with the same binary launched twice on one session and only
`QT_QPA_PLATFORM` changed:

| Client protocol | `Window.app_id` |
|---|---|
| native Wayland (`wayland`) | `python3` — the *binary* |
| XWayland (`xcb`) | `TortureTest` — the WM_CLASS |

Same application, same desktop, same window backend (kdotool), and the ids
share nothing. It also shows the two values are not two spellings of one
identity: natively Qt took the executable name, under X11 it took the
application name. So a locator keyed on one cannot be repaired into the
other by any rule, which is exactly why the match accepts a list and the
recorder emits `app_id=(<recorded>, "<the other one>")` rather than
guessing. Worth knowing for the fixture specifically: an interpreted
application's native id is its *interpreter*, so `python3` identifies
nothing on its own.

**Hyprland takes the Lua dialect, measured, 2026-12-17.** `_dispatch`
discovers which syntax a daemon wants from its own answer rather than from a
version check — the legacy `<command> <params>,address:0x…` goes out first,
and a Lua parse complaint in the reply means `hl.dsp.*` expressions instead
— but which branch a current daemon takes had never been recorded. On
Omarchy (**Hyprland 0.56.2**), driving a `foot` window the probe launched
itself:

| Claim | Result |
|---|---|
| dialect | `_lua_dispatch = True` — Lua, so the legacy probe is the one wasted request |
| `move_window(120, 140)` | landed exactly |
| `resize_window(700, 500)` | `(730, 430, 700, 500)` — size changed, and the daemon recentred it |
| `active_window()` | the probe window, by handle |
| `window_at(centre)` | the probe window, by handle |
| `close_window()` | gone from `windows()` — itself a dispatch |

So every operation `_COMMON` declares unconditionally works on this daemon.
The window is keyed by class and pid, not by title: `foot -T` sets only the
*initial* title and the shell's prompt rewrites it over an OSC escape within
milliseconds, which is why a title match found nothing.

What no real daemon reaches is the branch where *both* dialects are refused.
That is now pinned by unit test instead
(`test_a_daemon_refusing_both_dialects_raises_rather_than_passing`), and the
answer it pins is a raise: a silent return is the failure this dispatch path
exists for, a torture run having once lost 27 interactions to
`activate_window` answering with an error string while reporting success.

**The RemoteDesktop portal really does say what it granted, 2026-12-16.**
`portal` asks `SelectDevices` for keyboard *and* pointer together and the
user may approve one, so the backend now declares each half from the device
bitmask `Start` returns rather than from the request. Whether a real portal
returns that field at all was the open question — the spec says it should,
which is not the same as having seen it. Measured on `ubuntu2610`
(Ubuntu 26.10, GNOME, Wayland, xdg-desktop-portal **1.21.1**), with the
consent dialog approved by a person at that screen:

```
CreateSession: code=0 {'session_handle': '…/session/1_100/bda894ea…'}
SelectDevices: code=0 {}
Start:         code=0 {'devices': 3}
```

`3` is keyboard | pointer, so this session was granted both and the
declaration is unchanged by the fix — which is the point of running it: the
new branch is exercised on a current desktop and nothing regressed. The
documented fallback, which keeps the requested set when no `devices` field
comes back, therefore covers implementations older than this one rather than
being the path every GNOME session takes. One session was negotiated and
closed, nothing was injected, and `persist_mode` was NONE, so no permission
was stored. A partial grant (keyboard without pointer, or the reverse) is
the case the unit tests cover: GNOME's dialog grants what was asked as one
decision, so a real split cannot be produced from this side.

**GNOME on two heads at two scales, 2026-12-16 — and the reason this was
called hardware-blocked was wrong.** The record said GNOME's multi-head
scaled case could not be measured because the VM presents one connector and
Mutter has no equivalent virtual-output switch to `kwin_wayland --virtual
--output-count 2`. `mutter --help` describes `--virtual-monitor` as
*additive* ("Add persistent virtual monitor"), and passing it twice was
measured here to produce two logical monitors — connectors `Meta-0` and
`Meta-1`, as `DisplayConfig.GetCurrentState` reports them — so the rig needs
no hardware, exactly as headless sway's did not.
`scripts/headless-session.sh`'s `--size` is now repeatable for this, and
`examples/_gnome_multihead_validate.py` is the run: it applies a side-by-side
configuration through `ApplyMonitorsConfig` with **method 2**, giving each
panel a scale from its *own* advertised list, then checks pyguitest against
Mutter rather than against itself. Which of Mutter's methods carries the
confirm-or-revert timer this run does **not** establish — it applied the
configuration and read the state straight back, twice, so nothing here
waited long enough to find out. The method is recorded because it is what
was used, not because the alternative was tested.

| Output | Mode | Scale | Transform | Logical size | `Screen` reported |
|---|---|---|---|---|---|
| `Meta-0` | 1920x1080 | **2.0** | 0 | 960x540 | 960x540 @ 2.0 |
| `Meta-1` | 1280x1024 | **1.3333333730697632** | 0 | 960x768 | 960x768 @ 1.3333 |
| `Meta-1` | 1280x1024 | 1.3333333730697632 | **1 (90°)** | **768x960** | 768x960 @ 1.3333 |

The rotated row is the second phase of the same run, and it is what turns
`displayconfig._logical_monitors`'s `if transform % 2: width, height =
height, width` from a comment reasoned off the spec's transform numbering
into a measurement. With the second output turned a quarter turn its axes
swap, and `desktop_region()` answers `(0, 0, 1728, 960)` — 960 logical
units of `Meta-0` beside the rotated `Meta-1`'s 768, by the taller one's
960.

The scales are deliberately *different*, which is the whole discrimination:
a backend that read one output's scale and applied it to both, or ignored
scale entirely, passes a uniform pair and fails this one. Each `Screen` is
the mode divided by **that monitor's own** scale, and `desktop_region()`
answered `(0, 0, 1920, 768)` — the logical layout, 960 logical units from
each output side by side, by the taller one's height. That leaves **macOS**
as the only remaining member of this group, and for a reason now measured
rather than assumed: both Macs report a single display at 1920x1080 with
`UI Looks like: 1920 x 1080`, so they offer neither a second head nor a
scaled mode, and both would be host-side VM configuration.

**COSMIC, re-measured because the merge moved under it.** 0.36.1 shipped
`cosmic`'s own copy of this arithmetic and the branch moved it into the
shared `layout_region`, so the backend that was already correct is the one a
refactor could break. On Pop!_OS at 100% it answers `(0, 0, 1280, 800)` and
at **200%** `(0, 0, 640, 400)` — the same pair 0.36.1's own entry records
for that box, scale set with `cosmic-randr mode --scale` and restored.

**And one the recorder's own live check found, on this desktop.** Running
`pyguitest-recorder`'s `scripts/live-capture-check.py` against a private
Xvfb stopped at `gui.geometry()`: `atspi` declares WINDOW_GEOMETRY on
`_screen_coords_trustworthy`, which is the X11-versus-Wayland coordinate
question, while dogtail inside a GNOME session routes `position`/`size`
through gnome-ponytail-daemon -- which that session has no part of. A
composite routes on the declaration, so `atspi` (priority 90) won the
capability from `x11` (40), which could have answered it.

The fix is in the *declaration*, and only there. `atspi` **withdraws**
WINDOW_GEOMETRY once its reader has failed, so `supports()` stops lying
about the session -- it cannot be probed earlier, because dogtail needs a
real accessible and `capabilities` is read at composition, and the latch
asks whether the node is still answering first so that one window closing
mid-read does not withdraw the capability for good. Measured: the audit
script reclassifies it from unconditional to probed, and the withdrawal test
fails against a build where only the flag is reset.

A composite-level **fail-over** was written alongside it and then withdrawn;
`_delegate` does not catch `CapabilityUnsupported`, so a refusal from the
selected provider propagates and no other provider is tried within that
call. Why it was withdrawn is above, under the residual queue: the one
exception type means both "this member cannot do this capability" and
"cannot do it for this argument", and caching the second kind would have
excluded `niri` from later geometry calls. What re-routes a later call is
the withdrawal itself -- the next provider selection simply no longer sees
the capability on that member.

**The uinput envelope fix, proven end to end on a scaled Hyprland.** The
entry below records the defect; this is the A/B, run on one live Omarchy
session with the scale set to 2 and restored afterwards. The witness is
`hyprctl cursorpos` — Hyprland's own answer, not this package's. The
transport is constructed the way `_input_factory` constructs it, since there
is no `uinput` name to pin and `input` prefers a keymap-safe tool there.

| reading | axes declared over | aimed (240, 135) | aimed (480, 270) |
|---|---|---|---|
| this branch | (960, 540) | **(240, 135)** | **(480, 270)** |
| pre-fix | (1920, 1080) | (120, 67) | (240, 135) |

Exactly half in both axes, in both aims — which is the factor the layout was
scaled by, arriving as a pointer that lands short of wherever it was sent. A
click aimed at a control on such a desktop reaches whatever sits at half the
distance, and nothing raises. The pre-fix reading was restored by patching
`_hyprland_output_rects` back to identity, so both rows are the same session,
the same device and the same two aims.

**One more thing the same reading found.** `_wlroots_size()`, which declares
the uinput device's absolute axes before any backend exists, built its
Hyprland envelope from `width`/`height` straight through — the physical
mode — while taking `x`/`y` as logical. On a scaled Hyprland output that
declares the axes over a range `scale` times too large, and every commanded
pointer position then lands short by that factor: the exact failure the niri
leg of that function was added to fix, measured there as a sweep of 121
clicks reaching nothing. Only Hyprland's own box runs at scale 1, which is
why it never showed. It now goes through the same two helpers the backend
does. Unit-tested with a control: against the pre-fix reading the new cases
answer 2560x1440 for a 1280x720 layout and 1920x1080 for a turned 720x1280
one, while the pre-existing scale-1 test passes either way — which is
precisely how the defect survived.

## Input and window state the desktop changes underneath a session (2027-01-01)

Each row was run before and after the change, on the same live session, with
the application's own state as the witness rather than this package's answer.

| Desktop | What was done | Before | After |
|---|---|---|---|
| KWin, `eiinput` | Shift held, then `!`, `a`, `b` | `!ab` | `!AB` |
| KWin, `eiinput` | compositor ends the session, then typing | returns normally, nothing typed | `CapabilityUnsupported` naming the disconnect |
| KWin, `eiinput` | keypad digits, Num Lock off | — | digits typed, Num Lock still off |
| xfwm4, marco, Muffin | Caps Lock on, `type_text("Hello")` | `hELLO` | `Hello`, lock still on |
| xfwm4, marco | `activate_window` on a minimized window | "window is gone" | refused, naming the restore |
| Muffin | the same | returns normally, still minimized | refused, naming the restore |
| xfwm4, compositing off | capture a covered window | black where covered | `CaptureRegionUnsupported` |
| Windows 10 | `minimize_window(w, False)` on a maximized window | no longer maximized | unchanged |
| Windows 10 | `maximize_window(w, False)` on a minimized one | restored, maximized, and raised | stays minimized, restores un-maximized |
| macOS 26.7 | `scroll(dx=3)`, origin at 1000 | 970 | 1030 |
| macOS 26.7 | `choose("Gamma")` on a native pop-up | still "Alpha" | "Gamma" |
| macOS 26.7 | `.visible` in a minimized window | True | False, and True once restored |
| COSMIC | window closed during its capture | bare `OSError` | `WindowNotFound`; the next capture works |
| GNOME, macOS | capture a closed window | generic error | `WindowNotFound` |
| macOS 26.7 | `click()` a button that opens a modal alert | raised after 1.5 s, alert open | returns, alert open |
| macOS 26.7 | the same, application stopped or gone | raised | still raised |
| Windows 10 | `screenshot()` while another desktop is showing, then after | raised, and raised from then on | raised, then works |
| Windows 10, macOS | `expand()` on a push button | `CapabilityUnsupported` | `ElementNotActionable` |
| Muffin, xfwm4, macOS | `focused()`, active application stopped | Muffin, macOS: a widget in another application | `PyGUITestError` |
| Windows 10 | `focused()`, application ended during the read | a text area in another window | `PyGUITestError` |
| KWin, `eiinput` | a letter, then a modifier chord with no pause between | nearly every one wrong | none wrong in 120 |
| Hyprland, `wtype` | Shift alone with a letter, a digit, Tab | unshifted | shifted, as on COSMIC |
| GTK 3, WinForms, WPF, Qt multi-line | `set_text("hello")`, then type `X` | `Xhello` | `helloX`, as Qt single-line and AppKit already gave |
| macOS 26.7 | `role` of a password field, native and Qt | `entry` | `password text` |
| GNOME, no compositor help | `window_at` over a window on another workspace | that window | the one on screen, or None |
| GNOME | `pyguitest doctor` with a dead accessibility bus | nothing missing | names the bus |
| KWin, Muffin; Qt and GTK 3 | `choose()` a name an editable combo box does not have | written in as a new value | `ElementNotFound`, value unchanged |

**A hung application reads as an empty one.** Every backend's tree walk skips
what it cannot read, so a search of a stopped application finds nothing and
says nothing. Muffin's file manager and another macOS application both still
claimed focus, and `focused()` answered with them. Typing a password into such
an application while recording put it in the script; driven again the same way,
it is withheld. The refusal does not reach a desktop that is merely idle:
`focused()` was asked with a window holding nothing but a label active, in Qt
and GTK on KWin, GNOME, Muffin and xfwm4, in Qt on Windows and in AppKit on
macOS, and answered without raising on all of them. One limit was measured on
xfwm4: the accessibility bus drops an application that stays hung, after
something over twenty seconds, and from then on it looks like one that never published
anything.

The Windows screen was made unreadable by switching to a second desktop, which
refuses `BitBlt` as a UAC prompt does, rather than by raising a prompt.

**KWin replaces the absolute pointer when a display wakes.** The event
stream showed the device removed, a new one added, then resumed. A client that
ignores it keeps sending through a device that no longer exists.

**KWin delivers a modifier ahead of the key before it.** With no gap between
them, the modifier overtook the letter almost every time. From 2 ms up it
never did, including straight after a change of focus, and a click after typing
was never early. The wait is 30 ms, and only a modifier that follows an
ordinary key pays it.

**Text typed and then left behind.** `type_text` followed at once by focusing
another field put the last characters in the second field: 30 of 40 tries on
Hyprland, 7 of 40 on KWin and all 40 on GNOME. With `event_delay=0.05` there
were none on any of them. `type_text` did not pay that delay before, whatever
it was set to.

**Three platform answers that do not mean what they say.** On macOS the
`AXScroll...ByPage` actions scroll a page and then return "attribute
unsupported" (-25205). On Windows a maximized window that is then minimized
answers `IsZoomed` False, and only its placement flags remember. And on X11
without a compositing manager a covered window's pixels read back black with
no error.

**Not measured.** COSMIC refuses to switch off its only output, so recovery
from an unplugged screen there rests on unit tests. The keyboard-layout routes were checked against
libxkbcommon's own state machine, over every keysym of each layout in the
test, rather than typed into an application on each. Pause and resume were
driven through fakes, since no compositor here pauses a device on request.
