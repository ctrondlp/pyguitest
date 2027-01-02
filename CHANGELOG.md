# Changelog

All notable changes to pyguitest are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[semantic versioning](https://semver.org/spec/v2.0.0.html) — with the usual
0.x caveat that the API may still change between minor versions.

## [0.41.0] — 2027-01-01

### Added

- **`window_element` takes a `timeout`**, for a window that is still opening
  or about to change its title. It looks once without one, as before.

- **`{PAU}` presses the Pause key in `send_keys`.** `{PAUSE n}` is the
  grammar's wait, so a chord on the Pause key had no spelling at all:
  `^({Pause})` raised `ValueError`, which is how a recorded Ctrl+Pause
  failed on replay.

- **`backend_options` works without naming a backend.** `connect(
  backend_options={"atspi": {"call_timeout": 45}})`, the remedy the
  troubleshooting page gives for a slow application, did nothing: the
  automatic selection forwarded no options and `atspi` accepted none. The
  options are now keyed by backend name and reach the member they name.
  One for a backend this desktop does not use is ignored, so a script can
  carry options for several platforms. A misspelled backend, or an opt-in
  one that only `backend=` can select, raises `ValueError`.

- **`restore_token` on every pyguitest exception.** When the user approved
  the portal's dialog and `connect()` then failed, the new token went with the
  backend that was never returned, so the next run asked again. The exception
  now carries it, or `None`. See
  [input.md](docs/input.md#avoiding-repeat-consent-dialogs).

- **`xkb.Keymap.lock_keys`**, the keys whose press toggles a lock.

- **Media and browser keys, under one name everywhere.** `XF86AudioMute`,
  `XF86Back`, `XF86Search` and ten others work in `press_key`,
  `release_key` and `tap_key` on every backend but `macquartz`, where a Mac
  has no key code for them and says so. Until now each backend took a
  different subset under different names, so a recorded volume key could be
  replayed only on the desktop it was recorded on. The names are listed in
  [input.md](docs/input.md#media-browser-and-input-method-keys).

- **`wait_for_element` and `expect_element` take the filters `element` does**:
  `enabled`, `visible`, `description` and `predicate`. `wait_until_gone`
  takes the same without `visible`. Waiting for a button to become enabled
  needed a hand-written `wait_until`. `expect_window` takes `interval`, as
  `wait_for_window` did.

### Changed

- **Linux: `choose()` raises `ElementNotFound` for an option an editable combo
  box does not have.** It wrote the text into the box's entry, so a misspelled
  option looked chosen, while Windows and macOS raised. To enter a value of
  your own, call `set_text()` on the entry.

- **macOS: `scroll(dx=...)` goes the other way, and now matches every other
  backend.** Positive `dx` is documented as right and scrolled left,
  because the horizontal wheel delta has the opposite sign from the
  vertical one. Measured in a native scroll view: `dx=3` moved the content
  origin from 1000 to 970 and now moves it to 1030. A script that negated
  `dx` to compensate has to stop.

- **X11: `activate_window` on a minimized window is refused by name.** It
  raised "window is gone" on xfwm4 and marco, for a window still listed,
  and on Muffin returned normally having done nothing. It now says to
  restore the window first, as Windows already did.

- **X11: capturing a covered window with no compositing manager is
  refused.** The X server keeps no pixels for a covered area then, so the
  image came back with the covering window's area black and no error. A
  composite moves on to its next capture route. With a compositing
  manager, which is the usual desktop, nothing changes.

- **X11: `is_button_pressed` raises `ValueError` outside buttons 1 to 5.**
  Other numbers read unrelated bits, so button -7 was "pressed" whenever
  Shift was held.

- **An option a backend does not take raises `TypeError` on every
  backend.** `x11`, `win32`, `uia` and `atspi` dropped it, so
  `backend_options={"display": ":99"}` drove the ambient display instead.
  The `x11` option is `display_name`, and it now also works where the
  session itself is not X11, such as a private Xvfb.

- **Breaking: `expect_showing` takes `timeout` and `within` by keyword, and
  `locate` takes `threshold` and `metric` by keyword.** Every other state
  check already did. `expect_showing` had them in the opposite order to
  `expect_element`, and `locate` in the opposite order to `locate_image`, so
  a positional call learned from one meant something else in the other. It
  now raises `TypeError`.

- **`expand()` and `collapse()` raise `ElementNotActionable` on every
  platform for an element with nothing to open.** Windows and macOS raised
  `CapabilityUnsupported`, which says the backend cannot do it at all.

- **`focused()` raises `PyGUITestError` when the active window's application
  does not answer.** A hung application reads as an empty one, so the search
  went on to the rest of the desktop and answered with whatever else still
  claimed focus there. Measured with the active application stopped while its
  password field had focus: a file manager's icon view on Cinnamon and a list
  in another application on macOS. On Windows the read waits for the
  application, and answered the same way once it was ended. `assert_focused` still raises
  `FocusMismatch`, and says the focus could not be read.

- **The GNOME Shell extension is `0.8.0-active-workspace`.** Its window
  ordering changed in 0.40.0 without a new name, so the two builds could not
  be told apart. Install the new copy and log out and back in; an older one
  keeps working.

- **A real key that this desktop lacks raises `CapabilityUnsupported` on
  every backend.** Some raised `ValueError`, which means the name itself is
  wrong. The set now includes the input-method keys, such as `Henkan` and
  `Hangul`.

- **`is_window_viewable` answers False for a window that has closed, on every
  backend.** Windows and macOS did; every Linux and BSD backend raised
  `WindowNotFound`.

- **`wait_for_process` never returns the calling script or what started
  it.** `python test_editor.py` waiting for `editor` matched itself at once.

- **macOS: `doctor` and `debug` no longer call `macquartz` opt-in.** A plain
  `connect()` has used it, given the PostEvent grant, since it stopped being opt-in.

- **`capture_on_failure` ignores a skipped test and Ctrl+C.** Neither is a
  failure.

### Fixed

- **`pyguitest doctor` says when the accessibility bus refuses connections.**
  It listed `at-spi` among the working mechanisms and named nothing missing,
  on a session where `connect()` had dropped the backend and every element
  call raised `CapabilityUnsupported`. Found on a GNOME desktop whose bus
  had lost its socket while the launcher still gave out the address. The
  bare `pyguitest` report and `pyguitest inspect` say so too.

- **`type_text` pays `event_delay`, as every other input call does.** It was
  the one that did not, so a script that set the delay to keep its steps in
  order still ran the next one while the text was on its way. Accessible
  calls do not queue behind keystrokes: `type_text("X")` followed by another
  field's `focus()` put the `X` in the other field, in most attempts on GNOME
  and Hyprland, and in none with a 50 ms delay. Charged once per call, not
  per character.

- **macOS: a password field reads back as `password text`.** It read back as
  `entry`, native fields and Qt ones alike, so a search for `password text`
  found nothing on a Mac, and pyguitest-recorder wrote what was typed into
  one into its script. AppKit says what the field is in its subrole, which
  was not consulted. Qt publishes no subrole there, and is recognized by its
  role description. A search for `entry` no longer returns password fields,
  as on the other platforms.

- **sway, Hyprland and niri with `wtype`: Shift in a chord is no longer
  ignored.** `wtype` uploads a keymap with one symbol on each key, so a key
  pressed with Shift held still typed its plain symbol: `send_keys("+(x)")`
  typed `x`, and `{!}` typed `1`. `type_text` was never affected. Chords with
  Ctrl, Alt or Super in them are sent as before.

- **`set_text` leaves the caret after the text, on every toolkit.** The
  accessible interfaces do not say where it goes, and toolkits disagree:
  measured, GTK 3, WinForms, WPF and Qt's multi-line field left it before the
  first character, and Qt's single-line field and native macOS fields after
  the last. So `set_text("hello")` followed by `type_text("X")` gave `Xhello`
  on one desktop and `helloX` on another. It is now `helloX` on all of them.

- **KDE on Wayland: a chord sent straight after typing no longer swallows the
  text.** With Plasma's on-screen keyboard service running, KWin passes each
  ordinary key through that service and sends modifier changes directly to
  the application, so a modifier sent at once after a key overtook it.
  `type_text("hello")` followed by `send_keys("^(a)")` typed nothing: the
  application read five Ctrl chords. Measured on KWin 6.6.4 in nearly every
  attempt with no gap, and in none from 2 ms up. On that desktop the session
  now lets 30 ms pass between a key and the modifier press or release after
  it, less whatever time has already gone by. Other desktops deliver both in
  order and wait for nothing.

- **`eiinput` no longer types into nothing after the compositor takes a
  device away.** Pause, removal and disconnect events were read and
  dropped, so after the compositor ended the session every call returned
  normally and nothing arrived. Each now raises `CapabilityUnsupported`
  with the reason, and the capabilities are withdrawn. A paused device
  works again once resumed, and one the compositor replaces is taken up:
  KWin removes and re-adds the absolute pointer when a display wakes. A
  disconnect while connecting fails at once instead of waiting out the
  timeout.

- **`eiinput` keeps a modifier you are holding.** Typing a character that
  needs Shift released Shift afterwards even when `press_key` held it, so
  Shift held over `!`, `a`, `b` typed `!ab` instead of `!AB`.

- **Keys on layouts with more than two levels resolve to a route that
  works.** The keysym index kept one route per keysym and read modifiers
  from a table of names. On Canadian multilingual, fifth-level characters
  typed other characters; on the German Neo family, Tab, the arrows, Home,
  Delete, comma and period could not be typed at all. Routes are now
  measured with libxkbcommon itself, and the simplest one is used. A
  character only reachable through a lock key puts the lock back.

- **X11: `type_text` types what was asked with Caps Lock on.** `Hello`
  arrived as `hELLO`. The lock is released for the text and put back.

- **Windows: un-minimizing and un-maximizing no longer undo each other.**
  Both sent the same restore. `minimize_window(w, False)` shrank a
  maximized window that was never minimized, and
  `maximize_window(w, False)` on a minimized one restored it to the
  screen, still maximized, and then raised.

- **`Page_Up`, `Page_Down` and `Sys_Req` are accepted wherever they were
  documented.** Windows refused all three and the portal the first two;
  `ydotool` refused `Pause`. The conformance test now covers the portal
  too.

- **macOS: `choose()` chooses on a native pop-up button.** It only
  highlighted the item and returned. It now presses the item.

- **macOS: a click that opens a modal alert no longer raises.** The press
  cannot be answered until the alert is dismissed, so a click that worked was
  reported as refused after 1.5 seconds. The application is now asked whether
  it still responds: if it does, the click was delivered, and if it does not,
  the error stands. `close_window` does the same.

- **Windows: a screen capture during a UAC prompt no longer disables capture
  for the session.** The prompt makes one capture fail, and that was
  remembered as the mechanism being broken.

- **macOS: every name in `Element.actions` can be passed to
  `do_action`.** The four "scroll by page" actions were published and then
  refused. They also report an error after working, which is no longer
  passed on.

- **macOS: `Element.visible` is False in a minimized window.** It could
  never be False, so a `visible=True` search found controls nobody could
  see.

- **Capturing a window that has closed raises `WindowNotFound` on GNOME,
  macOS and COSMIC.** It was a generic error on the first two, a black
  image if the window closed while the macOS tool ran, and a bare
  `OSError` on COSMIC.

- **One failed capture no longer ends or disables capture.** COSMIC's
  `OSError` and a missing ImageMagick's `FileNotFoundError` escaped the
  fallback to the next route, and a failed crop on the portal retired it
  for the session. A window partly off the desktop is now refused as that,
  rather than as a bad region the caller never passed. A failed capture
  also removes its temporary file.

- **X11 errors say "window is gone" only when it is.** Any refusal was
  reported that way.

- **`assert_tab_order` checks focus the way `expect_focused` does.** It
  compared one name from `focused()`, which can be a stale node, so each
  step could use up its whole timeout. `timeout=None` never returned.

- **Every pyguitest exception can be pickled.** Five could not, so a
  failure in a pytest-xdist worker showed as a crash.

- **`start_app([Path(...)])` works on Windows and macOS**, as it did on
  Linux.

- **`connect()` closes the backend it built when a Session option is
  wrong.** A misspelled keyword left a virtual input device or a portal
  session open.

- **A window that closes is reported as `WindowNotFound` by the AT-SPI window
  calls**, and `active_window` skips one that closed while it looked.
  Whatever the accessibility library raised came through instead.

- **COSMIC: a monitor plugged in or removed is noticed.** The outputs were
  read once, when the session connected. Handles of closed windows are also
  released, where a long session kept two objects for each.

- **Windows: coordinates are right from any thread.** DPI awareness was set
  only on the thread that connected, so on a scaled display a call from
  another thread read and clicked scaled-down positions.

- **Windows: input refused outside the interactive desktop says so.** In an
  SSH session, a service or a scheduled task the error suggested only that
  the other application had higher privileges.

- **Windows: keypad keys have their own names.** `KP_Home`, `KP_Page_Up`,
  `KP_Begin`, `KP_Equal` and the rest were refused, as were `Clear` and
  `ISO_Left_Tab`.

- **Windows: `element_at` answers with the element it found** when that
  element's provider will not list its children, instead of raising. A search
  for the `unknown` role finds what reads back as `unknown`.

- **X11: a desktop with no windows open is an empty list.** It was taken for
  a window manager that publishes none, and the fallback returned windows
  that were not applications. On 16-bit displays a pixel is read at its real
  size.

- **`pyguitest inspect` prints its install advice on stderr.** Where no
  element tree could be read, `inspect --json > tree.json` wrote the advice
  into the file.

- **`pyguitest migrate` fails when it finds no Perl source.** A mistyped or
  empty directory exited 0, so a CI check on it passed with nothing scanned.

- **Clipboard text keeps its line endings on Linux and macOS.** CRLF and CR
  came back as a plain newline.

- **Sway, Hyprland and niri: a window title that is not UTF-8 no longer ends
  the window list.** Sway events with missing fields are also accepted, and
  a reply that is not JSON raises without confusing the next one.

- **`ydotool`: `type_text` refuses a character it has no key for**, where it
  left the character out and reported success.

- **The pointer never overshoots off the desktop.** `move_mouse_naturally`
  aimed past a target at the screen edge.

- **Acting on a window that has closed raises `WindowNotFound` on KDE,
  Hyprland and macOS too.** On KDE every window action, and on Hyprland a
  close, returned normally having done nothing. macOS said the operation was
  unsupported.

- **An unknown key name is a `ValueError` through `xdotool` and `wtype`
  too.** `xdotool` ignores one and exits 0, so nothing was pressed and
  nothing was said; `wtype` failed with a general error.

- **`uinput`, `ydotool` and Windows press the Korean and Japanese input-method
  keys** they have a code for, under the same names as the other backends.

- **`expect_focused` looks the element up once per attempt.** It searched
  twice, so on a large tree it made half the attempts in its timeout.

- **GNOME: `window_at` ignores windows on other workspaces.** It could
  return one that was not showing. This needs the new extension.

- **`inputcapture`: an unanswered permission dialog raises
  `PermissionRequired`** rather than reporting the portal as missing.

- **`app.stop()` no longer raises when the signal is refused**, and reports
  whether the program went.

- **The Perl port checker reads `$$` as the process id.** It lost its place
  in the script there.

- **Input detection matches what `connect()` uses.** `doctor` counted the
  libei library without its Python binding, and did not count python-xlib on
  an X11 session, which needs no tool.

- **Diagnostics.** The no-display note said the opposite of what it meant;
  AT-SPI refusals named properties that do not exist; the GNOME extension
  state was unreadable in a translated session; a single-quoted
  `/etc/os-release` value was not recognized; and a tool printing a
  version that is not UTF-8 raised.

### Documentation

- Corrected the python-libei and `sync()` version floors, the Windows
  AltGr description, where PyGObject comes from, the macOS PostEvent
  prompt that never appears, and two examples calling `Session(...)`
  where `connect(...)` is meant.
- The examples that launch an editor find its window by pid, and
  `07_keys_and_pointer.py` counts down before it selects all and deletes in
  the focused window.

## [0.40.0] — 2026-12-31

### Added

- **`Session.pointer_reaches(element)`: whether a pointer click on the
  element would land on it.** `click(via="pointer")`, `double_click()` and
  `drag_element` aim at the centre of the element's rectangle and send the
  event to whatever is there -- and an element keeps its rectangle while it
  is scrolled out of view or covered by another window, so the click went
  to the status bar, the taskbar or the other application without an
  error. This asks first, so a suite can fall back to `via="action"` where
  the pointer cannot land. The answer walks up from the element under the
  point, compares by the backend's native identity where one can be read
  (UIA's runtime id -- where two same-named twins with identical retained
  rectangles are told apart), and by the published fields where it cannot
  (an AT-SPI application registered twice has two objects for each widget).

- **`kdotool` reports each window's process id.** KWin's `getwindowpid` is
  read -- batched with the title and class reads, one spawn for the whole
  listing -- so `WINDOW_PID` is no longer withheld on KDE. The recorder's
  first click in each KDE window used to search every application on the
  desktop for it and fell about five seconds behind.

- **Qt's `push button menu` reads back as `Role.PUSH_BUTTON`.** The Qt that
  Fedora and FreeBSD package gives a button that opens a menu a role of its
  own; `canonical_role` now folds it into the push button every other build
  publishes, the same way the `button`/`push button` rename is hidden.

### Changed

- **Breaking: `assert_focused` and `expect_focused` take `role` before
  `name`.** Through 0.39.0 the pair took `name` first -- the opposite of
  every other locator in the API -- so a positional call written for it
  now filters on the wrong thing. A swapped call is caught where the role
  set can tell: the hint names the argument that is not a role this
  package knows.

- **The `expect_*` family looks the element up again on every poll.** A
  widget destroyed and rebuilt under the expectation -- a list refilled, a
  label replaced -- left the old wrapper answering stale defaults forever,
  so the expectation timed out on a condition that was already true of the
  new widget. Correctness over the extra lookups, deliberately.

- **`click()` on a disabled control raises `CapabilityUnsupported`.** The
  AT-SPI action route reported success while the toolkit dropped the
  event; a disabled control cannot take the action, and silence said it
  had.

- **`send_keys`'s `&` (AltGr) presses Ctrl with the right Alt on
  Windows.** The right Alt alone is plain Alt on a layout without a third
  level, so a recorded AltGr chord replayed as a menu accelerator there;
  Windows itself synthesizes Ctrl+right-Alt for AltGr, and now the
  injection does too. A send that fails half-delivered releases the keys
  it pressed -- SendInput can queue the Ctrl-down and refuse the rest,
  which left Ctrl down modifying the user's own typing -- sparing any key
  another recorded hold still owns.

- **`find_window` and `expect_window` answer the focused window when
  several share a title, on Sway, Hyprland, KDE and GNOME** as they
  already did on X11, Windows, macOS, COSMIC and niri: the listing's
  focused-last move now lives in one `base.focused_last` helper instead of
  a copy per backend, KWin's through one `getactivewindow` spawn skipped
  for listings with fewer than two windows. On GNOME the extension's own
  `ListWindows` now answers in stacking order (bottom-to-top), and a
  running instance that confirms it (the new `ListsByStacking` probe) is
  not reordered at all -- an always-on-top window rightly lists after the
  focused one below it; the focused-last move stays as the cover for an
  older deployed extension and for a Mutter without
  `sort_windows_by_stacking`.

### Fixed

- **A second hold of one key on Windows survives the first release.**
  `win32`'s holds were a set, so holding a key twice collapsed to once and
  the first release took it down while a caller still counted on it; now a
  counter, like every other backend's.

- **The macOS pointer wait takes ±1 pixel or a 50 ms settle.** Exact
  equality stalled 250 ms on a target the compositor clamps -- a screen
  edge, a multi-display boundary -- where the pointer rests a pixel off
  forever.

- **A toplevel GTK 4.22.1 publishes as `filler` is handled whole.**
  `Element.role` reads it back as `frame` through the same typed-error
  path as every other read (an application dying mid-read raises
  `ElementGone`, not a raw GLib error), and a search for fillers no longer
  returns it -- the caller held an element whose role was not the one
  they filtered on.

- **The composite's held-keys guard answers truthfully in every shape.**
  With no member to inject through, the typed `CapabilityUnsupported`
  comes back rather than a hold refusal about injection that cannot
  happen; `undelivered_held_keys` is the union over members; and the
  deliver-before-reporting release of a button past a queued hold checks
  the provider implements the release first, so an inherited stub raises
  the typed refusal rather than bare `NotImplementedError`.

- **`choose()` on a Windows combo box acts only on its own list.** The
  open list is found on the desktop by process, and process membership is
  not ownership: another combo box's popup still up, same process, same
  item name, was chosen first -- changing the other control while the one
  asked kept its value. A popup now has to sit anchored against its box's
  rectangle (with slack for a drop shadow and WPF's slide animation), an
  unverifiable one is skipped, and a desktop that cannot even be
  enumerated no longer fails the call outright while the box's own
  subtree still holds the answer. A stale item that answers for a list
  filled anew is named in the error (`_twin_in`).

- **`element_at` keeps its answer when a stale hit's ancestors died.**
  Rejecting a hit walks its parents, and an application exiting
  mid-walk raised an ordinary error that threw away the whole frame --
  where the descent's fallback still had the valid window to give.

- **An XWayland origin refusal is re-asked instead of latched.** With no
  compositor listing, a frame whose two rectangles are identical at
  (0, 0) is refused -- the signature of a toolkit that was never told
  where its window is -- but an honest undecorated X11 window at the
  screen's corner carries the same signature and sheds it the moment it
  moves, so the per-process verdict is no longer cached for the session.

- **kdotool's batched listing cannot mis-assign titles, and a legacy
  empty listing is believed.** Each batched read is now framed by its own
  window's `getwindowid` echo, so a kdotool old enough to lose an answer
  -- whose lost final marker, met by a window titled exactly the desktop
  number, made the line count come out right with every later title
  shifted up one window -- is caught and the per-window reads answer
  instead; a title carrying its own newline now survives the batch whole.
  And a kdotool too old for the marked forms that prints nothing for a
  bare `search .` is believed -- an empty desktop is an answer -- exactly
  when `get_desktop` still prints, which the 0.1.0 that prints nothing
  for every command does not, so the known liar keeps its retry and
  error.

- **A `KWinEventsBackend` runner injected with the one-argument shape
  still works.** The native runner gained `timeout=` so a scan can be
  bounded, and an injected runner written before it raised `TypeError`
  out of `wait_for_window` before an existing match could be returned;
  adapted at construction instead.

## [0.39.0] — 2026-12-22

### Added

- **`ElementGone`: a typed error for an application that left the
  accessibility bus mid-read.** An element's `role`/`name`/property read,
  or an action on it, could fail because the owning application crashed,
  exited, or was dropped by the bus for not replying -- and the raw
  `GLib.GError` ("Message recipient disconnected", libatspi's "The
  application no longer exists") escaped through `Element.role` untyped,
  so a harness could not tell a dead application from a bug of its own
  without parsing D-Bus error text. Measured live against a Qt fixture
  dying mid-walk under host load. Those reads and the AT-SPI action
  routes now raise `ElementGone` (a `PyGUITestError`), carrying the
  bus's own words in the message; every other failure keeps its type.

### Changed

- **`send_keys`'s `#` now holds the Super/Windows key on every backend.**
  It mapped to the `Meta_L` keysym on the default tables, which a standard
  XKB keymap binds to level 2 of the *Alt* key -- so `#(e)` through `x11`,
  `eiinput` or `xdotool` pressed Alt+E (a menu accelerator) while every
  backend with its own table (uinput and ydotool via KEY_LEFTMETA, wtype's
  `logo`, win32's VK_LWIN, macquartz's Command) pressed the OS key: one
  recorded Super chord, two different gestures depending on transport. The
  sigil now resolves to `Super_L` on the default tables too, so it means
  one chord everywhere; the literal Meta keysyms keep their explicit route
  through `{LMA}`/`{RMA}`. Found tracing a pyguitest-recorder Super+E
  recording that replayed as Alt+E on X11 alone.
- **A composite declares `INPUT_SYNC` only when every member that injects
  input can confirm its own events, and `sync()` pings exactly those
  members.** Routed by capability alone, `sync()` could ping a member other
  than the one that injected: an EIS keyboard arriving without a keymap
  makes `eiinput` withhold KEY_EVENT/TEXT_ENTRY while keeping POINTER_* and
  INPUT_SYNC, so `send_keys` dispatched to `uinput` while `sync()`
  round-tripped eiinput's queue -- a True that said nothing about the
  keystrokes, silently reopening the has-my-input-arrived race the call
  exists to close. Where an injecting member cannot sync, the capability is
  withheld the way WINDOW_PID already is, so `supports(INPUT_SYNC)` tells
  the truth.

### Fixed

- **A negative coordinate survives the `swaymsg` fallback.** `SwayCLI`
  passed a sway command as argv without ending its options first, and
  swaymsg parses its own with GNU getopt, which permutes and so finds one
  anywhere -- so `move absolute position -100 -50`, which `move_window`
  builds for an output laid out left of or above the origin, came back as
  `swaymsg: invalid option -- '1'` and a usage dump. The socket transport,
  which sends the command as a string rather than an argv, was never
  affected, so this only ever struck a session reaching sway through the
  CLI. Measured against swaymsg 1.12.
- **`send_keys("{TAB}}")` presses Tab and types a brace instead of raising
  `unknown key name 'TAB}'`.** The `{}}` escape for a literal closing brace
  was applied after *any* brace construct, not only an empty pair, so the
  `}` following a named token was swallowed into the token -- a well-formed
  string reported as the caller's mistake. The escape now fires only where
  the grammar defines it, on `{}}` itself.
- **One transiently refused window can no longer withdraw
  `WINDOW_ACTIVATE` for the whole session, and a transient read error no
  longer disables the activation check forever.** The two-miss grace before
  the AT-SPI backend withdraws the capability was consumable by
  `Session.focus_window`'s own retries -- the same window re-asked every
  ~1.1s inside one call burned both strikes ~2.2s into a single
  focus-stealing refusal, and the latch has no reset. Misses on one window
  inside a retry burst now count as one attempt; the capability is
  withdrawn only when an independent attempt (another window, or the same
  one after the burst goes quiet) misses too, and a verified success clears
  the record. Separately, a transient `PyGUITestError` from the post-grab
  read-back -- demonstrably transient, since the pre-read a moment earlier
  succeeded -- latched `_activation_verified` and turned every later
  grabFocus into an unchecked silent no-op, the exact pre-0.37.0 defect the
  verification exists to refuse; the claim is now left pending instead.
- **`locate_image` clicks no longer land short on scaled Plasma X11.**
  `Compositor.KWIN` also names Plasma on X11, where kscreen-doctor still
  answers in scale-divided logical units -- not the physical space X11's
  windows, captures and pointer live in. Composed there, the `kscreen`
  member outranked `x11` for SCREEN_INFO, so 0.37.0's `desktop_region()`
  shrank every match by the global scale. The factory now stands aside on a
  plain X11 session, and `_screen_size` asks the X sources there too.
- **A GTK menu item's extents refuse rather than composing wrong on
  Wayland.** GTK renders a menu, popup menu or tool tip as its own surface
  while hanging it, accessibility-wise, under the control that opened it
  -- so the window-relative placement path anchored the overlay's
  rectangle to the main frame while GTK answered it in the overlay's own
  space. Composed, that was confidently wrong by the popup's whole offset:
  measured on GNOME Wayland, a menu item placed above its own window's top
  edge, and a click aimed by it landed on nothing. The two spaces cannot
  be told apart geometrically (the wrong answer still intersects the
  frame's box, like any half-scrolled child), so a node under a GTK
  overlay now raises the same typed ELEMENT_GEOMETRY refusal COSMIC's
  two-window listing already forces, naming the remedy (the accessible
  action or the keyboard). Qt translates overlay coordinates into the
  frame's own space -- measured correct on GNOME and KDE -- and composes
  exactly as before, as does an application whose toolkit cannot be read.
  The menubar OPENER composes too: GTK gives the slot that opens the popup
  role `menu`, but its own rectangle is in the window's plane -- measured
  live on GNOME, KDE and COSMIC, where the wayland capture check aims the
  opener by its extents and the menu opens. A bare `menu` asked about
  directly is therefore decided by its parent -- under a menu bar it is
  the slot and composes; under anything else it is a context-menu surface
  and refuses -- while a `popup menu` or `tool tip` node is the floating
  surface itself and refuses wherever it hangs.
- **A `within=` search on Windows reaches the window's open menus.** UIA
  roots a Win32 context menu (its own `#32768` toplevel) and a WPF/UWP
  popup (a toplevel Menu) at the desktop, not under the window that opened
  them -- unlike AT-SPI, which parents an application's menus inside its
  own tree. So `gui.menu_item("Do Thing", within=window)` -- exactly what
  the recorder generates from a real click in that window's context menu --
  raised ElementNotFound on replay, measured on Windows 10 19045. A
  `within=` search now also walks the process's own popup toplevels when
  the scope is a window, dialog or menu -- an open menu is part of the
  window's UI as the user sees it, and a submenu is its parent menu's own
  separate popup toplevel; "within this entry" still means that entry's
  subtree and nothing more. In-window matches come first; another
  window's popups stay out even inside one process (a popup is owned, via
  the Win32 owner chain, by the window that opened it -- unreadable
  ownership keeps the candidate rather than refusing it); a popup that
  closes mid-walk costs nothing but itself; and a desktop-wide search is
  unchanged. A menu scope -- itself a desktop popup -- is excluded from its
  own supplemental roots, so a search inside a menu can no longer answer
  with the menu itself; and the desktop listing's class/control-type
  conditions are re-checked per candidate, since a provider is free to
  ignore pushed-down conditions and would otherwise hand an ordinary
  same-process window to the walk as if it were a popup.
- **A click on an element whose UIA catch-all action fails degrades to the
  pointer instead of dying.** LegacyIAccessible's `DoDefaultAction` exists
  on nearly every element and fails on the ones with no real action --
  measured live on Windows 10 19045, where a recorded click on a plain
  label replayed into `COR_E_INVALIDOPERATION` and the generated script
  died, though the human click it transcribed works on any element. The
  catch-all's failure now reads as "no accessible action" and the click
  lands by coordinate; Invoke and Toggle keep failing loudly (a disabled
  button's refusal must be seen), and `via='action'` still surfaces the
  catch-all's own failure, since the pointer is forbidden there.
- **The off-screen aim guard works on multi-output desktops again.** It
  stepped aside whenever `screens()` reported more than one output --
  which, after 0.36.0 moved `x11.screens()` to per-RandR monitors, was
  every multi-monitor X11 desktop -- so a document-extent rectangle aiming
  thousands of pixels off-desktop was clicked at whatever the server
  clamped the pointer onto. The bound is now `desktop_region()`, the
  origin-aware bounding box, wherever the backend's own
  `desktop_region_spans_desktop` (new) says that box is the whole desktop
  (it also tightens the Retina bound to points, the space the pointer
  works in). Two desktops stay unguarded by design: multi-output X11,
  whose backend answers no `desktop_region` and whose `Screen`s carry no
  origins to build one from, and a Mac with a second display attached,
  where the region keeps the `screencapture` contract (the main display
  alone) and using it as a bound would refuse real aims at the other
  display. The single-output `screens()` check stays as the X11 fallback.
- **Region captures convert on multi-output scaled sessions, and inside
  nested compositors.** The envelope the composite lends its capture member
  refused any session with more than one output, on reasoning 0.36.1/0.37.0
  had already retired -- every screens-reporting backend now implements
  `desktop_region()` -- so a dual-monitor KDE session at 150% kept cropping
  logical units as pixels, the exact wrong-rectangle defect the mechanism
  was built against. The lender now hands over the member's own
  `desktop_region()`, origin included (a layout starting left of or above
  the primary re-bases the region before any fit), and the lent answer
  outranks the Mutter probe: inside a nested compositor on a GNOME host the
  session bus answers for the *host's* Mutter, so the probe-first order
  converted a nested session's crop against the host desktop's layout --
  and every non-GNOME crop paid a doomed D-Bus probe besides.
- **uinput's screen size is read from the session's own Wayland protocol
  wherever no CLI can answer.** The per-compositor probe list had been
  caught incomplete twice and was still blind on river, Wayfire and labwc
  -- WLROOTS sessions the input path fully supports -- so the device's
  absolute axes were declared for the 1920x1080 constant and every
  commanded pointer position landed at a scaled-off point. A compositor-
  agnostic wl_output/xdg_output bind (the machinery cosmic.py already
  carries, now reachable as an outputs-only handshake) backs every Wayland
  session -- reading the origin from `xdg_output.logical_position`, because
  sway leaves `wl_output.geometry`'s x/y at (0, 0) and publishes the layout
  only there (measured on a headless two-output rig: a discarded
  logical_position read a moved output as sitting at the corner); `_kscreen_size` now reads the same `--json` arithmetic
  `screens()` rests on instead of regex-scraping the colour-coded human
  listing (which a wording change broke silently), and `_cosmic_size` uses
  logical widths rather than mixing a logical origin with physical mode
  pixels -- the same unit split the Hyprland leg was fixed for.
- **Restoring a sway window is a state request, not a toggle.** Restore was
  `scratchpad show`, which for a visible criteria-matched scratchpad window
  hides it again -- a defensive second restore vanished the window under a
  success reply, and restoring a never-minimized window got sway's "not in
  the scratchpad" refusal. Restore now checks the window's state first and
  leaves a visible window alone.
- **`window_at` on sway no longer answers a window a click cannot hit.**
  The hit-test fed on every view in the tree -- scratchpad-hidden windows
  and inactive workspaces included, whose rects overlap the visible
  workspace's coordinates -- and last-match-wins could answer the hidden
  one. Visible views only now, the same line the Hyprland backend already
  drew.
- **A niri transport that answers nothing raises a typed error instead of
  `TypeError`.** `niri msg --json windows` exiting 0 with empty stdout
  parses to None -- "nothing is known", not the empty list's "no window is
  open" -- and the listing paths iterated or sorted it into a bare
  TypeError out of `Session.windows()`/`find_window()`, where every other
  transport failure arrives typed.
- **`windows()` on KDE is three subprocess spawns, not one plus two per
  window.** Each kdotool invocation is a fork/exec plus KWin's D-Bus
  scripting round trip (~50-200ms), so a 10-toplevel listing cost ~21
  spawns and 1-4 seconds -- longer than `find_window`'s own 0.5s poll
  interval. Titles and classes now ride two chained invocations
  (`kdotool getwindowname <id> getwindowname <id> ...`), trusted only when
  the output lines up one-per-command and falling back to the per-window
  reads otherwise.
- **`send_keys` with a carriage return no longer raises mid-string on
  ydotool.** `\r` and `\n` both send Enter -- the contract the base, x11
  and uinput tables already state -- but ydotool's table lacked `\r`, so
  CRLF text (which `quote_for_type` passes through untouched) raised
  `ValueError` halfway through typing on that backend alone.
- **`type_text(delay=0)` types at full speed on the tool backends.** The
  command builders gated the delay flag on truthiness, so an explicit 0 --
  the documented session default -- omitted it and the tool's own default
  applied: xdotool inserted 12ms per key, turning a 500-character
  `type_text` into ~6 seconds and giving `type_text_naturally`'s
  per-character calls a rhythm nobody asked for. `--delay 0` is now passed
  explicitly -- except on wtype, measured live on COSMIC: it *refuses* an
  explicit zero ("Invalid sleep time"), and its own default is no
  inter-key sleep at all, so the bare spelling is the documented 0 there.
- **`wait_for_process` matches a plain string literally.** It compiled the
  name as a raw regex, against its own docstring's promise of
  find_window-style matching: `wait_for_process("notepad++")` raised
  `re.error` instead of waiting, and `"run (dev).sh"` read `(dev)` as a
  capture group -- matching a command line that does not exist and timing
  out on the one that does. Plain strings now go through the same escape
  `find_window` uses; compiled patterns keep full regex power.
- **`wait_for_idle` honours its timeout.** The loop slept a full interval
  after checking the deadline, so `timeout=0.05, interval=1.0` returned
  after ~1s -- the same twentyfold overrun `_poll_until`'s docstring
  records fixing. A timeout with no room left for one full sampling window
  now returns False at the bound (a truncated window would under-read a
  busy process as idle, since the delta divides by the interval).
- **A held macOS element's `name` follows the widget.** AX titles are
  mutable -- Play becomes Pause -- but `name` and `description` were
  memoized through the per-wrapper attribute cache, so
  `wait_until(lambda: btn.name == "Pause")` timed out on macOS while the
  identical script passed on Linux and Windows. The mutable identifying
  text is now read fresh (absence is still latched: an element that does
  not publish the attribute at all stays cheap to re-ask), the same split
  already drawn once for the text/value read. `kAXErrorNoValue` and a
  no-error `None` are answers about the moment, not the element, and are
  no longer latched as unsupported -- latched, one empty instant between
  documents left every later fresh read blank while the title had long
  come back.
- **Composing a second composite over a member no longer changes existing
  `Window` hashes.** `CompositeBackend.__init__` rebound every member's
  identity scope, and `Window.__hash__` reads it live -- against its own
  "set once, never changes" promise -- so windows already held in sets
  broke membership silently and stopped comparing equal to the first
  composite's other members' windows (`is_window_open` answering False
  about an open window). The first composite's claim now stands, and the
  second composite's fresh members join that established scope rather than
  starting one of their own -- split across two scopes, a fresh watcher's
  Window compared unequal to the reused lister's for the same handle,
  the same false `is_window_open` from the other side. Only members
  already claimed by two *different* composites stay apart, since
  reconciling them would mean rebinding one.
- **The first click after `connect()` is no longer silently dropped on a
  loaded machine.** The uinput backend slept a flat 0.2s for udev to
  process its new device -- too short on a loaded VM, where the first
  injected event vanished with no error. `udevadm settle` (bounded) now
  asks udev's half of the question outright; the 0.2s then still runs,
  because settled only means the node exists with its tags -- the
  compositor must still notice the device and open it, nothing announces
  when it has, and that sleep is the only cover that half has ever had.
- **A `wait_for_window` backlog event naming an already-closed window is
  rechecked on COSMIC too.** The subscribe-before-scan wait is now one
  template over three hooks (its hand copies had drifted fix by fix: the
  deadline-capped recheck reached sway two review rounds after GNOME, KWin
  settled for skip-when-spent, and COSMIC had no recheck at all); COSMIC's
  recheck answers free of charge from the connection's own records.

### Documentation

- **`send_keys`'s own grammar no longer calls `#` the Meta key.** The
  sigil's move to `Super_L` above was recorded in the key table and in
  `MODIFIER_KEYS`, but `send_keys`'s docstring still named the opposite as a
  per-platform caveat -- "`#` is Meta rather than Super on the Unix
  backends" -- which is both the pre-change behaviour and, since `Meta_L`
  now reaches that key only through `{LMA}`/`{RMA}`, the one key `#` is
  certain not to press. Corrected there, in the grammar summary, in the
  Win32::GuiTest provenance notes that gloss the prefix, and in
  `docs/input.md`, which taught it as one of two Windows differences when
  `&` is now the only one.
- **`Session.extents` documents the refusal it can raise.** It described
  only `None`, so the shape it taught -- test the result against None -- had
  nothing to say about an element whose window cannot be placed or about a
  GTK overlay, both of which raise `CapabilityUnsupported` instead. Holding
  `ELEMENT_GEOMETRY` does not rule either out, since the capability speaks
  for the session and the refusal for one element, so a caller following the
  docstring had no way to know. Both outcomes and what to do about each --
  never aim a popup item by its extents -- are now stated where they are
  read.
- **The `&` row of the key table describes what `&` does now.** It said that
  on macOS the prefix "is typed as a literal ampersand rather than held",
  which is the behaviour `send_keys` was changed *away* from -- a sigil the
  backend has no key for raises `CapabilityUnsupported` rather than quietly
  becoming text, and `docs/input.md` has said so for some time while the
  generated table went on promising the old silence. The Windows half was
  missing entirely: `&` is `VK_RMENU` there, the right Alt, which is half of
  AltGr, and `docs/input.md` claimed an `&(...)` group "has to expand to
  both" Ctrl and right Alt when nothing expands it. Both are now stated as
  measured, in the table, in `send_keys`, and in `docs/input.md`, and the
  refusal has a test of its own.
- **`docs/security.md` covers the generated script, not only the session
  file.** Its recording section named one artifact and one remedy, where a
  run can leave two credential-bearing files and the recorder ships controls
  for them: `--sensitive`, `--exclude-window`, `--no-redact` and the 0600
  modes are now described, with their honest limits and a link to the
  recorder's own privacy recipes.

## [0.38.1] — 2026-12-20

### Fixed

- **`focus_tracking_works()` and `assert_focused()` no longer tell readers
  that GNOME publishes no per-widget focus.** It does. The claim came from a
  2026-09 reading that `docs/validation.md` itself marks **superseded** --
  two elements carry `FOCUSED` on GNOME, the shell's toplevel and the
  focused widget, and a root-first tree walk reached the shell's first, so
  the reading was this package's bug and was fixed on 2026-09-21 by scoping
  the search to the active window's application. The docstrings kept quoting
  the superseded half, which is the whole hazard of a record that pairs a
  finding with its correction. Re-confirmed live on GNOME Wayland
  (2026-12-18): `focus_tracking_works()` answers True. They now name a
  session with no element tree at all -- KDE through kdotool and uinput --
  as the case that genuinely cannot report focus, and warn that a True
  answer still does not make `focused()`'s single pick trustworthy where a
  toolkit leaves `FOCUSED` on nodes nobody touched.

## [0.38.0] — 2026-12-18

### Added

- **`Session.expect_focused()`** — the polling twin `assert_focused` never
  had, while every other state assertion here already had one
  (`expect_checked`, `expect_enabled`, `expect_showing`, `expect_value`).
  Same arguments as `assert_focused`, in the same order, plus `timeout` and
  `interval` — a poll never overshoots the deadline, so an `interval` larger
  than the `timeout` cannot quietly turn a tight deadline into a loose one;
  returns the focused `Element` and raises the same
  `FocusMismatch` with the same message once the deadline passes. Its
  absence was not cosmetic: callers wrote
  `wait_until(lambda: gui.focused().name == want)` instead, which asks a
  weaker question, because `focused()` returns **one** element out of
  everything claiming the focused state. Measured on GhostBSD/MATE with
  Qt 6: one click on a `QLineEdit` left twelve nodes claiming focus at
  once — hidden combo-box list items, page tabs, a table cell — with the
  entry among them and `focused()` naming a hidden `'Norway'` list item, so
  the name comparison was False for a control that genuinely had focus.
  Filtering first and reading the state of what matches, which this and
  `assert_focused` do, is right there and identical everywhere else.
  Needs a desktop that publishes per-widget focus — ask
  `focus_tracking_works()` first.

### Fixed

- **`inputcapture` no longer declares capture the portal did not grant.**
  The session asks for a pointer — its single operation is a pointer wait —
  and the portal answers with what it actually granted, which a compositor
  unable to capture one will not include. `INPUT_CAPTURE` was declared
  regardless, so `wait_for_pointer_activation()` was promised against a
  session that could never deliver it. The declaration now compares the
  grant against the request: no overlap withholds the capability, and a
  portal that said nothing keeps it, since withholding capture from a
  session that works is the worse error. This needed python-libei to
  surface the field at all — it reads it from `CreateSession` on v1 and
  `Start` on v2, and discarded it in both — so the grant is read through
  `getattr`, and a python-libei older than 0.8.6 reports "said nothing"
  rather than becoming a hard floor. `scripts/capability-audit.py` reports
  this backend as probed rather than unconditional, which was the last
  declaration-level entry on its residual list.

- **`portal` no longer claims a device the portal did not grant.**
  `SelectDevices` asks the RemoteDesktop portal for keyboard *and* pointer
  together, and the user's answer may be either one of them — the spec has
  `Start` return the device types the session actually holds. That field was
  read only for its restore token, so a session granted a keyboard alone
  still declared `POINTER_BUTTON` and `POINTER_SCROLL`: a pointer call would
  fail at the portal while `gui.supports(...)` said it should work, which is
  the same shape as the X11 window operations that silently did nothing with
  no window manager running. Each half is now declared from its own bit.
  A portal that returns no `devices` field has said nothing rather than
  "nothing was granted", and that case keeps the requested set — withholding
  input from a session that works is the worse error, so the fallback is
  optimistic and documented, and narrows as implementations catch up. An
  injected `session_handle` reads the same way: this backend never saw that
  session's consent. `scripts/capability-audit.py` now reports the backend
  with no unconditional claims at all. Measured against a real portal rather
  than inferred from the spec: on xdg-desktop-portal 1.21.1 under GNOME,
  `Start` answered `{'devices': 3}` — keyboard and pointer both granted — so
  the new branch is the one a current desktop takes and the fallback covers
  the older ones.

## [0.37.0] — 2026-12-14

### Fixed

- **`locate_image` is no longer off by the scale on KWin, sway, Hyprland or
  niri either.** 0.36.1 closed this on GNOME and COSMIC and named the other
  four as owed, on the reasoning that each knew its outputs' sizes but not
  where those outputs sat — so a rectangle there would be a guess. That
  reasoning was wrong. Every one of them publishes an origin in the same
  record as the size: sway's `rect`, niri's `logical`, Hyprland's `x`/`y`
  and KScreen's `pos`, which the fixtures in `tests/test_kscreen.py` had
  been carrying unread since they were captured live. Two were already being
  read for it elsewhere in this package — `NiriBackend._output_origins`
  turns a workspace-relative window position into a screen coordinate with
  exactly those numbers, and `_wlroots_size` has merged all three wlroots
  layouts since 0.23.0. `Screen` still carries no origin and none of these
  ask it for one.

  **The work is the units, not the merge.** sway and niri answer logical
  origins *and* logical sizes, so nothing is divided; Hyprland and KScreen
  answer a logical origin beside a physical extent, so only the extent is —
  after Hyprland's quarter-turn swap, and without one for KScreen, whose
  `size` arrives already rotated. A logical origin merged with a physical
  extent is wrong asymmetrically on a multi-monitor layout, since each
  origin already accounts for its neighbours' logical widths. The merge
  itself is now one shared `base.layout_region`, which `cosmic` also uses,
  and it takes the smallest origin rather than assuming (0, 0).

  **Live on sway, on a two-output headless session** — a real compositor
  and a real layout, no hardware, the same device the RandR rig is for
  `x11.screens()`. At 200% with one output at `(-1000, -50)`:
  `desktop_region()` answered `(-1000, -50, 1920, 720)`, matching
  `swaymsg`'s own JSON, where the inherited body answered `None` on the same
  session. `grim`'s capture there is 1280x720 device pixels over a 640x360
  logical desktop, so the frame `locate_image` builds carries scale 2.0
  instead of 1.0 — a match at image (1000, 500) that used to come back as
  screen (1000, 500), off that desktop entirely, now comes back as
  (500, 250).

  **And live on the other three, each against its own compositor's reporting
  tool with the inherited `None` as the control in the same run**: KWin
  (Fedora 44) and niri (KaOS) at 100% and again at **200%**, both scales set
  for the reading and restored; Hyprland (Omarchy 0.56.2) at 100% and 200%
  too, which needed a rewritten `monitors.lua` and a reload because
  `hyprctl keyword` is refused by that box's Lua config parser. The three
  200% readings are what make this more than a tautology, and they fall on
  opposite sides of the unit split — KWin still reported `size` as the
  1280x800 mode with `scale=2`, and Hyprland still reported
  `mode=1920x1080`, so their `(0, 0, 640, 400)` and `(0, 0, 960, 540)` *are*
  the division; niri's `logical` block itself became 640x400, so the same
  answer there is the division correctly not happening.

  **GNOME's scaled case is measured now too, and fractionally.** 0.36.1 left
  it resting on `layout_size`'s arithmetic for want of a way to set a scale
  from a shell; Mutter's own `ApplyMonitorsConfig` is one. At **1.25** the
  answer is `(0, 0, 1024, 640)` and at the mode's largest offered scale,
  **1.495327115058899**, it is `(0, 0, 856, 535)` — where the raw divisions
  are 855.99999 and 534.99999, so truncation would have lost a pixel off
  each edge and `round()` lands on the size Mutter actually lays out. That
  makes the rounding `displayconfig.logical_monitors` has always done a
  measured choice rather than a reasoned one. (Mutter also *refuses* the
  scale it advertises if the value is read rounded to three decimals, which
  is worth knowing for anything that drives a GNOME scale.)

  **And KWin's origin is now observed rather than reasoned.** The live KDE
  box presents one connector and KWin exposes no virtual-output method, so a
  second head came from `kwin_wayland --virtual --output-count 2` on its own
  session bus and socket — a real KWin 6.6.4 beside the live one, which was
  confirmed untouched. Two outputs at scale 1 merge to `(0, 0, 1280, 800)`;
  with the second at scale 2 and moved to x=1280 the answer is
  `(0, 0, 1920, 800)`. That row needed a witness other than this package's
  own arithmetic, since a probe deriving the logical size the same way
  agrees whatever the truth is: `org.kde.KWin.supportInformation()`
  reported `Geometry: 0,0,1280x800` and `Geometry: 1280,0,640x400` for the
  pair, while `kscreen-doctor` still reported the second as
  `size=1280x800 scale=2` at `pos.x=1280`. So `pos` is in logical units and
  the logical size is the mode over the scale — both halves of what
  `kscreen` rests on, from the compositor's own mouth rather than from
  libkscreen's source.

  `cosmic` was
  re-measured for the same reason a refactor demands it — the merge moved
  out from under a backend that was already right — and answers the same
  pair 0.36.1 recorded, at 100% and 200%. See `docs/validation.md`.

- **`atspi` stops claiming WINDOW_GEOMETRY once its reader has failed.** It
  added the capability whenever `_screen_coords_trustworthy` — which answers
  the X11-versus-Wayland coordinate question and says nothing about whether
  dogtail's reader runs. Inside a GNOME session dogtail routes
  `position`/`size` through gnome-ponytail-daemon, so on a private X server
  the read fails while `x11` sits in the same composite able to answer it,
  and because a composite routes on the *declaration*, `atspi` (priority 90)
  kept winning the capability from `x11` (40). Found by running the
  recorder's own live capture check on this desktop, where it stopped the
  replay dead.

  It cannot be probed up front — dogtail needs a real accessible to read and
  `capabilities` is evaluated at composition, when there may be no window at
  all — so the first failure is the probe, and `supports()` tells the truth
  about the session from then on. **The latch asks whether the node is still
  answering first**: that `except` covers every exception, a window that
  closed between the listing and the read included, and one stale handle
  must not withdraw the capability for a session with no way to reset it.
  `scripts/capability-audit.py` now classifies it as probed rather than
  unconditional.

- **`atspi` no longer reports a window activation that did nothing.** It
  declared WINDOW_ACTIVATE unconditionally and implemented it as dogtail's
  `grabFocus` on the window's own accessible — which, measured on two
  sessions, moves nothing: on Debian 13 GNOME/Mutter and on GhostBSD
  MATE/X11 the call raised nothing, returned, and left the active window
  exactly where it was. The reason is structural rather than per-desktop, and
  notably **not** a Wayland-only condition the way this backend's coordinate
  questions are: a frame is not a focusable widget, and AT-SPI has no
  window-manager authority to raise one with. This was the open
  `AtspiBackend` entry in the capability audit's residual queue.

  `activate_window` now reads the result back through this backend's own
  `active_window`, once per session. The active window is read **before**
  the request as well as after, because a target that is already active
  cannot evidence anything — a grabFocus that does nothing passes the
  read-back exactly as a working one would, and latching that would stop
  every later activation being checked. The comparison is by window
  *identity*, not title: two windows can share one, and a title match passes
  for an activation that moved focus to the other. A miss raises a plain
  `PyGUITestError` and **not** `CapabilityUnsupported`, because
  `Session.focus_window(attempts=5)` reads the typed refusal as "asking is
  impossible" and abandons its remaining attempts while it retries anything
  else — which is right for a request a compositor may have dropped — and
  the capability is withdrawn only on the **second** miss, so a slow manager
  or a one-off focus-stealing refusal cannot take it down for a session that
  has no way to reset it. A `BackendCallTimeout` from the read-back
  propagates and leaves the verification pending: a reader that stopped
  answering is not evidence that activation works.

  **Callers see no loss, which was checked rather than assumed.** On both
  boxes `Session.activate_window` still activates: the composite routes the
  window family to a member that can place windows, so the call goes to
  `gnomeshell` on GNOME and `x11` on GhostBSD, both of which really do it.
  The refusal only surfaces where `atspi` is the sole provider, and there it
  replaces a silent no-op — which is the whole point.

- **A disabled sway output is no longer a screen.** Measured on the same
  session: `swaymsg output <name> disable` leaves the output reported with
  `active: false`, a zero `rect` and a **null** scale, and `screens()` was
  passing that straight through — a zero-sized `Screen` carrying
  `scale=None`, which is a value every arithmetic caller of `screens()`
  divides by. `niri` and `kscreen` already skipped their disabled outputs;
  sway was the backend that did not. One such caller is
  `pyguitest-recorder`'s own scaled-session safeguard, which reads
  `float(screen.scale) != 1.0` over this list inside a blanket `except` —
  so a `None` reaching it answers "nothing is scaled" rather than raising.
  Measured, and it is order-dependent: `any()` short-circuits, so the
  safeguard survives a disabled output that sorts *after* a scaled one and
  goes inert on one that sorts before it. Which is the same way that
  safeguard was inert on KDE until 0.30.0 gave KWin a `SCREEN_INFO` member
  at all.

- **The uinput device's absolute axes are no longer declared too large on a
  scaled Hyprland session.** `_wlroots_size`, which runs before any backend
  exists, read `hyprctl monitors`'s `width`/`height` straight through — the
  physical mode — while taking its `x`/`y` as logical. That declares the
  axes over a range `scale` times too large, and every commanded pointer
  position then lands short by that factor: the same failure the niri leg of
  that function was added to fix, where a sweep of 121 clicks reached
  nothing. Hyprland's own validation box runs at scale 1, which is why it
  never showed. The envelope now goes through the same two helpers
  `HyprlandBackend.screens()` uses, so the two cannot drift.

  **Shown, now that the box can be scaled.** On one live Omarchy session at
  scale 2 — set for the run and restored — the fixed reading declares the
  axes over (960, 540) and a pointer aimed at (240, 135) and (480, 270)
  arrives at exactly those, per `hyprctl cursorpos`; with
  `_hyprland_output_rects` patched back to the pre-fix identity the axes go
  over (1920, 1080) and the same two aims land at (120, 67) and (240, 135).
  Half, in both axes, in both aims. Same session, same device, same aims.

## [0.36.1] — 2026-12-13

### Fixed

- **`locate_image` is no longer off by the scale on GNOME and COSMIC.** It maps
  a match back through `desktop_region()`, and every Linux backend answered
  `None` — "the capture starts at (0, 0) at one pixel per logical unit" — which
  is exactly what a scaled Wayland session is not: a whole-desktop capture
  there is `scale` pixels per unit, so a match came back off by that factor and
  a `within=window` search cropped its haystack to a logical rectangle read as
  image pixels. The base class had named this as owed rather than guessed at,
  because closing it needs an origin and `Screen` carries none. Two backends
  have one: `gnomeshell` answers the logical layout `displayconfig.layout_size`
  already measures, from the (0, 0) corner Mutter normalises to, and `cosmic`
  the bounding box of its outputs' own logical origins — `wl_output.geometry`'s,
  which its xdg-output handler records as agreeing with
  `xdg_output.logical_position` — measured from the smallest corner rather than
  an assumed one, since nothing in that protocol promises normalisation.
  `capture(region=...)` was never affected; it derives the scale from the image
  and the logical envelope instead.

  **Live on both compositors.** On COSMIC at **200%**: `desktop_region()`
  answers `(0, 0, 640, 400)` for a 1280x800 panel, against the base class's
  `None` — so the ratio `locate_image` derives is 2 where it used to assume 1 —
  and at 100% both readings agree, which is the identity the default gave.
  Cross-checked against `cosmic-randr`'s own mode and scale, with the box's
  scale restored afterwards. On GNOME: Mutter's one logical monitor at
  `(0, 0, 1280, 800)`, `layout_size()` `(1280, 800)`, and `desktop_region()`
  the same rectangle, with `gnomeshell` live in the composed session. GNOME's
  *scaled* case rests on `layout_size`'s own arithmetic, which earlier rounds
  drove at 150% and 200%, rather than on a fresh scaled run — that box has no
  command-line way to set one.

  **Still owed, and now named in `docs/validation.md`:** `kscreen` (KWin) and
  the `windows` group's wlroots members, each of which knows every output's
  size but not where the outputs sit. `x11` is deliberately not on that list:
  an X root starts at (0, 0) and X11 has no scale, so the default's identity
  reading is already right there.

## [0.36.0] — 2026-12-13

### Fixed

- **`screens()` on X11 reports each monitor, not the X screen holding them
  all.** Two monitors are, on all but the rarest setups, *one* X screen with
  two outputs inside it — so iterating `screen_count()` answered "one screen"
  of their combined size, which is true about the protocol and useless about
  the desk: a caller centring anything on those numbers aimed at the seam
  between the panels. Each root is now asked RandR 1.5's `GetMonitors` first
  — the same list `xrandr --listmonitors` prints, including the virtual
  monitors a `--setmonitor` defines, with live sizes rather than the
  connection-setup record — and its answer replaces that root's single entry.
  Per root, not once for the default one, so a `:0.1` second X screen is not
  dropped; the indexes stay contiguous across the two sources; and the X
  screen remains the answer wherever RandR cannot give one (no extension, a
  python-xlib without `get_monitors`, a server that errors), since a purely
  informational call should not start raising. Proven on an `Xvfb` with two
  monitors defined over the wire: three monitors reported where the server
  reports three, and the *same server* answers one 2560x1024 screen with the
  RandR path disabled — the control that makes the pass load-bearing. The
  monitor's name comes from its atom (`DP-1`), falling back to a positional
  label, and `scale` stays 1.0 because X11 publishes no per-monitor scale. Two
  internal readers key on "exactly one screen" and therefore step aside on a
  multi-head X11 desktop, as they already did on every multi-output Wayland
  session: the off-screen bounds check for element gestures, and the
  composite's envelope hint for region cropping. Neither costs anything here
  — an X11 capture is one pixel per logical unit, so the hint's absence
  leaves the crop identical — and `desktop_region()`, which the composite's
  own docstring names as the thing that would close this, is where the
  whole-desktop rectangle belongs now that `screens()` answers per monitor.

### Documented

- **The `eiinput` extra's floor note said 0.5.2 while the pin said 0.8.5.**
  The version moved with 0.35.1's refusal-translation work and the paragraph
  under it did not, leaving a comment that explained a floor three releases
  stale. It now opens with why 0.8.5 is the floor — `ei.unusable_reason()`,
  and the crash it reports — and keeps the older reasoning as the history it
  is.

## [0.35.1] — 2026-12-13

### Fixed

- **`eiinput` declines instead of raising a bare `RuntimeError` on a libei
  that cannot create a context.** libei 1.3.901 and 1.4.0 segfault when an ei
  context is torn down before its handshake completes — measured against the
  one Debian 13 ships — so python-libei 0.8.5 refuses to create one. That
  refusal is a `RuntimeError`, and this package's session composition
  understands only `BackendUnavailable`: a deliberate
  `connect(backend="eiinput")` propagated it as itself rather than taking the
  backend out of the running the way every other missing piece does. The
  backend now asks `ei.unusable_reason()` *before* negotiating a portal
  session — a user should not be asked to approve input injection for a
  backend that cannot work afterwards — and translates what
  `Sender.create_for_fd()` raises, `ei.Error` included, into
  `BackendUnavailable` carrying the reason. The `eiinput` extra's floor moves
  to python-libei 0.8.5 for the probe; an older binding has no opinion to
  report, and no refusal either, which is the problem the floor removes.

### Added

- **`debug` reports which libei is loaded, and `doctor` says when it rules
  `eiinput` out.** The same shape as the `altgr widths` line: `debug` prints
  the version python-libei read and, where it applies, the full refusal;
  `doctor` speaks only when the condition is live here, and says what it
  costs rather than naming a package that would not help — the fixed libei is
  1.5.0 and an affected distribution does not have one to install.

### Fixed (development)

- **The gate script's tag check no longer fires on a dirty tree.** It
  compares the packaged version with HEAD's tag, which describes what was
  built only when nothing is uncommitted — and preparing a release leaves
  exactly that: a bumped `__version__` sitting on the previous release's tag.
  It failed this release's own preparation. CI, which the check exists for,
  builds a clean checkout, so the protection is unchanged where it matters.
  The same one-line fix went into python-libei's copy of the script.

## [0.35.0] — 2026-12-10

A full cross-platform review of this package and the recorder, and a minor
because a number of answers change: a hit test over an open menu names the
menu item on macOS, a hit test over a minimized window on X11 names the
window a click would really reach, `screens()` reports logical units on
every backend whose own `geometry()` works in them, and a key the kernel
would have dropped is now refused out loud.

The findings share two shapes. The first is a contract stated where callers
read it — in a docstring, in `base.py`, in this file — with the code beneath
it drifted away from the statement: a call timeout reported as "nothing is
there", a dead search scope reported as a backend that cannot search, a
window reported as gone when nothing had gone anywhere. The second had never
once been visible, and could not have been: every box in the fleet ran at
scale 1 until this round, where a compositor's logical units and its
hardware pixels are the same number, so every place the two were mixed
looked correct in every live validation before it. Two boxes were rescaled
to find out — KWin at 150% and COSMIC at 200%.

Both shapes have the same root, and it is worth naming because it outlasts
this release: a fixture and a fix written from the same understanding agree
with each other whatever the platform does. Validating these on real
desktops corrected several of the findings behind them — one turned out not
to be a defect at all and its "fix" is not in this release, one is latent
rather than observed on the build available, one fixes nothing a user can
see, and one rested on a role rename that never happened — and it caught
fixes that were *inert or harmful* on the largest X11 desktops, which took a
second window manager of the other kind to tell apart from working. Each
entry below says which state it is in rather than implying the strongest
one; `docs/validation.md` has the round's own account, with the numbers.

### Added

- **`xkb.keysym_for_codepoint`**, the whole of libxkbcommon's
  `xkb_utf32_to_keysym` and none of the keymap machinery around it: which of
  the two or three keysyms that denote a character is the one a layout
  actually binds. `0` where the library is absent or too old to export the
  symbol, which every caller has an arithmetic fallback for. Added for the
  X11 typing fix below, and public because the question is useful on its own.
- **`pyguitest debug` names the X11 AltGr width source** — `server XkbGetMap`,
  `libxkbcommon (fallback)`, or `flattened core map (reduced guarantee)` — so
  a bug report says whether the reduced-guarantee path (reachable only when
  the server's XKB map *and* libxkbcommon are both unavailable, i.e. almost
  never) could be live on that host; carried as `x11_altgr_widths` in `--json`
  too. On that rare reduced-path host, `pyguitest doctor` now names
  libxkbcommon as the thing to install to restore full accuracy.

### Changed

- **Restoring a minimized X11 window may now raise and focus it**, where it
  previously promised not to. The restore path sends EWMH's
  `_NET_ACTIVE_WINDOW` on a manager that advertises it, because that is the
  only lever that works where iconifying leaves the window *mapped* --
  Mutter and Muffin, measured, where the old unconditional `MapWindow` is a
  protocol no-op and left a window listed but unrestorable. **The branch
  turns on whether the hint is advertised, not on how the manager
  iconifies**: a manager that unmaps still gets `_NET_ACTIVE_WINDOW` when it
  advertises one, and `MapWindow` is what is sent only where the hint is
  absent or no manager owns the screen. **Measured on Mint 22.3 under Muffin and on GhostBSD
  under marco, both of which advertise the hint: with focus on window A,
  restoring minimized window B leaves focus on B.** So a caller that focuses
  A, restores B and then types is typing into B — read `active_window()`
  afterwards, or call `focus_window` on the window you mean. The docstring
  said restoring does not re-raise or re-focus, which was true of the
  unconditional `MapWindow` this replaced.

### Fixed

- **A fifth round on the same pull request, from a CodeRabbit CLI pass, and
  both findings are in the X11 typing path the rounds before it reworked.**

  **A character typed the wrong letter where the active layout was narrower
  than another configured one.** The group read added this release placed
  group 1's AltGr levels at core indices 4 and 5 -- true when group 1 is four
  levels wide, which every case validated so far was. `XkbGetCoreMap` instead
  fills 4 and 5 with the *next* group's AltGr when group 1 is only two levels
  wide, and the flattened map cannot tell the two apart. So on `us,de` with
  `us` active, German's `€` flattened to index 4, which resolved as us's own
  AltGr: `type_text("€")` pressed ISO_Level3_Shift and a key that, in `us`,
  produces `e` -- a silently wrong character, the one outcome this path
  exists to rule out. The per-key group widths the core map drops are read
  back now, and **from the X server itself first**: an `XkbGetMap` for the
  key types and sym maps, issued on a dedicated second connection and parsed
  from the wire (`XKBproto.h`'s own layouts), gives the widths of the very
  map every injected keystroke resolves against -- live, so a keymap loaded
  straight through `xkbcomp` is honoured too, and with no library beyond the
  X connection this backend already requires. A core index whose level the
  active group does not have is refused by name rather than typed under the
  active group. libxkbcommon remains only as the fallback
  (`xkb.group_level_counts`, compiling the RMLVO in `_XKB_RULES_NAMES`) for
  a server whose XKB map cannot be fetched; where both fail, the core map's
  own layout stands -- correct wherever the active group is four levels
  wide, and reached essentially never now that the server is asked first.
  The side connection matters: `XkbGetMap` needs `XkbUseExtension`, which
  marks the issuing connection XKB-aware, and an XKB-aware connection stops
  receiving the core `MappingNotify` the keysym and width caches rely on to
  follow a mid-session layout switch -- reading `XkbGetState` on the primary
  had silently frozen both caches after the first call this release, which
  is also why the group itself is read from `XQueryPointer`'s state bits, a
  core request. **Measured end to end on GhostBSD 26.1 / Xorg, with
  libxkbcommon forced out to prove the server path carries it alone: `us,de`
  with `us` active refuses `€` on the server's widths where it used to press
  AltGr for it; `us(intl),ru` and a lone `us(intl)` still type `ä`; and a
  mid-session `setxkbmap` still refreshes both caches, the widths following
  the new map.** The wire parse itself was cross-checked against
  libxkbcommon on two operating systems and four layouts: every entry both
  produce agrees, and the parse consumes the reply to the exact byte.

  **A character bound under its Unicode keysym rather than its legacy one was
  refused.** Preferring the legacy keysym (0.35.0's own fix) is right for the
  layouts whose symbol files name it, but offering *only* the legacy form
  refused a character on a map that binds the Unicode form instead --
  `0x0100015b` for `ś` where libxkbcommon answers the legacy `sacute` -- which
  the earlier arithmetic lookup could type. Both spellings are tried now when
  libxkbcommon supplies the legacy one, legacy first, and the one the map
  actually binds is the one pressed; without libxkbcommon only the Unicode
  form is offered, as before.

- **A fourth round on the same pull request, and the first of its findings
  is in the fix from the round before.** Three places, one habit: a rule
  inferred from a measurement that did not reach as far as the rule.

  **X11 typing placed a third keyboard layout by a formula the server does
  not use, and typed the wrong character silently.** The group read added
  earlier in this release generalized the measured two-group flattening
  into an interleaving — group `g` owning `2g`, `2g + 1`, `4 + 2g`, `5 + 2g`
  — and the measurement recorded beside it already refuted that: on
  `us(intl),ru,de` index 4 is **group 1's AltGr** `adiaeresis`, and group
  3's own levels begin at 6. `XkbGetCoreMap` is where the real rule lives,
  and it is not an interleaving: group 1's levels 3+ go to index 4 upward,
  group 2's to `width(group 1) + 2` upward, and every later group is
  appended whole after that — so an index above 3 means nothing without the
  earlier groups' widths, which the flattened list does not carry. With a
  German third layout active, asking for `adiaeresis` therefore found it at
  index 4, called it group 3's unmodified level, pressed the bare keycode
  and produced a German `q`. Only the positions the list fixes are claimed
  now, and an index that cannot be placed is refused by name.
  **Measured live on GhostBSD 26.1 / Xorg with `us(intl),ru,de` and the
  German group active: the old build reports success and the application
  receives `q`, the new one refuses naming group 1 (us) and types nothing.
  Unchanged in the same session: a single-layout `adiaeresis`, the same
  character with the us group active, and a Cyrillic one with ru active.**

  **KWin read a `kdotool` that failed after starting as "no windows".**
  The round before taught the runner to answer `None` for a command that
  never ran, and left the exit status out: a `kdotool` that starts and then
  fails — no script registered, the D-Bus call refused, a handle gone
  between the scan and the question — exits nonzero with its complaint on
  stderr and nothing on stdout, which arrived as the `''` of an empty
  desktop. So the recheck discarded a window the event had just reported,
  in the shape that happens far more often than a five-second timeout. A
  nonzero exit is now a scan that did not run.

  **sway's liveness recheck still carried its own ten-second ceiling.**
  The round before skipped the recheck on a spent budget and declined to
  cap it, on the grounds that no transport there took a per-call timeout;
  the socket one does now, so a `wait_for_window(timeout=0.1)` can no
  longer spend ten seconds inside the check it makes once a title has
  matched. A bound that expires is treated as a scan that could not answer,
  which returns the window rather than dropping it. The `swaymsg` fallback
  refuses to start a subprocess for a caller whose budget is already gone,
  but cannot cap one it does start: its runner is an injection seam that
  takes an argv and nothing else.

- **A third round on the same pull request, in the code the second round
  added.** Both findings are the same mistake in different places: a fix
  made one call site aware of something the gate above it still answered
  the old way.

  **KWin read a `kdotool` scan that never ran as "the window is gone".**
  The runner answered `''` for a command that timed out or could not spawn,
  which is also what a desktop with no windows answers — so the recheck
  parsed an empty handle list out of a failed scan, found the matched
  window listed nowhere, and discarded a match the event had reported.
  Skipping the recheck on a spent budget did not cover it: with any budget
  left the process still went out, and still came back empty. A command
  that did not run now answers `None`, distinct from the empty string, and
  an unverifiable window is returned rather than dropped — which is what
  the docstring already promised and what GNOME's recheck already did.
  **Measured on Plasma 6 Wayland with a stalling `kdotool`: the old build
  waits out its whole budget and answers nothing, the new one answers the
  window.**

  **Two display-wide answers to a per-screen question on X11.** Asking
  `WM_S<n>` about the window's own screen was only one of three reads that
  decide a minimize, and the other two still went to the default root.
  `_NET_SUPPORTING_WM_CHECK`: screen 0 having an EWMH manager made the
  shortcut answer "managed" for a window on screen 1 that had none, so the
  iconify went out as a client message to a root with nobody listening — a
  silent no-op, with the `UnmapWindow` that would have minimized it
  skipped. `_NET_SUPPORTED`: the restore read activation support off screen
  0, so a screen-1 window under a manager advertising `_NET_ACTIVE_WINDOW`
  took the `MapWindow` fallback instead, which is defined to do nothing on
  a window that is still mapped — leaving it minimized with no way back.
  Both reads take the window's screen now, and the advertisement cache is
  keyed by it rather than holding one slot for the display. **Measured on a
  two-screen X server: the old build leaves the screen-1 window visible
  after a minimize and sends no activation on a restore, the new one
  unmaps it and sends exactly one.**

- **A further round on the same pull request, in the code the round before
  it added.** Every `wait_for_window` that learned to recheck a matched
  window against the live list could then overrun the timeout it
  documents: the recheck is a second synchronous call, and it went out
  carrying the backend's own ceiling — five seconds on GNOME, five on
  KWin's `kdotool`, ten on sway's IPC. Skipping it once the budget was
  spent was not enough, because with any budget left at all, however
  little, the full ceiling still applied. GNOME's call is capped at
  whatever is left now; sway's and KWin's are skipped on a spent budget
  the way GNOME's already was; and a recheck that cannot answer in time
  returns the window rather than raising out of a wait documented to
  answer within its timeout. KWin's also stopped reading a title per open
  window to answer a question about handles, which cost a process each.
- **niri's event-stream deadline is applied before every `recv()`**, not
  once per line. One line can take several reads, so a peer sending bytes
  with no newline among them got a fresh full budget per fragment and the
  read stayed open indefinitely under a deadline that had long passed. The
  same generator now also refuses to hand over a line it is already
  holding once the deadline is spent — for sway's `swaymsg` reader too,
  where a backlog read in one chunk otherwise delivered events the
  caller's budget no longer covered.
- **A sway `subscribe` whose deadline had already passed took down the
  subscription already running on that connection.** It sends no SUBSCRIBE
  at all, but it took the "unsubscribed" exit, which clears the flag that
  makes `request` queue the events it reads — and the i3 IPC has no
  unsubscribe, so sway went on sending to a connection that had stopped
  collecting. One `wait_for_window` running out of time silenced the
  previous one's stream.
- **A region covering the whole logical desktop could lose the image's
  last column.** The capture scale is solved as an interval between two
  already-rounded sizes, and the midpoint of that interval can sit a shade
  below the true factor: measured, a 2048x1536 capture of a 546x410
  envelope is an exact 3.75, the midpoint is 3.749084, and the
  whole-envelope rectangle came out 2047 wide — with the clamp behind it
  able only to trim. A region that covers the envelope on an axis now
  reaches the image's edge on that axis, which is true whatever the scale
  turns out to be.
- **X11 asked `WM_S0` about a window on another screen.** Separate X
  screens each have their own root, their own manager and their own
  `WM_S<n>` selection, and `windows()` lists across all of them — so
  `minimize_window` on a window on `:0.1` whose manager owns `WM_S1`
  answered "no manager" and sent the bare `UnmapWindow`, which is a
  *withdraw*: the exact regression that check was added to prevent.
  Validated against a two-screen X server, where the old code answers
  False for the managed screen and the new one True.
- **Nine test files ran a fraction of their own tests when executed
  directly, and a tenth ran none at all.** `unittest.main()` had drifted
  into the middle of each, and Python runs a module top to bottom:
  everything defined below it was never collected — one file ran six of
  its fifty-five. The tenth had no such block to drift, so running it
  printed not a line and exited 0, which reads as a pass to a reader and
  to a script alike. `unittest discover` imports a module instead of
  executing it and collects every class, so CI was always complete and
  only someone running the one file they were working on saw the short
  count — exactly when being told "OK" is load-bearing. `test_style.py`
  pins both rules now. Several tests that did
  run were also passing for the wrong reason, and say so in their own
  docstrings: a GNOME wait that answered from its initial scan rather
  than from the event stream it was testing, a buffered-line test whose
  writer exited (and whose EOF is itself readability), a UTF-8 split test
  whose two bytes arrived in one write, a handshake test whose empty
  stream was also what success looked like, and an assertion raced
  against a server thread.

- **Seven more defects a review of the pull request turned up**, each in
  code this release itself changed. On COSMIC, a quarter-turned output got
  the wrong capture scale: `wl_output.mode` is hardware orientation while
  `xdg_output.logical_size` is transformed, so the two were compared across
  different axes and a 1920x1080 panel at 100% read as 1.78 — the transform
  is parsed now, and a *region* crop on a turned output is refused rather
  than scaled, because placing a rectangle on a rotated buffer needs a
  rotation. The capture envelope's scale was derived from the width and
  checked only against the height, which refused a uniformly scaled output
  whose reported logical size had rounded, and with it every region on that
  desktop. A GNOME `wait_for_window` could return a dialog that had already
  closed. `wait_for_window(timeout=0)` on niri answered None for a window
  that was already open, where every other backend owes exactly one check.
  niri's event-stream acknowledgement ignored the caller's timeout and could
  block for ten seconds. KWin's backlog sweep dropped notifications that
  arrived during the sweep, and now ends at an ordered marker instead. And
  on X11, `minimize_window` took the bare `UnmapWindow` path whenever the
  *EWMH* handshake was missing — which an ICCCM-only manager reads as a
  withdraw — so the screen's `WM_S<n>` selection owner is consulted too.

- **X11 focus and listing could disagree about which window is which.**
  Without `_NET_CLIENT_LIST_STACKING` to climb by, the focus lookup stopped
  at the child of the root, which under a reparenting manager is the
  decoration frame, while `windows()` reports the `WM_STATE` client inside
  it. The two identities could then never compare equal, so
  `wait_window_focus` answered False about a window that plainly held focus
  — the defect that lookup exists to prevent, on the one path that has no
  client list. Both now apply the same client-selection rule.

- **A timed-out sway request's reply could be handed to the retry that
  followed it.** One connection carries replies and events together, so
  `request()` matches the frame type — and a frame of the *same* type is
  exactly what a timed-out request leaves behind. A `get_tree()` that gave
  up on its deadline and was retried therefore answered with the window list
  from before the timeout: a silently stale answer, which is worse than the
  timeout it followed. Abandoned replies are now counted per message type
  and discarded before one is believed. The companion case cannot be fixed
  by counting: a read that gives up after consuming *part* of a frame leaves
  the byte stream itself out of step, so that connection records why and
  refuses by name instead of failing later with "bad IPC magic" on an
  unrelated call, which described neither the cause nor the fix. Both halves
  measured against live headless sway 1.12 through a relay that holds the
  compositor's replies back past the deadline — a local socket answers too
  fast to starve otherwise. With the fix a retry across a changed tree
  returns the new window list and without it returns the old one; and a
  reply cut ten bytes into its fourteen-byte header leaves the connection
  refusing by name. That cut is also what showed the first version of the
  guard watched only the body: the same loss in a header desynchronises
  just as completely, so the check now lives in the one place both reads go
  through.

- **X11 typing resolved against keyboard group 1 whatever group was
  actually active, so a layout switch made it type the wrong character
  silently.** A group switch emits `XkbStateNotify` and leaves the keymap
  alone, so nothing this backend watched could see it: `MappingNotify` never
  fires and the flattened core map is unchanged. With `us,ru` configured and
  ru made active, `type_text("q")` found keysym 0x71 at core index 0, asked
  for no modifiers, pressed that keycode — and the application received the
  Cyrillic **й**, because the server resolves in the active group and index
  0 belongs to group 1. A silently wrong character is the one outcome this
  path promises to avoid, and it had been doing it since before 0.34.0.
  The active group is now read from the server with `XkbGetState` — declared
  against `Xlib.protocol.rq`, since python-xlib 0.33 ships no XKB extension
  module — **once per public call**, not once per character: a round trip
  costs 186 us against the ~230 us a whole character otherwise takes, so
  reading it per character doubled the cost of typing (measured on FreeBSD
  15.1: 220 characters in 50.6 ms with no read, 100.3 ms with one each).
  Pinned per call it is 4.9 ms over the same string, inside the noise of a
  single round trip. Once per call is also the right unit: the group that
  matters is the one in force when the caller asked, and nothing resolved a
  layout switch mid-string before this existed either. Only what the
  flattened map actually pins down is claimed: group 1's four measured
  positions, and group 2's base pair at index 2 and 3. Where a level lands
  above those depends on how wide the *earlier* groups are, and the core
  list does not carry that — so a third or fourth group is refused by name
  rather than placed by a formula. **Two behaviours change where a second
  layout is active**: a character belonging to an inactive group is refused
  by name instead of typed wrongly, and a character in the *active* second
  group now types correctly where it used to be refused outright.
  Every way the question fails — no XKEYBOARD, no `rq`, a refused request —
  answers group 1, which is the previous behaviour rather than a new guess.
  Measured live on FreeBSD 15.1 / Xorg with `grp:alt_shift_toggle`: the
  group read goes 0 to 1 on the toggle, `type_text("q")` then refuses naming
  group 1 (us), and `type_text("й")` puts `й` in the field. Worth knowing
  for anything that switches layout mid-run: on that desktop the group reset
  when focus moved to a newly opened window.

- **`screens()` described a fractionally-scaled COSMIC output wrongly, and
  every crop derived from it with it.** `wl_output.scale` is an integer by
  protocol, so an output at an actual 150% reported **2** — the ceiling, not
  1.5 — and dividing the mode by it answered 640x400 for a logical space
  that was really 853x533, out by the 1.333 ratio between the two. The
  compositor said so independently in the same breath: a window on that
  desktop reported itself 852 units wide at x=1, a width a 640-wide screen
  cannot hold. This client now binds `zxdg_output_manager_v1` and reads
  `xdg_output.logical_size`, which is the compositor's own answer in the
  space windows are laid out in, is exact at any scale, and needs no
  permission; `Screen.scale` is derived from the ratio the mode and that
  size actually stand in, so it reports 1.5 where the integer field could
  only say 2, and the documented invariant that `width * scale` recovers
  the physical size still holds. A compositor advertising no such manager
  falls back to the old division, which is exact at an integer scale and is
  what every release before this did. **The region crop goes through the
  same ratio**, which the first cut of this fix missed: the containment
  check moved to true logical units while the crop still multiplied by the
  integer, so a 100x80 region at 150% was cut as 200x160 where the buffer
  rectangle it names is 151x121, and a region reaching the logical right
  edge scaled past the buffer and raised instead. Covered outward and
  clamped now, matching `capture._scale_region` so both crop paths answer
  alike. Measured live on Pop!_OS 24.04 with
  the output put to an actual 150% by `cosmic-randr`: `wl_output.scale`
  reads 2, `xdg_output` reports 853x533, and `screens()` answers 853x533 at
  scale 1.5006 where neutralizing the new path returns 640x400 at scale 2.
  A COSMIC Terminal on the same desktop reported a geometry whose right
  edge is 710 logical units — inside the corrected screen, and outside the
  old one.

- **A region or window screenshot cropped the wrong rectangle on a scaled
  output.** Three paths mixed the two spaces. On COSMIC, `wl_output.geometry`
  positions outputs logically while `wl_output.mode` reports physical pixels,
  and the containment test compared a logical region against a physical width
  while the crop cut logical offsets out of a physical buffer — at scale 2
  accepting regions a full logical screen width past the output's real edge
  and returning the pixels of a rectangle half the size asked for, under a
  success exit. The screenshot-portal and command-line tool paths cropped a
  logical region out of a device-pixel image for the same reason, and
  `fit_region` could not catch it because a logical rectangle always fits
  inside the larger image. All three are computed logically now and
  converted once, at the crop — COSMIC from the output's own scale, the
  other two from a logical envelope they have to be told, whose limits are
  below; a region that straddles a seam between differently-scaled outputs
  is refused rather than cropped from one of them, and a layout no single
  scale reconciles is refused by name instead of guessed at. A logical
  region on a scaled output therefore comes back physically larger than it
  was asked for — every pixel the buffer holds for that rectangle, which is
  the honest answer rather than a resample, and `screenshot()` and the
  COSMIC backend's own `capture` both say so. Scale-1 sessions behave
  exactly as before. Measured live: KDE at 150%, where the logical envelope
  comes from `screens()` and four regions cropped with no pixel differing
  from a hand-computed device rectangle; and COSMIC at 200%, where a 100x80
  logical region returns 200x160 with every sampled pixel matching the full
  buffer, and a region past the logical edge is refused where it used to
  return the middle of the screen. Two limits stated rather than implied.
  COSMIC's own scale came from `wl_output.scale`, which the protocol defines
  as an integer — so a *fractional* scale was described wrongly, by the
  ratio between the real value and the integer the field rounds it to. That
  is **fixed below** by binding `zxdg_output_manager_v1`; the gap and its
  size are left on record here because the capture figures above were taken
  at 200%, where the integer is exact either way. 200% is exact, and is
  where those figures were taken. The portal and tool paths derive a
  fractional scale happily
  enough, from the image against a logical envelope — but they need
  something able to report that envelope, which is Mutter's own
  DisplayConfig or, through the composite, a `screens()` reporting exactly
  **one** output. `Screen` carries a size and no origin, so two of them
  cannot be added into a bounding box without inventing a layout; a
  multi-output session with no Mutter therefore reports no envelope at all,
  and there a scaled crop still behaves as it did. That is the honest gap in
  this fix, and what a Linux `desktop_region()` would close.

- **An out-of-bounds region came back as a plausible smaller image, through
  `import`.** ImageMagick's own rectangle flag checks no bounds: `import
  -window root -crop WxH+X+Y` answers a rectangle hanging over an edge with
  a silently smaller image on a zero exit, and one wholly outside with a 1x1
  and a warning — the outcome the shared fit exists to refuse, and the one
  path that never reached it, since the flag did the cropping before
  anything could check it. A region on an `import` session is served by a
  whole-screen capture and a crop now, the way gnome-screenshot's and
  spectacle's already were, so the fit runs in front of it. Independent of
  any scaling: this was wrong at scale 1 too. `crops_regions` therefore
  answers True for `import`, and a region there costs a full screenshot plus
  a crop. grim stays on its own flag — its `-g` is served by the
  compositor, which refuses what it cannot give rather than resizing the
  answer.

- **niri's `window_events` no longer opens with one `"new"` per window
  already on screen.** The opening snapshot its stream sends is read for
  `wait_for_window`'s benefit, but reporting it as events made niri the
  one backend whose subscription announced what was there before it
  started listening — so an ordinary "a window opened, do X" consumer
  fired once per open window on that compositor alone. Checked against all
  six backends that serve WINDOW_EVENTS: sway has no initial state, KWin
  discards its pre-iteration queue, COSMIC delivers only what is
  dispatched from the call onward, GNOME is signal-driven, and Windows
  seeds its known set from `windows()` before the first event for exactly
  this reason. Unit-verified only: the niri box was powered off when this
  landed.

- **A quarter-turned Hyprland output reported the axes it does not
  occupy.** `hyprctl` publishes `width`/`height` as the unrotated panel mode
  with a `transform` beside them, and only the sizes were read — so a
  portrait display answered landscape, and a caller clamping a click to the
  screen had rows out of reach and columns that are not there. Measured on
  Omarchy, VGA-1 1920x1080 at scale 1 turned 90 degrees: `hyprctl` still
  answered 1920x1080 with `transform=1` while a maximized window on that
  desktop measured 1056x1870. The odd transforms swap now, and the A/B on
  the turned output answers 1080x1920 with the fix and 1920x1080 without
  it. This is the opposite of KScreen, whose size arrives already rotated
  and must *not* be swapped — a development build of this release swapped
  it and reported a portrait KDE display as landscape until that was
  measured. Two compositor APIs, two answers, and neither inferable from
  the other.

- **`screens()` reported physical pixels on backends whose own coordinates
  are logical.** `Screen.width`/`height` promise the unit the backend's
  `geometry()` and `move_window()` work in; COSMIC answered the raw mode
  size, and so did the Hyprland and kscreen readers, while sway, niri and
  the GNOME Shell extension already answered logically. On a 200% display
  that described a screen twice as large as any window coordinate could
  reach, so a caller right-aligning a window by subtracting from
  `screens()[0].width` was off by a factor of two on one group of
  compositors and correct on the other. `scale` is unchanged, so the
  physical size stays recoverable — within a pixel at a fractional scale,
  where the logical size is rounded rather than exact.

- **A window-event subscription could replay history as news, and hand back
  a window that had already closed.** On COSMIC every public read drives the
  protocol dispatch loop and each one appended to the event queue, so a
  session that never subscribed grew that queue for its whole life; on KWin
  the script's notifications accumulated on the context from construction
  onward. Either way the first `wait_for_window` after a stretch of activity
  drained the whole backlog and could match a long-gone window's "new"
  against its stored title — returning a handle whose every subsequent use
  raised `WindowNotFound`, and on KWin with the title the window had at the
  time rather than now. On both, a subscription now delivers only what
  happens from its own start: KWin discards the backlog as the subscription
  opens, and COSMIC queues nothing at all while nobody is subscribed. On
  COSMIC a "new" or "title" for a window already closed is skipped too —
  one dispatch round can drain an open and a close together — while the
  "close" still flows.

- **`wait_for_window` could miss a window that opened while it was looking.**
  Every backend checked the existing windows *before* its subscription
  existed, so a window created in that gap fired its creation with nobody
  listening and was then seeded as something already open — never reported
  as new. Measured at the backend entry point on Windows, the wait then
  burned its whole timeout with the window on screen; through `Session`,
  whose `_in_event_slices` re-subscribes each slice, the same miss costs
  one slice rather than the full timeout (0.05s against 1.06s, measured),
  which is why this survived as long as it did.
  On Windows the event machinery already ordered hook-before-seed for
  exactly this reason, and this entry point defeated it from outside. The
  subscription is now established first on Windows, sway, COSMIC, GNOME and
  KWin; niri instead reads the opening snapshot its event stream already
  sends and had been discarding, which is now `wait_for_window`'s source
  for the windows already open — one source at one instant, where a scan
  beside a subscription is two. `window_events` does not report it:
  "already open" is not a window event, and every other backend suppresses
  pre-existing windows. On COSMIC the two changes are coupled and
  were measured that way: the ungated queue above *masked* this race, since
  nothing was ever lost from a queue that had been filling since the
  connection opened — so fixing the queue alone would have introduced the
  miss, and the ordering is what prevents it. Measured on COSMIC at 200%
  with the queue gated and the ordering left alone, a window opening during
  the scan was lost for the whole timeout. The public `window_events` stays
  a lazy generator on every backend — the eager half is private, and belongs
  to the one method that scans — which a conformance test now pins across
  the six backends that implement it.

- **`element_at` answered the widget behind an open menu, on macOS.** The
  front-most window at a point was read from a list filtered to ordinary
  windows, which menus, the Dock and Control Center are not — so with a menu
  drawn over a *different* application's window, that other application was
  asked and answered its own covered widget. This is the macOS twin of the
  X11 popup fix in 0.33.0, reached through a second process rather than a
  second native window. The owning surface is now found by walking the
  on-screen list front to back, unfiltered. A surface that covers the point
  but owns no element there is walked past rather than committed to: the Dock
  publishes no accessible windows at all and can cover the whole screen, so
  committing to the topmost surface would have answered nothing, desktop-wide.
  Not measured live over a real open menu, and this is the entry in this
  release where that matters most: it is reasoned from the layer numbers,
  owner pids and empty Dock AX tree this project had already measured, and
  pinned against a fake shaped like them. The X11 twin is the measured one.

- **The macOS element search asked background applications first.** The pid
  list behind `_applications` was read from the all-windows enumeration
  alone, which is the one list this backend had already measured as *not*
  front to back — Terminal's window sat behind four TextEdit windows there
  while the desktop showed it in front. `Desktop.children` promises
  front-most first and the breadth-first search depends on it, so that
  tie-break ran backwards: where two applications both matched a search, the
  background one's shallow element could win. The on-screen list leads now,
  and the all-windows list contributes only the processes it adds — the
  minimized and closed-window applications it is asked for in the first
  place. A `find_element` that matched in exactly one application answers
  the same as before.

- **A held modifier was missing from every mouse event this package posted,
  on macOS.** CGEvent carries modifier state per event, which is why key
  events are stamped with the held flags — and mouse, drag and scroll events
  were not, so a shift-click or a cmd-click likely arrived as a plain one.
  Every posted event carries the flags now, which closes a gap in the
  module's own stated invariant. It does **not** fix an observable defect,
  and the measurement that settles that is worth stating rather than
  leaving implied: on macOS 26.7 a shift-click range-select and a cmd-click
  multi-select in Finder's list view select exactly the same rows with the
  stamp and without it, read back through `AXSelectedRows`; a listening
  `CGEventTap` sees byte-identical flags either way; and stamping the flag
  with no modifier key posted at all range-selects on its own. The window
  server merges the held state regardless, so either mechanism suffices.
  Kept because the per-event model is what CGEvent documents and what this
  module's key path already relies on — not because anything was broken.

- **Moving a window to the origin could report it as gone, on X11.** EWMH
  carries signed coordinates, but python-xlib packs a format-32 client
  message through an unsigned array, so a negative value raised
  `OverflowError` inside the wrapper that reads a failure as
  `WindowNotFound` — "window is gone" for a window on screen the whole time,
  with nothing sent. `move_window(w, 0, 0)` was enough to trigger it on any
  GTK window with client-drawn shadows, where the frame-extents correction
  takes the coordinate negative first.

- **Typing could not reach the characters of any non-Latin-1 layout, on
  X11.** Every codepoint above U+00FF was resolved to its Unicode keysym,
  but layouts bind the legacy names — Polish `ś` is `sacute`, Russian `ф` is
  `Cyrillic_ef` — and the lookup is an exact match, so `type_text` refused
  characters the server had a key for. Resolved through libxkbcommon now,
  with the old arithmetic as the fallback where the library is absent.

- **Typing picked the wrong character on a multi-layout X11 keymap.** With
  two groups configured, the core protocol's flattened per-keycode list puts
  the second *language* at indices 2 and 3 and the first group's AltGr
  levels at 4 and 5 — so a keysym found at index 4 fell through to level 0
  and typed the bare key: measured, `type_text("ä")` on `us(intl),ru` typed
  `q`. Levels are now mapped to the group they belong to, and a character
  that lives only in a group that is not active is refused by name rather
  than mistyped. (Fixing the legacy-keysym lookup above *alone* would have
  introduced a second mistype here, which is what this refusal prevents.)

- **Typing refused a character the active X11 layout can type, when the
  same keysym also sat in an inactive keyboard group.** python-xlib offers
  the lowest-index keycode for a keysym, and a second group's indices sort
  below the active group's AltGr pair — so on `us(intl),de` the `ä` was
  resolved to the German group-2 key, found unreachable, and refused by
  name, while AltGr+q types it perfectly in the active group. Every
  candidate keycode is considered now, and every position within each one,
  with the refusal standing only where no position is reachable and naming
  the best diagnosis of the ones it found. Measured live on Mint under
  Cinnamon, where the library offered keycode 48 at index 2 while keycode
  24 carried the same keysym at the reachable index 4: before, a typed
  refusal and an empty entry; after, the fixture logged
  `ISO_Level3_Shift` and then the `ä`.

- **A minimized window won the hit test, on X11, and `is_window_viewable`
  called it visible.** Minimized windows stay listed by design, so a caller
  can still restore them, and they keep answering their last geometry — so
  `window_at` named an invisible window where a click would have reached the
  one behind it, and `is_window_viewable` answered True for a window the
  user had just minimized. Both now go through one predicate, and it reads
  `WM_STATE == IconicState` and `_NET_WM_STATE_HIDDEN` *alongside* map
  state, any one of which hides a window. Map state alone was not enough
  and the measurement says why: a compositing manager need not unmap to
  iconify, and Muffin — Mutter's fork, measured live on Mint — does not.
  Mutter itself is inferred from that shared lineage rather than measured
  separately, so on Cinnamon and, on that reading, GNOME, the largest X11
  desktops, a map-state check never changes its answer. It was
  measured inert there, with the A/B sides byte-identical and the original
  bug still live, where a reparenting manager that does unmap (metacity,
  measured) had been served correctly by map state all along.

- **A search scope that had gone was reported as a backend that cannot
  search, on Windows.** `UIA_E_ELEMENTNOTAVAILABLE` from a `FindAll` on a
  closed container was classified as `CapabilityUnsupported`, which the
  polling loop does not guard — so a `wait_until_gone(..., within=dialog)`
  would have raised it at the moment the dialog closed, which is the
  ordinary way that wait ends. A scope that has gone contains nothing now,
  the rule already applied to a single element vanishing mid-walk, and the
  classification is specific to that HRESULT: a genuine `E_FAIL` still
  refuses. Honest about the reach: measured on Windows 10 19045 the crash
  is *latent* rather than observed — a Win32 `#32770` dialog, a WPF window
  and a UWP frame all answer `S_OK` with an empty or NULL array on a dead
  container, whether closed gracefully or terminated, and the NULL is
  already absorbed further in. The HRESULT is what UIA documents for the
  case, and the branch is verified by injecting it.

- **A failed window enumeration looked like an empty desktop, on Windows.**
  `EnumWindows`' return value was discarded, so a failure during a
  secure-desktop transition or logoff answered an empty list — which also
  emptied the event subscription's seed and `wait_for_window`'s scan.
  `screens()` one page up had already refused exactly this conflation.

- **A packaged-application launch raised an exception no caller could
  catch, on Windows.** `ActivateApplication`'s failure arrives as comtypes'
  `COMError`, whose base is `Exception`, so the `except OSError` written to
  turn it into the documented error could never fire, and the raw COM
  failure escaped without the HRESULT context the docstring promised.

- **A hit test after `close()` answered "nothing there" instead of
  refusing, on Windows.** The typed refusal `close()` documents was raised
  inside the same `try` that absorbs the element-vanished race, so a closed
  backend reported an empty point where every search correctly raised. A
  `Current*` property bound as a method was also called outside its guard,
  which could put a raw `COMError` through an element read that documents a
  default.

- **A key the device never declared was silently dropped, on uinput.** The
  virtual device declares one range of key codes and the name resolver
  accepted any, so `press_key("F13")`, `"Break"`, `"Cancel"` and `"Help"`
  reached the kernel as codes it ignores — nothing typed, nothing raised.
  They are refused by name now. `"Menu"` was the same shape rather than a
  second one: it derived the kernel's remote-control "show menu" key,
  `KEY_MENU` (139), which is outside that declared range too — so it was
  dropped like the rest rather than misdirected to another key. The physical
  context-menu key beside the right Ctrl is `KEY_COMPOSE`, which
  `send_keys("{MNU}")` has always reached by code and which `press_key`
  resolves `"Menu"` to now: one spelling that silently did nothing, pressing
  the key its name describes. Only `uinput` was affected — `x11` resolves
  `XK_Menu`, `win32` maps it to `VK_APPS`, and the portal names it as a
  keysym.

- **One busy answer poisoned an element for good, on macOS.** This backend
  classifies two error codes as worth asking again, but the attribute cache
  latched every failure as permanently unsupported — so an element read while
  its application was mid-handler kept answering the empty default for its
  whole life, and a single failed action read cost it its `AXPress` route and
  fell back to clicking by pointer. `visible` had the same shape: a geometry
  read the application refused and one that genuinely publishes no rectangle
  were the same empty answer, and both reported hidden, where `base.py`
  promises the undecidable read answers True.

- **A wedged application could make a scoped `element_at` answer "nothing
  there".** The pid read folded a call timeout into an empty answer, after
  which the application was skipped as simply not the one asked for — against
  this module's stated invariant that a timeout never makes a wedged
  application look healthy. Every other reader of that same call already
  re-raised it.

- **`choose()` on an editable combo box asked for a role spelling this
  package itself does not use.** The entry child was matched against the
  raw at-spi2 role string `text`, where every other search in that module
  goes through the matcher carrying the editable-field shim — the very shim
  that makes such a field answer `entry` from `Element.role`. So a node
  pyguitest calls an entry was tested against `Role.TEXT`, and wherever the
  raw spelling is not `text` the match failed and fell through to a
  `combovalue` path that has nothing to click on Qt, leaking dogtail's own
  `ActionNotSupported` — not a `PyGUITestError` at all. Measured on
  at-spi2-core 2.62.2 with Qt 6.12, GTK 3.24 and GTK 4.24, the raw role is
  `text` for all of them and nothing on that desktop publishes raw `entry`.
  So on the desktops measured this is not only a spelling fix, and the
  difference is worth stating: asking the matcher also *narrows* the match
  to raw `text` plus the EDITABLE state and not MULTI_LINE, which is
  exactly the set `Element.role` calls an entry — so a `text` child that
  publishes no EDITABLE state is no longer written into, and falls through
  to `combovalue` as a non-editable box always did. A real `QLineEdit` or
  `GtkEntry` publishes EDITABLE, which is why the narrowing costs nothing
  measured, and it is what makes `choose` agree with the role this package
  reports for the same node. Separately, one unmappable role would have
  switched off open-popup
  detection altogether, since the overlay query asks for three roles
  together and declined the whole set if any one was missing from the
  installed typelib.

- **`is_window_viewable` answered False for the focused window, on niri.**
  The probe for "is niri populating tile positions on this workspace at all"
  counted every window on it, and measured on niri 26.04 a *floating* window
  always carries a `tile_pos_in_workspace_view` while a tiled one never
  does — so one floating dialog anywhere on the workspace proved the field
  was in use and sent every tiled window on it down the scrolled-away
  branch. A fresh KaOS login is exactly that shape, its wallet dialog
  floating on workspace 1, where the window `active_window()` named as
  focused read as not viewable, which a focused window can never be. The
  probe asks tiled windows only now — the population the field is null for.
  Scored against a pixel oracle (five tiled windows across a 1280x800
  logical output, scrolled to each extreme, judged by counting each window's
  own color in a compositor screenshot) this reads 6 of 10 arrangements
  correctly where counting floating windows read 4, and those 4 were right
  only as a side effect of calling every on-screen tiled window hidden.
  What **True** means there is now stated rather than implied: on niri 26.04
  no tiled window reports a position in any arrangement, so the
  tiled-sibling branch cannot fire at all and True means "not known to be
  hidden" — False is only ever returned on evidence. `geometry()` refuses
  outright for the same null, so "viewable True, geometry refused" is the
  ordinary answer for a tiled niri window rather than a contradiction.

- **Write operations answered inconsistently across compositors.** A stale
  handle on niri was reported as a success, where sway, Hyprland, COSMIC and
  GNOME all raise `WindowNotFound` — and measured on niri 26.04 the success
  is universal: `FocusWindow`, `CloseWindow`, `SetWindowWidth` and
  `SetWindowHeight`, every action this backend sends, all answer `Handled`
  for a window id niri has never had, so a close of a window that was
  already gone read as a close. (`MoveWindowToFloating` answers the same way
  and is in the measurement, though nothing here sends it.) That is the
  outcome sway's own code calls the one a
  caller cannot afford to misread; the handle is checked against the live
  list now. A refusal niri *does* report, and one on sway's command-line
  fallback transport, each arrived as a bare `OSError` rather than a
  `PyGUITestError`, and are typed too — an unrecognized refusal staying a
  generic `PyGUITestError` rather than being misread as a stale handle.

- **An X11 session could identify itself as whichever desktop the user had
  open elsewhere.** 0.34.0's bus probe runs where the desktop-name variables
  name nothing, but the user session bus is per-user rather than
  per-session — so a second login owning `org.gnome.Shell`, from a fast user
  switch or another tty, made an Xfce or MATE X11 session detect as Mutter
  and compose backends belonging to someone else's session. The probe is
  gated on Wayland evidence now. It also runs for a session that declares
  itself Wayland without exporting a socket name, which previously landed on
  "no compositor" while claiming to have one.

- **`desktop_region()` was refused on every Linux composite.** It is the one
  operation whose base-class implementation is a documented answer rather
  than a refusal, and the composite demanded an override — so a call that
  returns nothing on any single backend raised on a composed session,
  blaming a member for lacking a method it legitimately inherits.

- **Closing a session could leak the rest of its backends.** The composite
  closed members in order and stopped at the first one that raised, leaving
  later members — including an open `/dev/uinput` device and a live X
  connection — attached for the life of the process. The same shape in
  composition's own failure cleanup additionally replaced the real
  `BackendUnavailable` with whatever the cleanup raised.

- **The portal paste served the wrong thing, or nothing, in three ways.**
  A payload larger than the pipe buffer failed outright, because the write
  assumed a blocking descriptor where this module's own reader had measured
  the portal's as non-blocking; a restore token passed without a persistence
  mode was spent for nothing, losing a standing grant that the next run then
  re-prompted for, which python-libei guards against by name; and the
  service teardown could quit a main loop before it started running, losing
  the quit and leaking a thread and a context per cycle.

- **A portal response arriving in the same iteration as its timeout was
  discarded.** GLib dispatches every ready source of an iteration, so a user
  who clicked Allow right at the deadline had their answer recorded and then
  thrown away as a timeout, with the session negotiation torn down.

- **Keystrokes in the C1 range typed nothing, silently.** The Latin-1
  fallback returned the codepoint as the keysym across 0x7F–0x9F, where the
  two are not equal and the result names no key on any keymap — the same
  failure the control-keysym table was added to fix for the newline.

- **The portal transport refused most of the portable key vocabulary, and
  that broke `send_keys` on the Wayland path it is recommended for.** Its
  name table held 47 entries and resolved single characters, so `=` worked
  and `equal` did not — and with it the whole keypad, every punctuation
  keysym, and `F13`–`F24`. `send_keys` made it worse than `press_key`
  alone: that call asks the shared table for a character's key *name* and
  presses that, so `^(-)`, `{.}` and `%(=)` each raised `ValueError` on the
  portal while working on X11, Windows and macOS. The table is now 139
  names, derived where a rule exists rather than hand-listed — punctuation
  from the character it names, `F1`–`F35` and `KP_0`–`KP_9` from their
  first keysym — and bounded where derivation would invent: `F36` still
  refuses, because one past `F35` is `Shift_L`. Every entry is now checked
  against python-xlib's own table by a test, which is what makes the
  module's hand-verified-once claim executable; writing it turned up that a
  bare `from Xlib import XK` reports `ISO_Left_Tab` as `NoSymbol`, since
  python-xlib auto-loads only two keysym groups, so the comparison goes
  through the same loader the X11 backend uses. No existing value changed
  and no single-character name was added, so `type_text` is untouched.
  Measured after the fix, across the 119 names the recorder can emit: the
  portal and Windows refuse none, uinput refuses fourteen (`F13`–`F24`,
  `Cancel`, `Help` — codes outside the range its virtual device declares)
  and macOS twelve, which are keys a Mac keyboard does not have.

- **Discarding the pre-call event backlog could wedge, on KDE.** The loop
  that clears what arrived before a `window_events`/`wait_for_window` call
  ran while the context reported anything ready, and that context may be
  one the application also drives — so a foreign source re-arming itself
  immediately could hold it there indefinitely, inside the first read.
  Bounded now, like every sibling loop in that file.

- **A niri `wait_for_window` that matched in the opening snapshot left its
  subscription to garbage collection** rather than releasing the socket or
  the `niri msg event-stream` subprocess it had opened — the pattern its
  three sibling backends were moved off in this same release.

- **One window closing mid-enumeration killed the whole listing, on KWin.**
  The per-window title read was unguarded while the application-id read
  beside it absorbed exactly that failure, so `windows()` — and the hit test
  built on it — failed wholesale instead of letting one window go untitled.

- **Nothing verified that the KWin script had actually run.** Starting it
  successfully is not the same as its running without throwing, so an API
  rename in a future Plasma would leave `WINDOW_EVENTS` advertised and
  permanently silent, with every wait burning its full timeout and no
  diagnostic. The script now reports itself alive and the loader refuses
  with a version-drift message when it does not. Construction therefore
  waits up to two seconds for that hello, and a KWin whose scripting is
  broken loses `WINDOW_EVENTS` at `connect()` instead of at every wait.

- **A GNOME window-event wait could hear nothing at all, under a caller's
  own GLib context.** Gio fixes which `MainContext` a signal subscription
  dispatches on at subscribe time, and this backend ran its loop and its
  timeout on the *global default* one — so a caller who had pushed a
  thread-default context (this package pushes one around every asynchronous
  AT-SPI action, and `portalrequest` does the same) got a loop that
  dispatched none of these signals: a bounded wait returned no events and an
  unbounded one never returned. Both the loop and the deadline source are
  attached to the context the subscription actually dispatches on now, which
  is the fix `kwinevents` already carried. **Latent, not observed**: the
  pushes inside this package are scoped to the call that makes them, so
  reaching it takes a caller holding a context of their own across the
  wait.

- **A raw library exception could escape the input-capture API, and a
  failed release skipped the disable.** Only the activation wait wrapped
  its errors, though the module states that a raw exception from the
  underlying library is not part of this API — so a compositor closing the
  session surfaced a type callers were told they need not catch.

- **Smaller contract breaks.** `assert_focused`'s failure message dropped a
  filter that was falsy, so `assert_focused(name="")` reported "expected
  focus on any element" — the truthiness defect `_locator_text` was
  corrected for in 0.30.0. The accessible-tree root raised `TypeError` for a
  click route rather than the typed refusal every other call on it gives,
  because its refusals omitted the parameter the element protocol declares.
  A destroyed window leaked a raw Xlib error out of the cursor-shape read,
  the one window-taking method without the typed-error discipline the others
  share. A collected X protocol error was still printed to stderr, because
  the per-request handler returned a falsy value and python-xlib reads that
  as unhandled. And the fallback window walk listed every mapped child as a
  toplevel, so one application window with a scrollbar listed twice and the
  child won the hit test over its own parent.

- **A minimize was a withdraw rather than an iconify, on X11.** Unmapping a
  managed window is the ICCCM request to withdraw it, so a "minimized"
  window dropped off the client list, the taskbar and `windows()` entirely —
  leaving nothing able to restore it, against the listing rule that exists
  so a caller still can. Measured on Muffin by hashing the panel strip:
  withdrawn, it hashes byte-identical to a desktop where the window never
  existed. Under a window manager it now sends the ICCCM iconify request,
  and the restore sends EWMH `_NET_ACTIVE_WINDOW` rather than mapping the
  window — because a manager that iconifies *without* unmapping, which is
  what Mutter and Muffin do, leaves `MapWindow` a protocol no-op on a
  window that is already mapped, so no request ever reaches it. Iconifying
  alone would therefore have traded one defect for another: listed but
  unrestorable, where before it was restorable but unlisted. The restore
  refuses by name where the manager does not advertise that hint, the same
  rule the other EWMH operations follow; with no manager at all, the
  unmap/map pair stands unchanged.

- **A sway `wait_for_window` could return a window that had already
  closed.** A window that opened and closed between the subscribe and the
  scan is in neither answer, and its `new` is then the first event the
  stream hands over — so the call returned a `Window` whose very next use
  failed. Measured on live headless sway 1.12: the wait answered
  `Window('ProbeA2', app_id='foot')` in 0.1s and `geometry()` on it raised
  `WindowNotFound`. A queued match is now checked against the window list
  before it is returned, and the wait continues within its original
  deadline — re-measured on the same session as `None` after the full
  timeout for a window that closed, and the real window with valid
  geometry for one that opened in the same gap and stayed. Two existing
  tests for this method were vacuous in their own fixture's terms — their
  tree never gained the window they said had appeared, which describes a
  window that opened and closed again — and now model what sway does.

- **A sway request on a connection carrying a subscription inherited the
  subscription's read timeout.** The event generator recomputes a timeout
  before each read and is then suspended at a yield with it still in
  force, so a request made at the end of a bounded subscription raised
  `TimeoutError` against a compositor that had answered perfectly well,
  and on an unbounded subscription blocked forever — the exact gap the
  default timeout exists to close. Requests set their own timeout now.

- **Closing a sway event stream left the transport's payload stream
  open.** The `swaymsg -t subscribe` child and the socket's streaming mode
  were left to reference-counting finalization, which the code that primes
  them says in its own docstring it does not rely on. Abandoning a
  subscription whose socket had already been closed also printed
  `Exception ignored while closing generator`, because the generator's
  cleanup restored a timeout on a closed descriptor — which is the
  ordinary release order, since the subscription socket is closed first.

- **A spawned `swaymsg` was treated as a registered subscription.**
  Registration happens when the child connects, after `Popen` returns, and
  `swaymsg -t subscribe -m '["window"]'` prints nothing on success — so
  there was no acknowledgement to wait for. It now subscribes to `tick`
  alongside the caller's events and consumes the registration tick, which
  measured on live sway 1.12 arrives in 0.9ms where the window-only
  subscription stayed silent for the full 1.5s probe.

- **A key released after a layout switch stayed down, on X11.** The
  consequence of the refresh below, and found by review rather than by use:
  `press_key` and `release_key` each resolved the name independently, so
  once the connection could notice a `MappingNotify`, a release could be
  sent to the keycode the keysym had *moved to* and leave the one actually
  pressed held down. `send_keys` builds every chord out of these pairs, so
  the key left down would routinely be a modifier — a stuck Control on the
  caller's own desktop that nothing later would clear. Measured live on
  Mint: press `z` under `us` (keycode 52), switch to `de` where `z` is
  keycode 29, release — and the server's own keymap vector still reported
  52 down. The press's keycode is recorded and used for its release now,
  which the same probe reports as not down; a new press after the switch
  still resolves to the new keycode, and a release with no recorded press
  still resolves by name, since a caller clearing up has nothing better to
  go on.

- **A stale keymap could type the wrong characters, on X11.** python-xlib
  builds its keysym-to-keycode cache when the connection opens and expects
  clients to refresh it on a mapping change, which nothing did — so after a
  mid-session layout switch the backend pressed the old layout's keycodes:
  measured, `type_text("z")` typed `y` after `setxkbmap de`. The cache is
  refreshed from the server's own notification now, measured at 0.001 ms
  against the 0.016 ms `_resolve_char` costs around it — a twentieth of the
  resolve it protects, and invisible against typing that runs at 33 us a
  character.

- **A Windows `wait(timeout=...)` could ask the kernel for one millisecond
  more than the caller gave it.** The deadline was computed as
  `monotonic() + timeout`, and `(now + 5.0) - now` exceeds `5.0` by one ulp
  of `now` whenever the sum crosses a binade boundary and rounds up — which
  the deliberate round-up to whole milliseconds then inflated into a full
  extra millisecond. Whether that happened depended on the host's clock
  magnitude, so the suite's own `[0, 5000]` pin passed or failed by lottery;
  a `windows-latest` runner drew the losing float and measured `[0, 5001]`.
  The slice is now computed from the elapsed time,
  `timeout - (now - start)`, which two reads on the same coarse-clock tick
  subtract to exactly zero, so the wait never exceeds the timeout asked for
  on any host — pinned by a regression test whose clock value provably
  inflated under the old arithmetic.

### Changed

- **`Screen.width` and `Screen.height` are documented as the unit the
  backend's own `geometry()` works in**, rather than as physical pixels
  outright: physical pixels still, on Windows, macOS and X11, and the
  compositor's logical layout unit on a scaled Wayland session. That is what
  every caller comparing the two actually needs, and what most backends
  already answered. `scale` is unchanged, and on a scaled Wayland session
  the physical size is `width * scale` — within a pixel at a fractional
  scale, since the logical size is rounded. On Windows and macOS that
  multiplication does *not* apply: `width` is already physical there and
  `scale` is a DPI ratio, which a 72 DPI virtual display answers as 0.75.

- **`detect()` no longer claims to make no D-Bus call.** It has made one
  since 0.34.0 — a bounded, read-only name-ownership question, and now only
  where a compositor provably exists — while the module's own contract said
  otherwise.

- **An undeclared key name is refused rather than ignored, on uinput.**
  Callers relying on `press_key("F13")` quietly doing nothing on Linux will
  now see `CapabilityUnsupported`. That is the point: it never pressed
  anything.

- **A `restore_token` passed with `persist_mode=PERSIST_NONE` is refused
  rather than spent.** Constructing `PortalBackend` raises `ValueError` for
  that pairing now, where it used to present the token, consume it,
  and hand back None in its place — ending the grant it was meant to renew.
  A caller who was relying on that combination was losing a standing
  consent every run; pass a `persist_mode` alongside the token.

## [0.34.0] — 2026-12-04

A minor for a changed answer: a session that names no desktop but has a live
one — the shape an SSH shell onto a Wayland box takes — now identifies its
compositor from the session bus, so `connect()` composes the compositor's own
backends and `supports()` reports what they add where it previously fell back
to a generic session with none of them. No call is added or removed and no
signature changes.

### Fixed

- **An SSH session no longer detects a live KDE desktop as `OTHER`.**
  Compositor detection read only the desktop-name variables
  (`XDG_CURRENT_DESKTOP` and friends), which are login-session decorations
  an SSH shell never inherits — so a shell onto a KDE box with just
  `WAYLAND_DISPLAY` and `DBUS_SESSION_BUS_ADDRESS` exported detected
  `OTHER` and silently composed without every KWin member (no kdotool, no
  kwinevents, no kscreen; measured live 2026-11-26). Where those variables
  name nobody and a compositor provably exists, detection now asks the
  session bus — `org.kde.KWin`, then `org.gnome.Shell`, the two names the
  kwinevents and gnomeshell backends already depend on — through a
  `dbus-send` subprocess (never in-process Gio, for
  `toolkit_accessibility`'s documented reason), and keeps `OTHER` when the
  question cannot be asked or nothing is owned. The bare-X `NONE` answers
  deliberately do not probe: the session bus is per-user, not per-display,
  so a private Xvfb on a desktop box would misdetect as that desktop's
  compositor. A/B live on three boxes, each swapping one file between runs:
  Fedora 44 KDE detected `OTHER` before and `KWIN` after — and the composed
  backend went from six members at 13 capabilities to nine at 22, the three
  KWin members (`kdotool`, `kwinevents`, `kscreen`) that the old `OTHER`
  silently dropped; Debian GNOME detected `OTHER` before and `MUTTER` after
  (`org.gnome.Shell` owned); and Pop!_OS COSMIC stayed `OTHER` both ways,
  since neither name is owned there — the probe declines rather than
  guessing, which is why COSMIC is omitted from it. An explicitly named
  desktop is still authoritative — COSMIC with its own
  `XDG_CURRENT_DESKTOP` still composes `cosmic` — the bus is a fallback,
  not a veto.

## [0.33.0] — 2026-12-02

A minor for one changed answer: on X11, `element_at()` over a coordinate an
open popup menu covers now names the item in that popup rather than the
widget drawn behind it. No call is added or removed and no signature
changes.

Qt exposes an open popup menu to AT-SPI as a descendant of the menu item
that opened it, inside the one application frame, not as a toplevel of its
own — so the frame's own `getAccessibleAtPoint`, which the hit-test descent
trusts, cannot see into the popup's separate native window and answered
whatever sat on the frame's own surface under the same point. Measured live
on GhostBSD/MATE: a click recorded on the `Tools` menu's `Message Boxes`
item was attributed to the `100%` zoom combo box the menu was open on top
of. The fix and a second, smaller stacking correction found alongside it
are below.

### Fixed

- **`element_at()` on X11 answered the widget behind an open popup menu.**
  The descent trusts the covering frame's own `getAccessibleAtPoint`, which
  only ever walks the surface it is asked about; an open `popup menu` / `menu`
  / `tool tip` is a separate native window, so a menu drawn over the frame's
  own toolbar lost every hit to whatever was underneath it. `element_at()`
  now also asks each frame, through the same AT-SPI Collection query
  `find_elements()` already uses, for a currently-`SHOWING` overlay of those
  roles covering the point and prefers it — an open popup is by definition
  what is drawn on top. Each frame, not each *covering* frame: a popup is
  placed in global coordinates, so a long menu overhangs a short window's
  bottom edge and a submenu flips outward at a screen edge, and a point in
  the overhang lies over the popup while lying outside its owner — asked
  only where the owner's own rectangle covered the point, those hits still
  went to whatever sat behind the popup. Screen coordinates only, since a
  popup's WINDOW extents are relative to itself rather than to the frame
  the point was moved into; a toolkit that draws its popups inside the
  window surface (GTK4 popovers) is one the frame's own query can already
  see into. Verified live
  on GhostBSD at every stage with the UI open — top menu item, nested submenu
  item, modal-dialog `OK` — with closed-menu and ordinary lookups unchanged,
  and the COSMIC Wayland scoped path unregressed; the overhang A/B'd live on
  GhostBSD/MATE and Mint/Cinnamon, where a point over an open menu below its
  owner's bottom edge answered the desktop's own icon view before this fix
  and the menu item after.

- **`element_at()` on X11 could not rank two trustworthy overlapping
  toplevels of one process.** Where screen coordinates are already
  trustworthy (the ordinary X11 case) `_hits_in` skips placement entirely, so
  two such toplevels both reached `_on_top` unplaced and smallest-rectangle
  specificity decided between them regardless of which was actually on top —
  a Qt dialog over its own main window being the everyday shape of it. The
  listing a hit skipped is now filled in, but only once more than one
  toplevel has claimed the same point, so the common single-hit path pays
  nothing; `_on_top` can then rank them the way the untrustworthy GTK4 path
  already could. This is the same class of bug the macOS backend's
  stacking-order fix closed earlier, now closed on X11 for the windows whose
  coordinates were good enough to skip placement.

## [0.32.0] — 2026-11-29

A minor for one changed answer: on COSMIC and niri the window family is now
served by the compositor's own backend rather than by X11, so `windows()`
names the windows that are open instead of returning nothing at all. No call
is added or removed and no signature changes.

What changes for a caller on those two desktops is which member issues a
`Window`: a window that could not be found at all can now be driven. Placing
one is the operation that does not follow, and measuring that is what turned
up the second half of this release — on both of those desktops the X window
manager is a shim that owns `_NET_SUPPORTING_WM_CHECK` while advertising
neither `_NET_MOVERESIZE_WINDOW` nor `_NET_CLOSE_WINDOW`, so X11's placement
claim was false there and a move returned success and moved nothing. It is
withheld now and refuses by name. The bullets below are the honesty work
these two measurements called for.

### Fixed

- **`windows()` returned nothing on a COSMIC or niri desktop a person is
  actually sitting at.** A real COSMIC session sets `DISPLAY` and runs
  Xwayland, so a script started from a terminal there composes `x11` as a
  member — and because `x11` can place windows while `cosmic` cannot,
  `CompositeBackend._window_family_provider` handed it `WINDOW_LIST`,
  `WINDOW_STATE`, `WINDOW_GEOMETRY` and `WINDOW_ACTIVATE`. `x11` cannot see a
  native Wayland client at all, so every window lookup found nothing while
  `cosmic.windows()` named the windows fine. niri on KaOS shows the identical
  split. Measured 2026-11-07; the fix was identified then and held back for
  the validation this release has.

  Preferring a member that can place windows is still right against AT-SPI,
  which reads frames out of the accessibility tree — it is the fix for the
  `move_window` crash found on Xfce. What distinguishes the two cases is
  whether the losing member is *authoritative* about its own desktop's
  windows: `_WINDOW_AUTHORITY` is `WINDOW_AT_POINT` and `WINDOW_EVENTS`,
  either of which requires knowing the session's whole stacking order, and
  AT-SPI answers neither. The override now defers to a member that answers
  either one. Narrow by construction: every other member serving an authority
  capability also serves `WINDOW_PLACEMENT`, so the override returns before
  the new clause is reached — the exceptions are `cosmic` and `niri`
  themselves, and `kwinevents`, which serves no window-family capability to
  begin with.

  `pyguitest doctor`'s provider table follows, having read `x11` for
  `WINDOW_LIST` on a desktop where `x11` could see nothing. What this does not
  change is placement: COSMIC's protocols carry no move/resize request, so
  moving a window `cosmic` issued still has nowhere to go — it was previously
  masked by a window list that was always empty. Measured live on both
  desktops it serves and on the two it must not disturb, each an A/B against
  unmodified `main` in the same session: COSMIC went from zero windows listed
  to two and niri from zero to three, both with the activated window last;
  GhostBSD's X11 composition and Fedora KDE were unchanged, the latter
  byte-identical. See `docs/validation.md`.

- **X11 claimed four window operations a running manager had not agreed to
  perform.** 0.31.0 withheld `WINDOW_PLACEMENT`, `WINDOW_RESIZE`,
  `WINDOW_MAXIMIZE` and `WINDOW_CLOSE` where no window manager was running,
  decided through the EWMH handshake. The handshake answers "is there a
  manager", and the question after it -- "does that manager honour this
  message" -- has a different answer on a Wayland session's Xwayland.
  Measured live: COSMIC's `Smithay X WM` and niri's `xwayland-satellite` both
  own `_NET_SUPPORTING_WM_CHECK`, and `_NET_SUPPORTED` on each lists
  `_NET_WM_STATE` but neither `_NET_MOVERESIZE_WINDOW` nor
  `_NET_CLOSE_WINDOW`. A `move_window` on an Xwayland window there returned
  success and left the window where it was; a raw `configure` was ignored too,
  so it is the session's answer rather than a message-format mistake.

  Each of the four now also requires the manager to advertise the message it
  sends (`X11Backend._advertises`), which EWMH requires a compliant manager to
  do. On COSMIC that withholds placement, resize and close while keeping
  maximize, which it does advertise; on niri it withholds all four, since that
  shim lists `_NET_WM_STATE` without the two maximized states. Mutter/Muffin
  (84 hints) and Metacity/Marco (68) advertise all five atoms, so a real
  manager is unaffected -- confirmed on both. `move_window` on that COSMIC
  window now raises `CapabilityUnsupported` naming `WINDOW_PLACEMENT` instead
  of reporting success.

  The check is measured rather than assumed cheap. `capabilities` is read on
  every dispatched call, so the obvious implementation -- one property read
  and one `intern_atom` per name, three times over -- cost 0.79 ms against a
  live X server where the whole of `capabilities` had cost 0.12 ms, taking
  `pointer_position()` from 0.13 ms to 0.53 ms. python-xlib caches no interned
  atom, so each name was a round trip. The atom numbers are interned once for
  the life of the connection and `_NET_SUPPORTED` is re-read at most once a
  second, which puts the dispatch path back at parity; the hints a manager
  supports cannot change without the manager being replaced, and that is
  picked up within the second. `_has_window_manager` stays live and uncached,
  because a manager *starting* against a bare server is the case it exists to
  notice.

- **The composite claimed `WINDOW_PID` on the strength of a member whose
  windows the caller never sees.** `capabilities` is a union, which is right
  for a capability naming something a member can *do* and wrong for one
  describing what a `Window` carries: `find_windows(pid=...)` filters on
  `Window.pid`, so a `cosmic`+`x11` session answered `supports(WINDOW_PID)`
  with yes from x11 while every window came from `cosmic`, which publishes no
  pid — the filter then matched nothing, silently. `_WINDOW_LISTER_BOUND`
  withholds it unless the member that actually lists windows serves it, and
  `providers()` follows so the diagnostic table cannot name a member for a
  capability `supports()` denies. This was not new with the change above:
  `kdotool` declines `WINDOW_PID` too (a KWin UUID carries no pid), so an X11
  Plasma session had the same false claim all along.

- **`windows()` is ordered on COSMIC and niri, as far as their protocols
  allow.** `Session.windows()` documents bottom-to-top order and
  `find_window()`/`window_at()` resolve ties by taking the last entry, so the
  order decides which of two same-titled windows a lookup returns. Neither
  compositor publishes a stacking order — COSMIC's list is the order
  toplevels were announced, niri's is by window id — so the previous answer
  was whichever window happened to open first. Both do publish which window
  is activated, and that is the only position the tie-break reads, so the
  activated window is moved to the end and the rest keep the compositor's
  order. With nothing activated the order is as the compositor gave it and
  two same-titled windows are separated by neither stacking nor focus;
  `Session.windows()` and both backends now say so rather than promising an
  order they cannot keep.

- **`window_at()` resolved a tie the opposite way from `windows()` on COSMIC
  and niri.** The ordering above went into `windows()`, and hit-testing takes
  its candidates from `_windows_with_geometry()` — a separate override on both
  backends, left unsorted. `window_at()` takes the *last* window covering the
  point, so for two overlapping same-titled windows the list named the
  activated one and the hit-test named whichever the compositor happened to
  announce last. Both backends now order the two from one helper, so the pair
  cannot drift again.

- **X11 reported success for a window that was gone, on every control path
  that sends a request expecting no reply.** `ConfigureWindow`,
  `ChangeProperty`, `UnmapWindow` and `SetInputFocus` get no reply, so
  python-xlib cannot raise at the call site: the server's `BadWindow` arrives
  afterwards and the default handler prints it. Measured on a private Xvfb
  against a window destroyed a moment earlier — `lower_window`,
  `set_window_title`, `minimize_window` and `activate_window` each returned
  with no error while "X protocol error: BadWindow" went to stderr. Each
  request now carries a per-request error handler and `_controlling` flushes
  and raises what it collected, so all four answer `WindowNotFound` naming
  the window as gone. `move_window` was already covered, reading
  `get_geometry()` first, which does have a reply.

- **X11 raised a bare `AttributeError` for a foreign window handle on every
  path that *acts* on a window, where the paths that *read* one raised
  `WindowNotFound`.** `_unreadable` — which tells a destroyed window ("window
  is gone") from a handle out of another backend's namespace ("not an X11
  window handle") — was wired into `geometry`, `is_window_viewable`,
  `is_window_maximized` and capture, and into none of `move_window`,
  `resize_window`, `activate_window`, `lower_window`, `set_window_title` or
  `minimize_window`. So the same `zcosmic_toplevel_handle_v1` id read as a
  typed refusal and crashed as an `AttributeError`, which nothing catching
  `PyGUITestError` can see coming. All six now go through the same wrapper,
  and a destroyed window still reports "window is gone" rather than being
  collapsed into the foreign-handle answer. The asymmetry was unreachable
  while a composite only ever handed X11 its own windows; the change above is
  what makes it ordinary.

  The four EWMH routes read the handle *before* building their
  `ClientMessage`, because python-xlib packs that message's `window` field as
  an integer during construction — so a KWin UUID string raised
  `struct.error` there, ahead of any Xlib call and reported as the wrong one
  of the two failures. The test double now refuses a non-integer window the
  way the library does, which is what makes the path testable at all: it had
  accepted anything, so the suite showed this covered when it was not.

- **A re-homed window could be the wrong window.** `_rehomed` translates a
  handle by finding the one window in the destination member's list with the
  same title and `app_id` — and unique *in that list* is not the same as
  unique. On a COSMIC session with Xwayland, a native Wayland window and an
  Xwayland one can share both fields: `cosmic` lists the pair, `x11` lists
  only the second, so moving the first found exactly one candidate — the
  other window — and moved it, reporting success. The ordering fix above
  makes that more likely rather than less, since the activated window is the
  one `find_window` returns. The issuer is now asked how many windows it sees
  with that identity, and anything but one withdraws the substitution; a
  member that cannot list windows (`kwinevents`) leaves the question open and
  keeps the previous behaviour. A candidate carrying the *same handle* is now
  preferred over any name match, which is what makes that sound: where two
  members share a handle namespace — KWin's UUIDs across `kwinevents` and
  `kdotool` — the window the caller named is found by being itself, even
  where another window shares its title and a name match would have been
  declined as ambiguous.

  Counting is not enough on its own, because a handle outlives the window it
  names: close the compositor's window and leave a same-titled Xwayland one
  open, and the issuer's single match is that survivor — which the
  destination matches uniquely too, so the stale handle borrowed its
  identity. The match now also has to carry the same backend-private handle
  that was asked about, which is what separates "the window I was given,
  found again" from "one window with the same name".

## [0.31.0] — 2026-11-28

A capability-truthfulness pass: for each capability on each backend, is it
detected at runtime or asserted from platform identity? Two of the answers
were wrong in a way a caller could not see.

### Added

- **`scripts/capability-audit.py`, which asks of every capability on every
  backend whether it is detected or asserted.** Static analysis rather than
  calling `capabilities()`, because `win32`, `uia`, `macos` and `macquartz`
  cannot be constructed off their platforms and a live call would only ever
  report one machine. Neither answer is wrong by itself — an assertion is
  correct whenever constructing the backend proves the capability, which is
  why `x11`'s input claims are safe (it verifies XTEST before it exists) and
  `win32`'s are (user32 is always there). It is wrong when the backend can
  exist while the capability does not, and that is what this finds.

  `tests/test_capability_truthfulness.py` is the guard. It fails when a
  declaration is written in a shape the analysis cannot read — a table that
  quietly covers less than it reports is worse than no table — and when a new
  unconditional claim appears that nobody has reviewed, naming the backend and
  capability and offering the two ways out: probe it, or say in the docstring
  why construction proves it. It also pins both findings below at the
  declaration level, including the guard against over-withholding.

- **`Session.keymap_safe`, the read for "which characters can this session
  type".** `supports(Capability.TEXT_ENTRY)` answers whether typing works at
  all, which on raw uinput is genuinely yes — for ASCII. It could not answer
  which characters arrive, and `TEXT_ENTRY`'s own description had said for
  some time that it "needs a backend-controlled keymap, which raw uinput
  lacks" while `uinput` claimed it unconditionally anyway. `keymap_safe`
  existed on the backends but only steered tool *selection*; it had no public
  surface, so the documented path — check `supports()`, then call — walked
  into `type_text("café")` raising with nothing having said it would.

  What `False` means is *two* limits, and the first applies to ASCII as much
  as anything: injecting below the compositor means the session's own layout
  is applied, so `type_text("Hello")` arrives as something else on AZERTY or
  Dvorak, with no error — `docs/input.md` has documented that for some time.
  Non-ASCII is the second and louder one, raising rather than typing the wrong
  thing. `allow_keymap_unsafe=False` remains the way to refuse at the call
  instead of checking beforehand.

  The capability is deliberately still declared: withdrawing it would make an
  ASCII-only suite on a US layout skip work that runs perfectly well. The two
  are separate questions and now have separate answers. A composite reads the trait off
  its `TEXT_ENTRY` provider, the same routing the `send_keys` key-name tables
  already use, because the member that types and the member that presses keys
  need not be the same one.

### Fixed

- **X11 claimed four window operations with no window manager running.**
  `WINDOW_PLACEMENT`, `WINDOW_RESIZE`, `WINDOW_MAXIMIZE` and `WINDOW_CLOSE`
  are EWMH client messages a *manager* carries out, and `_moveresize`'s
  docstring has recorded the consequence since it was measured on a bare
  Xvfb: the message goes nowhere, nothing errors, and the window never moves
  — while both capabilities stayed declared. So `supports()` said yes, the
  call reported success, and nothing happened, which is the one failure a
  capability set exists to prevent because it is indistinguishable from
  success at the call site. The backend now probes `_NET_SUPPORTING_WM_CHECK`
  on the root — the spec's own answer to "is there a manager" — and withholds
  those four when it is absent. Read live rather than cached at connect time,
  for the reason macquartz reads its permission live: a bare server that gets
  a manager a second later is a different machine.

  **Both halves of EWMH's handshake, not just the root.** The manager also
  sets that property on the window it points at, pointing at itself, exactly
  so a client can tell a live manager from the root property a manager leaves
  behind when it dies without tidying up. Reading only the root would report a
  manager that is gone and put the four back to succeeding while doing
  nothing — the failure this probe exists to prevent. A reference that does
  not point back at itself, or names a window that no longer exists, is
  treated as no manager. Confirmed against four real managers (muffin, xfwm4,
  COSMIC's and Mutter's), none of which lost a capability.

  Deliberately **not** withheld: activate, lower, minimize and title-set,
  which this backend performs with direct X requests and which therefore work
  with no manager at all. An X server without a manager is still a working X
  server, and withholding those would be the opposite error. Measured both
  ways against a real Xvfb, since the unit-test fake had been answering as
  though a manager were always present — which is how the gap survived.

### Documentation

- **New page: `docs/choosing.md`, the decision the reference could not
  answer.** The docstrings already steer between similar calls — most of
  them name a sibling and say which to prefer — but only from the entry you
  have already looked up, so "`wait()` is almost always the wrong tool"
  reaches you after you went looking for `wait`. The new page is one small
  table per fork, read from the task instead: find it now or wait for it,
  `expect_` or `assert_`, which of the waits, which click route, pointer
  motion, typing, a `Window` or a window's `Element`, focus, capture, tree
  reading, capability checks, launching. The locator ladder is not repeated
  there — it links to the one in `getting-started.md`.

- **`expect_*` versus `assert_*`, which was written down nowhere.** An
  `expect_*` polls to a deadline and an `assert_*` reads once and judges,
  which is the whole reason both families exist and why the clipboard, focus
  and tab-order checks are `assert_` while text, value and checked are
  `expect_`. Their two group blurbs in `docs/api.md` had been near-identical
  sentences. `assert_tab_order`'s `timeout` is now called out as per-Tab
  focus settle time rather than a polling deadline.

- **Six group blurbs in `docs/api.md` now name the fork** they sit above --
  Elements, Windows, Expectations, Assertions, Screen and capture, Waiting
  -- so the choice is made where a reader lands rather than three entries
  later. The Elements one also stops implying the typed shortcuts are
  `element` with a role filled in: `text_field` tries three roles and
  `dropdown` falls back to the description a Qt combo box hides its stable
  name in.

### Fixed

- **Four links in `docs/api.md` resolved to the wrong heading.** Markdown
  cannot suppress a heading's implicit anchor and GitHub gives the bare slug
  to the first heading that claims it, so `## Elements` took `#elements` and
  the `elements` entry became `#elements-1` -- a number that moves whenever
  a group above it is renamed. The index rows for `elements()` and
  `windows()` therefore pointed at the group heading they were already
  inside, the reading guide's link to the capability table landed on the
  one-line `Session.capabilities` property, and the module-level
  `require_version` row landed on the `Session` method of that name. Each of
  the four now carries an explicit `<a id>`; the old anchors still resolve
  into the right section, so no existing link breaks. A new test asserts
  that a link whose label names a call lands on that call.

## [0.30.0] — 2026-11-26

An ease-of-use and cross-platform review of this package and the recorder.
Nothing here is lint-shaped; the findings share one shape instead. An
invariant is *stated* at the `Session`/`base.py` layer where callers read it,
and nothing tested the backends against the statement — so `screen=`,
`Screen.scale`, the key vocabulary and the exception types each drifted
beneath a docstring that said they had not. Four conformance tests arrive
with the fixes, and between them they would have caught most of this with no
live desktop.

### Fixed (from the PR #83 review)

- **The off-screen aim check rejected real clicks on a multi-monitor
  desktop.** Its bound was the summed width and height of the outputs, on
  the reasoning that no arrangement could exceed the sum. Wrong: sway,
  Hyprland and RandR all let an output sit at an explicit coordinate with a
  gap before it, so two 1920-wide outputs at x=0 and x=3000 make x=4000
  reachable while the sum says 3840. Clicks, double-clicks and drags on part
  of the second output were refused. It is scoped to a single output now,
  where the coordinate space *is* that output.

- **Every element gesture was published as needing `SCREEN_INFO`.** The same
  check asks `screens()`, and `scripts/gen-api-docs.py` reads a capability
  named in a method as required unless a `supports()` guard says otherwise —
  so docs/api.md told a reader that `click_element`, `double_click_element`
  and `drag_element` were unavailable without output reporting, when they
  work fine without it. The guard is now there in the code as well as the
  table, which is the honest spelling of an optional read.

- **A portable key alias a Mac lacks raised the wrong exception.**
  `send_keys("{INS}")` reaches `macquartz._keycode` as the abbreviation,
  since `KeySender.brace` passes through a name this backend's own table
  omits. Classified against the portable vocabulary — which holds the
  spelled-out `insert` — the abbreviation missed, so all seven aliases a Mac
  lacks raised `ValueError` while `{Insert}` raised `CapabilityUnsupported`.
  Two answers for one key, and the abbreviation is the spelling a ported
  X11::GUITest script uses.

- **An explicitly empty filter was reported as no filter at all.**
  `element(name="")` is a search for a node whose name is exactly empty —
  `_build_predicate` filters on `name is not None` — but the new message
  tested truthiness, so it read "no element with no filters given", which
  describes a different call. Same for `description=""` and for `role=()`,
  an empty group of spellings that matches nothing where `role=None` matches
  any.

- **A complete macOS search could report itself truncated.** The new
  depth-limit check asked for a node's children without the ancestor-cycle
  filter the walk itself applies, so a node at the bound whose only child is
  one of its own ancestors — which AX trees do publish — looked like a cut-off
  branch. Both paths go through one `_unvisited_children` helper now, so they
  cannot disagree.

- **The headless note claimed AT-SPI was unavailable.** It said every window
  and element capability was gone "whatever is installed", then closed by
  advising the reader to export `DBUS_SESSION_BUS_ADDRESS` *for AT-SPI* —
  contradicting itself. AT-SPI reaches the accessibility bus, not a display.
  Measured on a GNOME session with `DISPLAY` and `WAYLAND_DISPLAY` both
  unset: `connect(backend="atspi")` served ELEMENT_TREE, ELEMENT_ACTION,
  WINDOW_LIST and WINDOW_ACTIVATE, listed three applications and answered
  `windows()`. The note now names the display-server backends as the ones
  that go.

### Fixed

- **`tree_items(role=…)` returned an empty list for a role *group*, which is
  the call its own docstring recommends.** The filter was `child.role ==
  role` against a tuple, which nothing equals, so the cross-platform row
  walk the docstring describes — `(Role.TABLE_CELL, Role.TREE_ITEM)`, GTK's
  spelling and UIA's for the same concept — came back empty on both
  platforms and read as "this tree has no rows". It now goes through
  `spellings()` like every other role filter here, so a group matches and a
  single role also matches the bus's other spellings for it. The annotation
  said `str | None` while `elements()` said `str | Sequence[str] | None`;
  they agree now.

- **Three AT-SPI write verbs threw away dogtail's failure signal.** dogtail
  reports these by *return value*: `set_text_contents` answers False for an
  element that is not editable text, `grab_focus` for one with no Component
  interface and from inside its own blanket `except`, and `select` where
  neither the element nor its parent publishes a Selection interface. All
  three answers were discarded, so `set_text` on a read-only field wrote
  nothing and raised nothing, and `focus()` on an element with no way in
  left the next `type_text` going wherever focus actually was. `base.py`
  documents Windows and macOS as raising `CapabilityUnsupported` for exactly
  these cases, on the stated grounds that silence cannot be told apart from
  success; Linux does now too. `set_text` also stopped going through
  `setattr`, which discarded the boolean before anything could read it.

- **`click(via="pointer")` on an element with no session reverted to the
  mechanism measured as doing nothing.** `require_click_route` returned
  early there — correct on UIA and AX, where the route itself raises — but
  on AT-SPI `_can_drive_a_pointer(None)` is False, so the call fell to
  dogtail's own coordinate click, which `Element.click`'s docstring records
  as moving no pointer and raising nothing on GNOME/Wayland. A loop over
  `backend.find_elements(...)` asking for the user pathway therefore ran
  clean and clicked nothing. That case is refused now.

- **`Session` re-exported the three backend methods its own comment calls
  "deliberately absent".** `__getattr__` forwarded `capture`,
  `find_element` and `find_elements` to the backend, which hands back
  elements with `session=None` where `Session.elements` binds every one —
  and an unbound element cannot `double_click()`, loses `click()`'s
  session-pointer rung and ignores `click_via`. All three now raise naming
  the method to use instead. A plain typo also named whichever backend was
  live (`'NullBackend' object has no attribute 'elemnts'`) rather than
  `Session`, which is what the docstring promised.

- **`ElementNotFound` omitted the filters that caused the miss, and for
  three of them said nothing at all.** A `predicate=`, `description=` or
  `visible=`-only lookup produced the literal dangling string `no element
  with ` — and both of the first two are reached precisely when a locator is
  already in trouble. A state filter was invisible, so a miss on
  `element(role="check box", name="Enable", enabled=True)` against a
  present-but-disabled box read as "it isn't there". `dropdown("Country")`
  lost the name entirely, reporting only `role='combo box'`, because the
  retry that looks in the accessible description passed `name=None`; it now
  raises naming the word the caller used and both places it looked.

- **The generated capability matrix over-reported four backend/capability
  pairs.** `gen-api-docs.py` derived the "Provided by" column by scanning
  each `capabilities` property for `Capability.X`, which reads a
  *subtraction* as a declaration — so `NiriBackend` was listed for the two
  it removes (WINDOW_PLACEMENT, WINDOW_MINIMIZE) and `KdotoolBackend` for
  its two (WINDOW_PID, SCREEN_INFO). A reader on KDE Wayland who called
  `gui.screens()` on the strength of the table got `CapabilityUnsupported`.
  The property is evaluated now rather than scanned, and a new test checks
  the published column against each backend's real set — `test_api_docs.py`
  only ever checked that the file matched the generator, so it green-lit the
  wrong content.

- **An unknown key name raised three different exception types.**
  `send_keys`' own docstring sets the contract — `ValueError` for "a `{}`
  name that is not a key at all", `CapabilityUnsupported` for a real key
  this desktop cannot serve — and x11, uinput, win32 and portal all raised
  the first while macquartz raised the second and eiinput a bare
  `PyGUITestError`. Neither of those is a `ValueError`, so the documented
  `except ValueError` caught nothing on macOS and nothing on a libei-driven
  session. macquartz raises `ValueError` for an unknown name now, and
  eiinput tells the two apart properly: a name its keymap cannot even turn
  into a keysym is a `ValueError`, a real keysym with no physical key is
  `CapabilityUnsupported`.

- **Nine brace aliases were unreachable on macOS, two of them for keys the
  Mac has.** `{CAP}` raised while `press_key("Caps_Lock")` worked on the
  same machine, and `{HEL}` likewise — both name keys already in
  `_KEYCODES`. The table's docstring counted them among the seven "a Mac
  does not have", which was untrue of either. Both are mapped now, and the
  seven genuinely absent (BRE, CAN, INS, MNU, NUM, PRT, SCR) are pinned in
  both directions: each must also lack a keycode. On uinput, `{PRT}` was
  omitted as "uncertain" while the module's own `_KEYSYM_NAMES` already
  mapped `print` → `SYSRQ`, so `press_key("Print")` pressed Print Screen and
  `send_keys("{PRT}")` raised; it is mapped to SYSRQ now, and not to
  `KEY_PRINT`, which is a printer key.

- **An AltGr chord typed a literal ampersand on macOS.** The generator
  spells `altgr` as `&`, which is `ISO_Level3_Shift` on X11 and the right
  Alt key under uinput; macquartz has no entry for it, so the character fell
  through to the literal path where `_CHAR_KEYS["&"]` is shift-7 —
  `send_keys("&(q)")` typed `&` into the focused application and reported
  success, against that table's own docstring ("a refusal a caller can see
  beats a silent change of meaning"). Any modifier sigil a backend does not
  map is now refused rather than typed.

- **Five role constants resolved on one of macOS/Windows and not the other,
  with nothing saying so.** `TABLE_CELL`, `SCROLL_PANE` and `SPLIT_PANE`
  resolve on AX only; `STATUS_BAR` and `DOCUMENT_FRAME` on UIA only. The
  0.29.0 round documented every asymmetry it introduced, and in fact
  *created* the `TABLE_CELL` one by mapping `AXCell` — which left Windows
  the single platform where that constant matches nothing. Each now carries
  the docstring AGENTS.md asks for, naming the portable role group to use
  instead, and a test requires one of any AX/UIA-asymmetric role.

- **`doctor` never diagnosed the commonest reason nothing works.** A
  service, a container or an SSH shell is its own session and cannot see the
  logged-in desktop, and `detect()` reports that as HEADLESS or UNKNOWN with
  every tier-3 and tier-4 capability absent — but there was no note for it,
  so `doctor` answered with a package list while the compositor, read from
  XDG_CURRENT_DESKTOP, was still detected and made the report look like a
  working desktop. Installing everything suggested changed nothing. There is
  a note now, alongside the Windows and macOS ones that exist for the same
  stated reason, naming the variables to export.

- **The portal probe searched only `/usr`, so a BSD box never found one.**
  FreeBSD ports install under `/usr/local` and the service binary lands in
  `libexec`, off PATH, so `shutil.which` does not rescue it either — a BSD
  desktop with the portal installed answered `has_portal=False`, which
  `pyguitest doctor` prints and which `can_use_clipboard`/`can_capture`
  both read. The two `/usr/local` *executable* directories are searched now.

  `/usr/local/share` is deliberately **not** among them, which the box
  itself settled: GhostBSD (FreeBSD 15.1-RELEASE-p6) has
  `/usr/local/share/xdg-desktop-portal` and no portal binary anywhere and no
  such package installed — something else ships that config directory. Adding
  it would have turned a correct `False` into a confident false `True` on
  exactly the platform this was meant to fix. A data directory is not a
  service. Verified on that box: still `False`, and the executable paths are
  now searched.

- **A pointer click on a macOS document body aimed thousands of pixels off
  the screen, silently.** `Session._element_center` takes the raw midpoint of
  an element's rectangle and `move_mouse` posts it with no bounds check, so a
  rectangle larger than the display aimed outside it and the click landed
  wherever the window server clamped that to — on whatever happened to be
  there. AX reports a text area's *document* extent rather than its viewport,
  which `macos.extents` has measured and warned about without anything
  acting on it.

  Reproduced on macOS 26.7: a 4000-line document in a 673x439 TextEdit window
  published extents `(242, 139, 656, 52013)` on a 1920x1080 screen, so the
  midpoint was `(570, 26145)` — about 26,000 pixels below the display.
  `gui.text_field("Body").click()` reaches that path, because an AXTextArea
  publishes no AXPress and is neither checkable nor selectable.

  `_element_center` — where the point the pointer is actually sent to is
  computed — now refuses an aim point outside the display, naming the point,
  the rectangle and the two ways round it. Refused rather than clamped
  because no clamp is correct: clipping to the screen gives `(570, 609)` for
  that case, which is outside the 439-tall window and therefore on a
  *different application* — worse than an error. Clipping to the window would
  be right and this layer has no window to clip to.

  The check runs **only on a single-output desktop**, and deliberately
  declines to guess anywhere else: `Screen` carries size but not position, so
  with several outputs there is no bound to judge against. A session that
  does not report outputs, or cannot be asked, refuses nothing either —
  "cannot tell" must not become "cannot click", which is also why
  `SCREEN_INFO` is optional here rather than a new requirement of every
  element gesture. Verified on the live document, which now refuses instead
  of clicking.

- **`press_key` could not name a key outside Latin-1 on X11, including every
  media key.** `load_keysym_group` is what puts a keysym family's names where
  `string_to_keysym` can find them, and python-xlib auto-loads only
  'miscellany' and 'latin1'; this backend added 'xkb' for
  `ISO_Level3_Shift` and stopped there. So every other family answered
  NoSymbol — an honest refusal, for keys the server actually has.

  Found from the other end, on a live X11 session switched to `ru`: the
  recorder names that layout's keys correctly now, and a chord over one
  generates `gui.send_keys('^({Cyrillic_ef})')`, which this side could not
  resolve — so the recorder's fix only moved the failure until this list grew
  to match. `xf86` is the longest-standing case of the same thing: the
  recorder has named media keys `XF86_AudioMute` for some time, with a
  docstring saying `press_key` resolves them, and
  `string_to_keysym("XF86_AudioMute")` answered NoSymbol here throughout.
  Verified on the live box: Cyrillic, Greek, Latin-2, Hebrew, Thai, the
  media keys and `ISO_Level3_Shift` all resolve. Only the *name* lookup was
  affected — typing text goes through `resolve_char_key`/`type_text`, and a
  layout's characters were always reachable.

- **The keypad was unreachable on macOS.** `press_key("KP_Enter")` worked on
  X11, uinput and Windows — all three already spell the keypad `kp_enter`,
  `kp_add`, `kp_0`… — and raised on a Mac, whose table had no keypad, Clear
  or ISO section key at all. Measured on macOS 15.8.1 through
  `UCKeyTranslate` against the live layout rather than copied from
  `Events.h`: every code produces exactly the character its name claims, and
  the control keys already mapped (`return`, `escape`, `a`) translated
  alongside them as a check on the probe. Verified again on macOS 26.7,
  where all nineteen names resolve and the X11 spellings a recording writes
  (`KP_Enter`, `KP_5`, `Clear`) resolve with them. The four JIS keys stay
  absent: the same probe shows a non-JIS layout gives them no character, so
  nothing on that machine would justify a mapping.

### Documentation

- **`kscreen` is listed where a reader looks for a backend.** The new member
  appeared in no install table, so a KDE user had no way to learn that
  `screens()` answers on KWin now, or that `kscreen-doctor` is what answers
  it. It is in the backend table, the by-desktop row and the external-tools
  table; `doctor` does not yet discover the tool, which is a separate gap.

- **The macOS section of `input.md` now covers the key vocabulary it was
  silent about.** `&` has no Mac equivalent at all and is refused rather
  than approximated -- it used to type a literal ampersand and report
  success, because the character tables have `&` as shift-7. The exception
  split `send_keys` documents is set out as a table (a name that is not a
  key gives `ValueError`; a real key this desktop lacks gives
  `CapabilityUnsupported`), and the keypad, `clear` and `section` names plus
  the `{CAP}`/`{HEL}` aliases are named. Every row was checked against the
  real tables rather than read off the diff.

- **A validation-log entry showed `connect().capture()`, which 0.30.0
  refuses.** The measurement stands as the record of that run; the entry now
  names `screenshot(path=..., window=..., region=...)` as the call to write
  today, and warns that the parameter order differs.

### Added

- **`gui.screens()` works on KDE.** KWin was the one Wayland compositor with
  no `SCREEN_INFO` provider at all — every other has something to ask, while
  `kdotool`, the "windows" member there, reports no outputs and subtracts the
  capability — so the call raised `CapabilityUnsupported` on Plasma. The new
  `kscreen` member reads `kscreen-doctor --json`, which ships with
  plasma-workspace, and sits beside `kdotool` exactly as `kwinevents` does
  rather than being folded into it.

  The absence cost more than callers asking for screens. Measured on a
  Fedora 44 KWin session scaled to 200%: the recorder's resolver asks
  `screens()` to decide whether anything is scaled, caught the refusal and
  answered False — so the one safeguard against the Wayland
  physical/logical coordinate mismatch was inert on the one compositor that
  could not answer. With this member the same question answers `False` at
  scale 1 and `True` at scale 2, verified live at both.

  `kscreen-doctor --json` was chosen over `org.kde.KWin.supportInformation()`,
  which needs no tool but answers in prose meant for bug reports and gives
  *logical* geometry (`Geometry: 0,0,640x400` at scale 2), so physical pixels
  would have to be reconstructed by multiplying back up. The JSON carries the
  mode size and the scale as separate fields, which is the pair `Screen` is
  defined in. `scale` is KWin's own factor, matching what the GNOME member
  already reports; this output's EDID physical size reads 0x0mm, so no DPI
  can be computed from it.

### Changed

- **`Element.actions` now documents that the vocabulary is per-platform**,
  where it previously warned only that the *order* differs. Measured on
  Windows 10 (19045) against Notepad: every push button reads
  `['do default action', 'invoke']` and none anywhere reads `click`; a menu
  item reads `['collapse', 'do default action', 'expand', 'invoke']`. So
  `if "click" in element.actions` is a branch that takes a different route
  there. Aliasing the read side to at-spi's words was considered and
  rejected: these names are a read-back that the recorder's
  `ElementRef._CLICK_ACTIONS` already unions both vocabularies against
  deliberately, and that its resolver matches exactly in one place, so a
  rename would break a working downstream rather than fix it. The divergence
  is documented where the caller reads instead.

- **`Screen.scale` now says which quantity it carries, because two
  different ones answer it.** The field was defined as DPI over 96, and
  `win32` and `macos` really do report that — `macos.screens` measures a
  72 DPI virtual display as **0.75**, which is correct for that definition
  and is not a number any compositor would give. Every Wayland member
  reports the compositor's own scale factor instead: Mutter's logical
  layout scale, COSMIC's `wl_output` buffer scale, the sway/Hyprland/niri
  group's, and KWin's through the new `kscreen` member. That is not an
  oversight but the only answer available there — a VM output commonly
  reports a 0x0mm physical size, from which no DPI can be computed. And
  `x11` reports neither, leaving the field 1.0 however the desktop is
  scaled, so a scaled X session is indistinguishable from an unscaled one
  through this API. On ordinary hardware the two quantities coincide closely
  enough that the difference rarely shows, which is why it went unstated;
  they are still not the same question, and the three places that repeated
  the old single definition now agree with the code.

- **`Session.screens()` no longer claims that `screen=` indexes its list.**
  It does not, anywhere: every pointer backend treats coordinates as
  absolute in one desktop-wide space and ignores the argument, and macquartz
  refuses a non-zero value outright. That sentence was the only statement
  about the parameter in the package, and it was wrong in opposite ways on
  Linux (silently the primary output) and macOS (an exception).

## [0.29.0] — 2026-11-25

The cross-platform role audit's fixable findings, in one round: every one of
these is a case where a portable script's `role=` worked on Linux and
silently found nothing — or read back a name nothing could search for — on
Windows or macOS. Platform-specific throughout, so a version carries them
only after live checks on real Windows and macOS desktops.

### Added

- **`Role.POPUP_MENU`, and `Role.MENU_ROLES` to ask for both menu spellings
  in one search.** GTK publishes an opened menu as `menu`; Qt publishes
  `popup menu`, submenus included — two real roles side by side in one
  at-spi2 (2.62.1 lists both), so this is a constant and deliberately not an
  alias group the way `push button`/`button` is: those are one renamed role,
  these are two. The torture fixture's drivers had been accepting both
  spellings by hand, which is exactly the job `MENU_ROLES` takes over.
  `Role.CHOICE_ROLES` now carries both spellings too.

- **`Role.MENU_BAR` and `Role.TOOL_TIP`.** Every backend already produced
  exactly those strings — at-spi natively, `AXMenuBar`/`AXHelpTag` on macOS,
  UIA control types 50010/50022 — but only a raw string could ask for them.
  The same promotion `TABLE_COLUMN_HEADER` earned from a live WinDirStat
  session; `uia.py`'s names-without-constants set shrinks to `calendar` and
  `header`.

### Fixed

- **`type_text("…\r…")` sends Enter on the uinput path instead of raising.**
  `type_text`'s own contract says `\n` and `\r` each send Enter — x11 sends
  Return, win32 sends VK_RETURN — but the uinput character table had `\n`
  and not `\r`, so a CRLF-bearing text (anything carried over from a Windows
  edit, or a recording made there) raised `only ASCII is reachable` on Linux
  where it replayed everywhere else. `\r` now maps to Enter too, so a CRLF
  arrives as two Returns exactly as documented. Proven on Debian: the table
  raised before and answers Enter after, and `type_text("a\r\nb")` types
  `ab` with a blank line between into a live field.

- **`role="dialog"` finds dialogs on Windows.** The exact gap 0.27.0 closed
  on macOS, where which *kind* of toplevel lives in the subrole: UIA has no
  dialog control type, so every Windows dialog read back as a plain `window`
  and a dialog search found nothing. A Window element is now a `dialog` when
  its window class is `#32770` — the class of the Win32 common dialogs (the
  message box, the file/color/font/print pickers) and of every
  DialogBox-created window, modal or not, since a modeless find dialog is
  still a `dialog` on every other backend — or when UIA reports it modal.
  Both directions hold: a dialog search does not return plain windows, and a
  modal is not an answer to `role="window"`. **Managed dialogs needed a read
  from below UIA — measured, then closed:** a WPF `Window.ShowDialog()` and
  a WinForms `Form.ShowDialog()` both report `IsModal` *False* through UIA
  (property and `WindowPattern.CurrentIsModal` alike), so UIA never says a
  managed dialog is one. The backend now also reads the window's own HWND
  (`UIA_NativeWindowHandle` → user32): a window whose **owner is disabled**
  is a dialog — disabling the owner *is* Win32 modality, it is what
  `ShowDialog` and `DialogBox` do — guarded so that only an enabled,
  non-tool-window, actually-owned candidate counts; and a window carrying
  **`WS_EX_DLGMODALFRAME`**, the dialog-frame style a MessageBox wears, is
  one too. The honest residual is an *ownerless* managed modal: it disables
  nothing, blocks only its own thread, and no API anywhere can tell it from
  a window — measured (owner 0, no frame bit, generic class), so it stays
  `window`.

- **`role="password text"` finds password fields on Windows.** An Edit whose
  `IsPassword` is true — the property exists for exactly this distinction —
  now reads and searches as `password text` rather than `entry`, matching
  what the same field publishes on Linux and macOS.

- **`role="toggle button"` finds toggle buttons on Windows.** UIA has one
  Button control type; whether it toggles is a pattern. A Button publishing
  the Toggle pattern is now a `toggle button`, and is no longer an answer to
  a `push button` search — the same two-direction honesty as the dialog.

- **`role="tree item"` finds an outline's rows on macOS.** An `AXRow` inside
  an `AXOutline` is what at-spi and UIA both call a tree item; it read back
  `table row` before, so a tree-walking script found rows on Linux and
  Windows and nothing on a Mac. The third entry in the existing
  container-context table, beside the tab and the list item.

- **`role="table cell"` finds cells on macOS.** `AXCell` had no mapping and
  fell through to the camel-words fallback as `"cell"` — a spelling the
  search side could never ask for. A recording that carries the old
  `role="cell"` still replays, through the bridge below.

- **`role="label"` finds captions on Windows — a behaviour change for
  Windows callers.** at-spi splits static text into `label` (a caption) and
  `text` (a text body); UIA has one Text control type (50020) for both, and
  it used to map to `text`, so a Windows caption read `text` and
  `role="label"` found nothing — the reverse of every other backend, and a
  cross-platform script's `role=Role.LABEL` broke there. Measured on
  Windows 10 across four frameworks: a Win32 STATIC, a WPF TextBlock, a WPF
  Label and a WinForms Label are all control type 50020, and every genuine
  body is Edit (50004 → `entry`) or Document (50030 → `document frame`).
  The Text *pattern* was tried as a caption/body discriminant and measured
  out of the job: UWP TextBlock captions all publish it (twelve of twelve
  across the Settings app), so 50020 is `label` flatly, and `text` has no
  Windows spelling at all — a body is an entry or a document frame, the
  same honest shape as `switch`. (`UIA_IsDialog`, 30174, was measured in
  the same round and declined: it answers True only where the `#32770`
  class already does.) **This changes a read-back:** a Windows caller that
  searched `role="text"` for a caption must now ask `role="label"`, as on
  Linux and macOS — which is the point.

- **A switch is still checkable, an outline row still selects, and a menu's
  checkable entries are back in `options()` — the review round's catches.**
  Three consequences of the role refinements, each fixed with the role it
  followed: macOS `checkable` keyed on the role, so a switch (now `switch`,
  no longer `check box`) silently stopped answering True — it is in the
  checkable set now, reading and writing `kAXValueAttribute` exactly as a
  check box does; the press-is-selection set carried `table row` but not
  `tree item`, so an outline row's `select()` lost its press fallback to a
  typed refusal — the set carries the new name; and `choose()`/`options()`
  on every backend searched `menu item` alone, which walked straight past a
  checkable entry — on Windows because it now reads `check menu item`, and
  on Linux it always had. `Role.MENU_ITEM_ROLES` names the trio and all
  three backends search it in one walk.

- **`role="switch"` finds switches on macOS.** GTK4's `switch` had a Linux
  spelling and nothing elsewhere; a Mac has one — an `AXCheckBox` whose
  subrole is `AXSwitch`, measured on macOS 26 (System Settings, Desktop &
  Dock: eleven switches and a plain checkbox side by side, the subrole the
  only thing between them). It rides the existing window-subrole mechanism,
  so a switch search finds only switches and a check-box search no longer
  returns them. Live: 18 switches found across the Settings panes, all
  reading `switch`, the plain checkboxes still `check box`.

- **`role="check menu item"` finds checkable menu items on Windows.** UIA
  has one MenuItem control type; whether it checks is a pattern. A MenuItem
  publishing the Toggle pattern is now a `check menu item` — measured on
  Windows 10, a WPF `IsCheckable` item answers Toggle whether currently
  checked or not, the stable signal a role needs. Both honest limits were
  measured too: the classic Win32 menu proxy exposes neither Toggle nor
  SelectionItem even on a checked or `MFT_RADIOCHECK` item, so classic
  items stay `menu item` and `radio menu item` has no Windows spelling at
  all; on a Mac every `AXMenuItem` carries the identical attribute set and
  only the mark char differs, which feeds `Element.checked` rather than a
  role.

- **A role a Mac reports is now a role a Mac can search for — acronyms
  included.**
  `Element.role` spells an unmapped AX role out into words (`AXHeading` →
  `heading`, `AXColorWell` → `color well`), but the search side only knew
  the mapping table — so the backend named roles no search could ask for,
  and a script that read a role off a live tree could not find it again. A
  spelling nothing maps is now bridged back to the camel-cased AX name it
  came from. An acronym-cased AX name (`AXHTMLContent` → `html
  content` → `AXHtmlContent`) does not round-trip through the bridge, so
  that case is matched instead against the role each element reads back
  as — the search finds it either way.

## [0.28.0] — 2026-11-24

A minor for one new call: `type_text_naturally()`, the keyboard's counterpart
to `move_mouse_naturally()`. Nothing existing changes behaviour.

### Added

- **`Session.type_text_naturally()` types to a human rhythm.** `type_text`
  sends every character with the same gap after it, which is the right shape
  for filling in a form and the wrong one for the two cases where *how* the
  input arrives is part of the question: a field that reacts to the timing
  rather than only to the result — a search box that debounces on a timer, an
  autocomplete that fires between keystrokes, a validator that runs per
  character — and a take that has to look like a person typed it. An even
  stream either never trips a debounce or trips it identically every time,
  and on screen it reads as a script however good the text is.

  The rate is `wpm`, words per minute at the standard five characters to the
  word, defaulting to 52 — the mean of the largest published keystroke sample
  there is (Dhakal et al., CHI 2018, 136 million keystrokes), the same
  argument `move_mouse_naturally` makes for taking minimum-jerk off the
  shelf rather than inventing a curve. Three terms then shape the time around
  that mean, separate because they are visible separately: `rhythm` for the
  gaps the text and the fingers make unavoidable (longer at word, clause and
  sentence boundaries, longer again when one finger makes both keystrokes,
  shorter on a doubled letter or when the hands alternate), `drift` for the
  rate itself waxing and waning in slow swells across the passage, and
  `jitter` for lognormal scatter on each individual gap.

  **The three are scaled to the duration asked for after being shaped, so the
  mean rate stays what it was set to while the instantaneous rate moves
  around it.** Measured over a 160-character passage at the default: 52.3 WPM
  overall, with twenty-character windows running between 45 and 63. That is
  the property that makes the fluctuation usable rather than merely present —
  `duration=` still means what it says, and a suite's timing does not drift
  because the typing looks human.

  `typos` is the fourth term and the counterpart of `overshoot`: a
  per-character probability of hitting a neighbouring key, noticing it,
  pressing Backspace and typing the right one. **It defaults to 0.0 where
  `overshoot` defaults to 0.04, and the asymmetry is deliberate** — an
  overshot pointer passes over a pixel and comes back, invisible to the
  application, while a typo leaves the field genuinely holding the wrong
  character until the Backspace lands. A per-keystroke listener sees it, and
  a `maxlength` that truncates the slip leaves the Backspace eating a
  character that was meant to stay. On for a take, considered for a test.

  `latency`, `pause` and `seed` mean what they do on the pointer side, down
  to `latency` defaulting to the session's `event_delay` so one knob paces a
  whole script and `seed` defaulting to one derived from the text, so a
  passage replays identically and a test on the rhythm cannot flake. Gaps are
  slept against the moment the first keystroke went out rather than against
  the previous one, so a backend with real per-character cost loses that cost
  from the gaps instead of adding it to the total — `_walk`'s schedule, for
  `_walk`'s reason. `event_delay` is charged nowhere else: per character it
  would flatten exactly what the method exists to shape.

  The QWERTY finger and neighbour tables the rhythm reads are consulted for
  *timing only*, never for which character to send — the characters go to the
  backend's keymap-aware `type_text`, so somebody on Dvorak gets their text
  typed correctly with a rhythm computed for the wrong fingers. That is the
  right way round for the error to fall, and is stated where the table is
  defined.

  `examples/11_natural_typing.py` types a passage and then measures what came
  out, by wrapping `gui.backend.type_text` rather than predicting a schedule:
  overall WPM, the rate over each window of keystrokes, and the five longest
  gaps with what they fell in front of. `--rhythm 0 --drift 0 --jitter 0`
  prints the same tables for an even stream at the same average rate, which is
  the comparison worth running once.

### Documentation

- **`send_keys` now carries its lineage, and the credit that travels with
  it.** The `{}` grammar is not this package's invention: it arrives here
  from X11::GUITest's `SendKeys`, which took it from Win32::GuiTest, whose
  own `SendKeys` was a port of Delphi source code published by Al Williams in
  Dr. Dobb's Journal in 1997. Win32::GuiTest asks that the attribution
  accompany the implementation; three ports later it still does. The note
  also marks what changed on the way — the `#` Meta prefix the original
  escaper omitted, a `)` releasing only what its own `(` added, and a failure
  the desktop causes being a different exception from a failure the string
  causes — and what did not, which is the notation itself.

- **`docs/input.md` no longer argues against something this package ships.**
  Its *On natural-looking paths* section rejected randomised wobble as
  bot-detection evasion that "buys only flakiness", written before
  `move_mouse_naturally` existed and never revisited, so the page and the API
  disagreed. The section now names the seeded exception and the word that
  makes it one, and a new *Typing to a human rhythm* section covers the
  keyboard side with the measured numbers above.

## [0.27.0] — 2026-11-21

A minor for one changed answer: a macOS dialog now reports the `dialog` role
it has everywhere else, where it used to report `window`. Nothing is added or
removed; a script that matched a Mac modal by `role=Role.WINDOW` is the one
thing that has to change, and a script written for any other platform is the
thing that starts working.

### Fixed

- **A Mac dialog is a dialog.** `_AX_ROLES` has mapped `AXDialog` and
  `AXSystemDialog` to `Role.DIALOG` since the backend landed, and nothing ever
  matched either: those names do not arrive as a *role*. Every toplevel an
  application opens has `kAXRoleAttribute` of `AXWindow`, and which kind of
  window it is lives in `kAXSubroleAttribute` — so every modal on a Mac was
  reported as a plain `window`, the same answer the application window behind
  it gives, and `gui.element(role=Role.DIALOG, …)` found nothing at all there.
  Measured on macOS 15.8.1, both sides of it: a dialog raised in the
  logged-in session read `role='AXWindow' subrole='AXSystemDialog'
  title='' roleDescription='system dialog'`, a Terminal window
  `AXWindow`/`AXStandardWindow`. `role` now consults `_AX_SUBROLES` for a
  window, a `dialog` search visits windows (a dialog's own role being
  `AXWindow`, a search that skipped them walked past every modal), and the
  per-element check rejects the windows that are not dialogs — the same shape
  `_AX_PARENT_ROLES` already used for the two roles AX distinguishes only by
  their container, and the same one-extra-read cost, paid only for a window.
  `AXStandardWindow`, `AXFloatingWindow` and an unmapped subrole are all
  still `window`.

  Verified live: `gui.elements(role=Role.DIALOG)` returns the modal where it
  returned nothing, `role=Role.WINDOW` no longer returns it, and
  `pyguitest-recorder`'s resolver — which recognises a toplevel stacked over
  another by exactly this role — now sees one on a Mac.

- **`Element.click(via="pointer")` moves the pointer again on AT-SPI.** It
  could silently do nothing at all. The pointer route tried dogtail's own
  `Node.click()` first and fell back to this session's pointer only when
  dogtail *raised*; measured on a Debian 13 GNOME/Wayland session driving an
  XWayland client, with `x11+atspi` composed and every pointer capability
  reported true:

  ```
  gui.move_mouse(centre); gui.click()   -> the dialog opened
  gui.click_element(element)            -> the dialog opened
  element.click(via="pointer")          -> nothing happened at all
  ```

  The pointer never moved: dogtail's injection went nowhere on that
  compositor and raised nothing, so the second rung was never reached. A rung
  that can fail silently cannot be the one that goes first, so the order is
  now the session's own pointer (`click_by_pointer`, the rung UI Automation
  and AX already end on) and dogtail after it, for a session that cannot
  point at a rectangle — the accessibility half alone, or a compositor
  publishing no `ELEMENT_GEOMETRY`. Every refusal dogtail's rung used to
  translate is still translated there. `via="pointer"` is what a caller asks
  for when the user pathway is the point — `pyguitest-recorder --click-via
  pointer` emits it for that reason — and it was doing nothing on a whole
  class of desktop. Verified live on the same box: all four routes now land.

  **The default ladder was affected too**, which is the wider half of this:
  `Element.click()` falls to the same rung whenever an element publishes no
  clickable action — a label, a Qt entry on at-spi, KDE's QML Kickoff
  entries — so those clicks were going nowhere on that compositor as well.
  Measured after the fix, on an action-less element with the pointer parked
  far away: `click()` left the pointer exactly at the element's centre.

## [0.26.1] — 2026-11-17

### Added

- **`element_at(x, y, pid=…)` answers on a pure Wayland session.** Unscoped,
  a coordinate→element lookup is refused there — a client is never told where
  its windows sit on screen, so the sweep would have to place every toplevel
  and still could not resolve stacking. Scoped to one process, both objections
  go: only that process's toplevels are placed, through the window backend that
  knows their positions (the GNOME Shell extension's geometry, already used for
  `extents()`), and the caller that chose the pid — having placed the window
  with `window_at`, which resolves stacking — has answered the ordering. This
  is what lets a native-Wayland click be named by coordinate at all; the
  recorder uses it to name clicks on GNOME the way it already does on X11. With
  no geometry source to place window-relative rectangles, even a scoped lookup
  is refused. The parameter is accepted and ignored where coordinates are
  trustworthy on their own (X11, Windows, macOS).

  A pid names a process, and a process with a dialog up has two toplevels.
  Where both are placed and both cover the point, the window backend is asked
  which is on top (`window_at`) and only that window's answer stands; where it
  cannot say, the scoped lookup answers None rather than let a small control
  in the rear window beat a large one in front. That check holds even a lone
  placed hit: a dialog whose extents AT-SPI cannot read is skipped, and the
  main window beneath would otherwise answer for a point the dialog covers.
  Windows are told apart by the backend's own `Window`, not by rectangle, so a
  dialog sized and placed exactly over its parent is not mistaken for it. A
  scoped lookup also never places a toplevel by another process's same-sized,
  same-titled window: the title fallback that keeps a sandboxed application
  (bus pid ≠ compositor pid) placeable for `extents()` is held, under a
  scope, to windows the backend attributes to no process at all, which is
  what COSMIC's listing offers. Unscoped on X11, two placed GTK4 windows the
  backend cannot rank still answer by specificity, as they always did.

### Fixed

- **KWin window events are read on the context the service was hosted on.**
  Gio dispatches an exported object's method calls on whatever context was
  thread-default when the bus name was owned, and `window_events()` ran its
  loop and its wake timeout on the *global default* one — so where a caller
  had pushed its own context (this package pushes one around every
  asynchronous AT-SPI action), nothing dispatched the queued `Notify` calls
  at all: a bounded wait returned no events and an unbounded one never
  returned. The context is kept at hosting time and both the loop and the
  timeout run on it. A backend hosting nothing uses the default context, as
  it always did.
- **The KWin script is registered under a constant name, not under its
  own path.** `loadScript(path)` makes the plugin name the file's path, and
  every unload names that — so two installs of this package, or one harness
  deploying it to two directories, registered two names and neither one's
  sweep could see the other's copy: measured on a KDE box, two copies left
  from earlier deployments whose files were already deleted, with every
  window event arriving twice. The two-argument
  `loadScript(path, pluginName)` is used instead, and on Plasma 6 that
  closes the problem at the root rather than merely making it detectable:
  `isScriptLoaded` answers about the name, and a **second load under a name
  already loaded is refused with `-1`**, so two copies of this script cannot
  coexist at all. A load that answers `-1` is now a refusal naming the
  taken name rather than a script id nobody can address. The path is swept
  alongside the name for the upgrade case — a copy left by a version that
  named scripts by their path — and a KWin with no two-argument form falls
  back to the old spelling.
- **A sweep query that times out is no longer read as "no such method".**
  Both came back as a failed call, so either was taken for "nothing can be
  checked on this KWin" and the load went ahead — and since the sweep now
  bounds its own calls, a timeout is the likelier of the two. An
  `UnknownMethod` still keeps the single best-effort unload (an older KWin
  has nothing to ask); a call that timed out or was refused is retried for
  the sweep's budget and then refuses, because the question of whether a
  copy is resident was never answered.
- **A sweep that cannot confirm clearance refuses instead of loading.** The
  pre-load sweep asks KWin whether a copy of the script is still resident,
  and a query that *fails* answers "cannot say". Taken as "nothing left"
  after a copy had already been seen, it let the load proceed on top of a
  producer that may still be there — the duplicate events the sweep exists
  to prevent. Only a query that was never answerable at all keeps the
  old single best-effort unload. The sweep's calls are also bounded by its
  own budget rather than by the proxy's 25-second default, so a KWin whose
  scripting has stopped answering costs a construction two seconds.
- **A failed `kAXWindowsAttribute` read is only retryable when the failure
  is the attempt's.** `-25204` (`kAXErrorCannotComplete`) and `-25200` are
  this attempt failing; `-25205` (the attribute is not published at all),
  `-25212` and `-25202` (a stale element) are facts about the element that
  no retry changes. Reported alike, an unsupported window list sent
  `Session.focus_window` round its retry loop for a refusal it should give
  up on at once.
- **A minimized sibling on the same rectangle is counted as a twin.** The
  window server's half of the AX join's ambiguity check read only the
  *visible* entries, and a minimized window keeps its entry, its bounds and
  its place in `kAXWindowsAttribute`. Where the minimized one's AX frame was
  the only readable one of the pair, it was the candidate the join handed
  back for the visible window's handle — so `close_window` on the visible
  window pressed the minimized one's close button. The count now reads the
  full server list at a window's own layers; helper surfaces and other
  processes stay out of it as before.
- **One window-server snapshot serves both halves of the macOS join.** The
  enumerations are cached for a quarter of a second and the AX title reads
  can outlast that, so the title map could be built against a listing where
  two windows were still on their own rectangles and the windows then built
  from one where they shared it: two handles, one title, which is the
  wrong-document lookup the shared-rectangle count exists to prevent. The
  caller's snapshot is passed in now, so a rectangle counted once cannot
  name two entries in the result.
- **A window write waits for progress on the field it changed.** The
  convergence wait returned as soon as the window server published
  *something* new that agreed with AX within tolerance — and the two halves
  of a frame are published separately, so a resize AX had already taken
  could satisfy a one-point move's wait, leaving the move itself
  unpublished and the next `geometry()` answering the old position.
  Progress is judged on the position for a move and on the size for a
  resize. A write that changes nothing still returns at once.
- **An activation that leaves its application with no visible window is
  refused.** Where the window asked for is minimized or hidden, making its
  application frontmost focuses nothing: the application takes the front
  with nothing on screen and keys reach no window of it.
  `_front_of_application` answers None for that, which fell off the end of
  the method as success — so `focus_window` returned True for a window the
  user cannot see. It now refuses, naming the window and saying to restore
  it first, with the same structural-or-transient type the sibling case
  uses. The grant-ful path had the same hole from the other side, found by
  driving it: `AXRaise` on a minimized window **answers success and leaves
  it minimized** (measured on Sequoia 15.8.1), and an accepted raise
  returned without any further check — so the window's own on-screen field
  is now what settles it, rather than its application's front window, which
  a sibling would satisfy.
- **The KWin bus-name refusal says which failure it was.** A name another
  session holds is answered in about 70ms; a bus that never answers takes
  the whole five-second deadline. Both read "another instance may already
  be running", which sent a caller hunting for a session that was not
  there.
- **An element is no longer placed by a window the ranking cannot tell from
  its neighbour.** Where AT-SPI's own coordinates have to be placed by a
  sibling backend's window list — a native Wayland session, GTK4 anywhere —
  each of an application's frames is paired with the listing that ranks best
  for it: the window carrying the frame's own name first, then the closest
  size. Two windows can rank *equally*, though — same title, same size, two
  documents of one editor — and the first listed then won for both of that
  application's frames, placing one of them by the other's window. For
  `extents()` that is a rectangle hundreds of pixels from the element; for a
  scoped `element_at` it is worse, since both hits then claim the same
  listing and the stacking check reads two windows as one, letting a control
  in the rear window answer for a point in the front one. A tie between
  listings at *different* rectangles is now no placement at all: the element
  keeps its own good window-relative rectangle, and the caller is told the
  window could not be placed rather than handed another window's position. A
  tie whose listings sit at one rectangle still places the frame, since
  either choice places it identically.
- **A modifier an enclosing `send_keys` group still holds is no longer
  released by an inner `)`.** `^(^(a)b)` pressed Control twice and let go
  of it at the inner `)`, so `b` was tapped with nothing held while the
  outer group was still open — the one shape where "release what this
  group added" and "release what is no longer wanted" differ. The same
  modifier nested is now pressed once and held throughout, which also
  stops a second key-down for a key already down, the shape autorepeat has
  to anything watching the stream.
- **A uinput `type_text` whose character key-*up* fails no longer leaves
  that key held.** The unwind released Shift alone, so a write that died
  between the character's press and its release left the character down on
  a device held open for the rest of the session — every later keystroke
  repeating into it. Both are released now, each suppressed on its own:
  sharing one `suppress` let the character's own failing release abort the
  block before Shift was reached, which is the stuck Shift the handler
  exists to prevent. A key whose press never landed is deliberately not
  released, so no client is handed a key-up for a key that was never down.
- **A control that opens a modal dialog is now clickable, and the dialog it
  opens is usable.** `QFileDialog.getSaveFileName` and friends run their own
  event loop *inside* the AT-SPI action handler, and a **synchronous**
  `DoAction` holds the accessibility connection until it replies — which
  that handler cannot do until the dialog closes. Measured on sway against
  the Qt torture fixture, and it was worse than slow: `click()` raised
  dogtail's `ActionNotSupported` ("Did not receive a reply") 12.3s later
  about an action that had just worked, an unrelated read issued meanwhile
  took 11.7s, and once that abandoned call was in place **nothing reached
  the dialog** — not Escape, not typing into its own filename field, not its
  own Cancel button — while reads inside it kept working. The dialog the
  caller had just opened could not be driven or dismissed.

  The action is now dispatched **asynchronously** over the accessibility
  bus (`org.a11y.atspi.Action.DoAction`, addressed from the node's own
  `path` and its application's `bus_name`), so nothing holds the connection.
  Same box, same fixture, after: `click()` returns in 1.5s, an enumeration
  issued while the handler is still running takes 2.6s rather than 11.7s,
  typing reaches the filename field (`untitled.txt` → `z`), the dialog's own
  Cancel closes it, and Escape closes it. The Escape failure that had been
  taken for a compositor flake was this, downstream — which is why it came
  and went with the timing of the abandoned call.

  An error the application answers with inside the settle window still
  raises, so an action a toolkit refuses is reported as before. A reply that
  does not come is the shape of a modal-dialog opener — but also of an
  application that stopped serving AT-SPI after its actions were read — so
  it is left running only once the application answers a bounded liveness
  read over libatspi's own connection; one that will not answer raises
  `BackendCallTimeout`, the hang signal it has always been. `do_action`
  takes the same route as `click`, since a caller naming an action is at
  least as likely to be aiming at a file-chooser menu item. The synchronous
  route remains as a fallback wherever the asynchronous one cannot be built
  (no PyGObject, no reachable bus — a failed attempt is retried after half a
  minute rather than cached for the process — or a node that cannot say
  where it lives), and there it keeps the same no-reply tolerance: a
  no-reply counts as dispatched only if the application still answers. Our
  own bound on the synchronous call still raises, because a call that never
  came back says nothing about whether it was dispatched.

  The route is one thread's at a time: GLib refuses a second thread's push
  of a context another thread holds, and a reply delivered to the refusing
  thread's *previous* context would never be seen by the dispatcher polling
  the shared one — a prompt refusal reported as pending, that is, as
  success. A cached connection that has since closed is redialled rather
  than handed out (Gio refuses every call on it, and the synchronous
  fallback was never reached), a connection attempt that times out is
  cancelled rather than left to finish in the background, and the settle
  loop drains the context after its final wait, so a reply that lands
  during that last sleep is still read.
- **macOS can press `Meta_L`, `Meta_R`, `Prior` and `Next` again.** All four
  are in this package's documented vocabulary — `GUIBackend.KEY_ALIASES`
  expands `{PGU}`/`{PGD}` to `Prior`/`Next`, and the inherited
  `MODIFIER_KEYS` names `Meta_L` for `#` — and all four resolve on X11,
  uinput and Windows. On macOS they were refused, while the keys themselves
  were reachable all along under the backend's own legend names (`pageup`,
  `pagedown`, `command`, `rightcommand`), so `press_key("Prior")` worked on
  three platforms and raised on the fourth. Found by resolving all 45
  documented names against all four backends' translation tables: these were
  the only names a backend refused while already supporting the key. The
  seven that remain refused on macOS — `Break`, `Cancel`, `Insert`, `Menu`,
  `Num_Lock`, `Print`, `Scroll_Lock` — are keys a Mac keyboard does not
  have, where that backend declines rather than aliasing them onto something
  else, and `tests/test_key_vocabulary.py` now pins the whole vocabulary
  against every backend so the next name added cannot quietly skip one.
- **macOS refuses an ambiguous AX window rather than acting on a guess.** A
  window number can only be joined to an AX element by frame, and that is
  not an identity: two windows of one application can share a rectangle
  (two documents opened at the same position, a panel sized to its
  parent). The first match won, so `close_window` could press *a* close
  button and take the neighbour with it. A rectangle shared by two or more
  AX windows is now a typed refusal naming that reason — shared within the
  join's own rounding tolerance, not exactly, since a twin one point off is
  a twin the join cannot tell from the window asked for. The join also
  enumerates afresh before every write instead of trusting a rectangle up to
  a quarter-second old: a window the user or the application had just moved
  was refused with "no AX window matches its handle", or matched a
  neighbour that had since moved onto the stale rectangle.
  `activate_window`'s opportunistic `AXRaise` still falls through to the
  application activation when it cannot be aimed — but that activation
  brings the application's windows forward in the order they already had,
  so if the application's front window afterwards is a *sibling* of the one
  asked for, keys would go there; that is now a refusal naming the sibling
  and why the raise was unavailable, rather than a return the caller reads
  as success. Its type follows the cause: no grant, a shared rectangle or no
  AX window behind the handle are structural, so `CapabilityUnsupported`,
  which `Session.focus_window` treats as final; AX *refusing* a raise it was
  aimed with (`kAXErrorCannotComplete`, the application busy or not
  answering) is this attempt failing, so a plain `PyGUITestError` that
  `focus_window` retries as it did before the check existed. A
  `kAXWindowsAttribute` read that *fails* — the same `kAXErrorCannotComplete`
  from an application busy in its own handler — is now that second kind too:
  it had been collapsed into "no AX window matches its handle", which made a
  transient read failure a permanent refusal and so returned `focus_window`
  False at once for a focus that would have worked a moment later. Only a
  read that succeeded and named no matching window still refuses for good,
  and `move_window`, `resize_window`, `minimize_window` and `close_window`
  draw the same line.
  The ambiguity is also counted on the window server's side, which is the
  half AX cannot answer for: a lone AX candidate is only unambiguous if it
  is plausible for *one* of the process's windows. Two documents on one
  rectangle where AX will not read one of their frames leave a single
  readable candidate — the other document's — and it was handed back for
  either handle, so `close_window` pressed the wrong document's close button
  and `move_window` moved the wrong window. Re-enumerating cannot help there,
  since both handles really are at that one rectangle; a candidate as close
  to another visible window of the same process as it is to this handle's is
  refused the same way a pair of AX twins is. The activation
  drops the window caches before matching, as the other writes do: matched
  against a quarter-second-old listing, the raise could be aimed at a
  neighbour that had since moved onto the asked-for rectangle, and the raise
  having "worked" then skipped the front-window check that would have caught
  it. A single-window application passes the check as it always did.
  The read side had the same ambiguity: `active_window()` over two TextEdit
  documents moved onto each other answered the front one's handle under the
  *rear* one's title, because the window list is keyed by rectangle and the
  last AX window enumerated named both. A rectangle two or more of a
  process's AX windows report — titled or not — now contributes no AX title
  at all, and each entry falls back to its own `kCGWindowName`: the right
  name per window where the Screen Recording grant supplies it, an empty
  string otherwise, and never the neighbour's. Handles were always right;
  a title is now either right or absent, which is what `windows()` has
  promised all along. That count is taken on the window server's side as
  well: a rectangle AX saw one window at because the other's frame would
  not read is a rectangle the server still lists two handles at, and the
  readable window's title was then given to both. Keys two visible entries
  share take no AX title either, counted over the same filter `windows()`
  lists by, so a helper surface behind a window does not cost it its name.
- **macOS `move_window` and `resize_window` wait for the window server to
  catch up.** An AX position or size write returns once the application has
  applied it, and AX reads the new frame back at once — CoreGraphics does
  not. Measured on Sequoia 15.8 over ten alternating moves of a TextEdit
  window: right after the write returned, the window server still held the
  *old* rectangle in eight rounds of ten, agreeing with AX 10–49ms later.
  In that gap `geometry()` read straight after `move_window()` answered the
  rectangle the move was meant to leave behind, and `resize_window()` right
  after `move_window()` — the ordinary way to place a window — was refused
  with "no AX window matches its handle", because the join matched the
  fresh CoreGraphics rectangle against AX frames that had all moved on.
  A write AX accepted is now followed by a wait that ends the moment the
  two agree, bounded at half a second; the common case costs one or two
  enumerations. Agreement is judged against the rectangle the window server
  held *before* the write, not just against AX: the two are compared with a
  two-point tolerance, because both report whole points and a window's
  frame rounds, so a move of a point or two would otherwise have "agreed"
  with the stale rectangle it was meant to leave and returned at once. A
  write that changes nothing still returns without waiting.
- **sway no longer reports a refused command as success.** Every command
  carries a per-command success flag, and one aimed at a window that has
  since gone answers `success: false` with `"No matching node."` — a reply
  the socket transport handed back and every caller discarded. A
  `close_window` on a vanished window looked exactly like a close. A
  refusal now raises: `WindowNotFound` for the stale handle that spelling
  always means here, `PyGUITestError` otherwise. The check covers all six
  operations that go through `_command`, and the CLI transport is left
  alone because `swaymsg` exits non-zero and already raises.
- **Windows tells a refused post from a dead window.** `PostMessageW`
  answering zero does not say why, and the reasons are opposite: an
  unelevated process posting `WM_CLOSE` to a window at a higher integrity
  level is refused by UIPI with `ERROR_ACCESS_DENIED` — a live window and
  a permission problem, reported until now as `WindowNotFound`, which sent
  callers hunting for a fresher handle. The last error is read now:
  `PermissionRequired` for access denied, `WindowNotFound` for an invalid
  handle, and `PyGUITestError` naming the code for anything else.
- **The KWin events backend waits to *own* its bus name before touching
  KWin.** Gio fires `bus_acquired` as soon as the session-bus connection is
  up — before `RequestName` has been sent — and only afterwards reports the
  outcome, as `name_acquired` or, for a name another session already holds,
  `name_lost`. Construction returned on the first of those, so a second
  session in another process came up believing it owned the name; with the
  pre-load sweep below, it then unloaded the live session's script. The
  verdict is waited for now, and a name already held raises at once instead
  of after the five-second wait. The wait is bounded by a GLib timeout
  source attached to the context it iterates, not by a clock read between
  iterations: a blocking iteration cannot be interrupted by one, so a
  `RequestName` whose answer never came — a wedged bus daemon — blocked
  construction for as long as the bus stayed quiet. And it iterates the
  *thread-default* context, which is where Gio delivers these callbacks and
  which is not the global default one when a caller has pushed its own (this
  package pushes one around every asynchronous AT-SPI action).
- **A KWin script that loads but then fails to start is unloaded again.**
  Only the closer returned at the end of `_load_and_run_script` unloads
  one, and it is never created when that function raises — so a failure
  *after* `loadScript` (the script proxy refused, `run` refused) left the
  script resident in the compositor for the life of the session with
  nothing holding a handle to it. The original failure still surfaces.
- **Every copy of a predecessor's KWin script is swept, not just the
  first.** `unloadScript` removes *one* script matching the plugin name per
  call, so two sessions killed outright left two copies and the sweep
  before the load cleared one of them — the new script then ran on top of a
  survivor and every window event arrived twice, which is the bug the sweep
  exists to prevent. The sweep now unloads and re-asks `isScriptLoaded`
  until KWin says none is left, bounded at two seconds, and refuses the
  session naming the leftover rather than adding another producer to a pile
  it could not clear. A KWin that will not answer `isScriptLoaded` gets the
  single best-effort unload it always did.
- `tests/test_docs.py`'s tag check skipped a git that fails but not a git
  that cannot be launched: `check=False` does not suppress a
  launch error, so an archived source tree with no git installed failed
  the run instead of skipping an optional check.

### Documentation

- **`Session`'s documented constructor no longer lists `self`.** The
  signature was taken off the unbound `__init__`, which lists it as a
  required argument and contradicted the parameter table right below it.
- **`quote_for_type` no longer offers `type_text` as the exact-text
  escape.** `type_text` sends `\r` and `\n` as Enter too — `_CONTROL_VK`
  on win32, `_CONTROL_KEYSYMS` on x11, because a control character is a
  command there rather than text — so CRLF arrives as two Enters by that
  route as well. Nothing here types a line break as a literal character;
  the docstring now says to normalise to LF and why there is no way round
  it. (The review that found this scoped it to Windows; it is both.)
- `docs/getting-started.md` said the `atspi` extra adds "elements, and
  input". It is `dogtail`: the element tree only, which is what the very
  next paragraph and the README both already said. Input comes from a CLI
  tool, `uinput` or `eiinput`.
- `docs/getting-started.md` used "tier-6" on its install line, four pages
  before anything defines a tier — the only definition being a generated
  table in `api.md`. It now glosses the scale where a newcomer first meets
  it: a tier says how portable a capability is, and tier 6 means
  deliberately prevented rather than merely missing.
- `docs/getting-started.md` now **shows** the `pyguitest` and
  `pyguitest doctor` outputs it was only describing — abridged from one
  real GNOME/Xwayland session and labeled as such, so a newcomer can tell
  whether what they are seeing is the expected shape.
- `docs/getting-started.md` gained first-script walkthroughs for
  **Windows** (Notepad: launch, type, `close_window`, answer the
  *Save changes?* prompt through its own button) and **macOS** (TextEdit:
  launch by bundle name, find the window by pid because a document-based
  app titles it after the document). Both were run live exactly as printed
  before being printed — the Windows one from the interactive session via a
  Scheduled Task, the macOS one on Sequoia — closing the review note that
  the onboarding was Linux-only.
- `docs/getting-started.md`'s "Drive something" script needs a window to
  drive and said so nowhere, so pasting it verbatim waited ten seconds and
  raised `WindowNotFound`. It now points at `examples/04_drive_an_editor.py`,
  which launches one.
- **`maximize_window` no longer tells callers that Windows moves the
  keyboard focus.** `SW_MAXIMIZE` is documented to activate the window it
  maximizes, with no non-activating spelling, and three docstrings recorded
  that as a Windows-only side effect to work around — one of them advising
  a re-focus afterwards. Driven on a live interactive desktop it does not
  happen: three trials maximizing one window while another held the
  foreground, sampled at 0.1s, 1s and 3s, left the foreground unchanged in
  all nine samples with `IsZoomed` true in all three. Another application's
  window is the only kind pyguitest maximizes, and cross-process activation
  is what Windows' foreground rules refuse. The docstrings now record the
  measurement and say to depend on neither direction. No behaviour change —
  nothing in the code or the suite relied on the claim.

## [0.26.0] — 2026-11-13

A minor, for the new public API: `close_window`, `maximize_window`/
`is_window_maximized`, `drag_element`, and the `expect_enabled`/
`expect_disabled`/`expect_value` trio. One behaviour change besides:
`focused()` and `focus_tracking_works()` no longer raise
`CapabilityUnsupported` on a session with no element backend — they answer
`None`/`False` instead, as their docstrings already promised.

### Added

- **`close_window(window)` — ask the window manager to close one window
  gracefully, with `Capability.WINDOW_CLOSE`.** The route that leaves the
  application its say, which `Application.stop()` cannot: an editor with
  unsaved work answers with its "Save changes?" dialog instead of going
  away, so both directions become testable — that a clean window really
  closes (`wait_window_close`), and that a dirty one really prompts
  (`expect_window`). Served on X11 (`_NET_CLOSE_WINDOW`, so the manager
  forwards it as `WM_DELETE_WINDOW`), Windows (`WM_CLOSE`, posted rather
  than sent so a prompting application cannot block the caller), macOS
  (pressing the window's own AX close button, behind the Accessibility
  grant like the other AX window writes), COSMIC (the toplevel manager's
  `close` request, bound since the backend's first day and now surfaced),
  sway (`kill` — the graceful xdg close, despite the name), Hyprland
  (`closewindow`, with the Lua spelling the daemon itself enumerates), niri
  (`CloseWindow` — its first window write beyond resize and activate, since
  niri has no minimize but does have close), KWin (`kdotool windowclose`),
  and GNOME (a new `CloseWindow` method in the pyguitest-window-control
  extension; the backend probes for it at connect the way it probes
  `CaptureWindow`, so an older installed extension simply never advertises
  the capability). The composite routes it to the member that issued the
  window's handle, like every other window operation. The extension's
  `version-name` moves to `0.6.0-close-maximize` — the string that tells an
  installed build from the one gnome-shell is still running, which matters
  here more than usual: an old loaded copy loses the two new capabilities
  *silently* (the probes degrade quietly by design), so the refusal message
  and `version-name` are what say "log out and back in".
- **`maximize_window(window)` / `is_window_maximized(window)` — maximize,
  restore, and read the state back, with `Capability.WINDOW_MAXIMIZE`.**
  `minimize_window` had no counterpart for the other direction of growth,
  and `WINDOW_STATE` reads only minimized and activated, so the maximized
  state was unwritable and unreadable both. One message maximizes both axes
  on X11 (`_NET_WM_STATE` naming both MAXIMIZED atoms, so there is no
  half-maximized intermediate state — and the read demands both atoms, so a
  window tiled to one edge is honestly not "maximized"); Windows pairs
  `ShowWindow(SW_MAXIMIZE)` with an `IsZoomed` read-back exactly as
  minimize does with `IsIconic`; COSMIC uses the toplevel manager's
  `set_maximized`/`unset_maximized` and reads the state array the
  compositor already pushes; GNOME gains `MaximizeWindow`/
  `IsWindowMaximized` extension methods (probed at connect like
  CloseWindow, and bridging Mutter's two maximize-API eras inside the
  extension). Deliberately withheld where the concept does not exist
  rather than approximated: a tiling compositor's layout owns every
  window's size (sway, Hyprland, niri), macOS zoom is a fit-to-content
  rather than a maximize, and kdotool's own documentation lists the
  maximize properties as missing with no state read.
- **`drag_element(source, target)` — the element form of `drag`.** `click` and
  `double_click` already had element forms that read each rectangle fresh;
  drag was coordinate-only, leaving a caller to read `extents()` on both ends
  and do the centre-point arithmetic by hand. Both endpoints are now locators,
  read fresh each call, and every keyword argument is `drag`'s.
- **`expect_enabled` / `expect_disabled` / `expect_value` complete the
  `expect_*` family.** `expect_enabled` is the common synchronisation case a
  Save button that enables only once a form validates otherwise hand-rolled as
  `wait_until(lambda: gui.button("Save").enabled)`, losing the family's
  two-phase `ElementNotFound`-then-`AssertionError` diagnostics. `expect_value`
  is the numeric counterpart of `expect_text` for a slider, spinner or
  progress bar.

### Fixed

- **A hung AT-SPI read no longer wedges `windows()`.** `windows()` read a
  frame's `roleName`/`name` and its application's `name` as bare dogtail
  attribute accesses, bypassing the `BackendCallTimeout` bound every other
  AT-SPI round trip in the backend uses — so the GhostBSD-class hang that
  bound exists for could freeze `windows()`, and with it `active_window`,
  `find_windows`, `wait_for_window`, `is_window_open` and `refresh_window`,
  with no timeout and no recovery. Those reads are now bounded like their
  siblings.
- **`focus_tracking_works()` and `focused()` answer instead of raising on a
  session with no element backend.** Both fell through to an unguarded
  whole-desktop `elements()` scan, which raised `CapabilityUnsupported` on a
  session that serves no `ELEMENT_TREE` (e.g. KDE via `kdotool` + `uinput`,
  no AT-SPI) — breaking the very probe callers are told to ask before
  depending on focus. `focused()` returns `None` and `focus_tracking_works()`
  returns `False` there now, as their docstrings promise. One visible
  ripple: `capture_on_failure` on such a session now writes a
  `-focused.json` recording "no focused element" (`null`) where it used to
  record the attempt as an error — the bundle gained a file and lost an
  error field there.
- **`CapabilitySet`'s set operators refuse a non-set operand cleanly.**
  `gui.capabilities | ["x"]` raised a confusing `'NotImplementedType' object
  is not iterable` instead of the builtin's `unsupported operand type(s)`
  `TypeError`; the forward operators now guard the operand as the reflected
  ones already did.
- **`expect_checked` no longer calls an unknown state "unchecked".** Where a
  toolkit publishes no checked state (`Element.checked` is `None`, on Windows
  and macOS), the failure message read "expected X to be unchecked, but it is
  unchecked"; it now says the state is unknown. The `expect_*` failure
  messages also name the role when the lookup gave no name, rather than
  printing "expected None …".
- **`capture_on_failure` artifacts no longer overwrite each other within one
  second.** The filename carried a one-second timestamp, so two failures of
  the same assertion in the same second collided; a per-bundle serial makes
  each unique.
- **Windows `window_events()` no longer leaks its hook and pump thread on a
  failed seed.** The `windows()` call that seeds the known-window set sat
  between a successful `SetWinEventHook` install and the teardown block, so a
  raise there left the system-wide hooks installed and the daemon pump thread
  running for the life of the process; the seed is inside the teardown now.
- **A keymap with an unnamed modifier index no longer drops a higher named
  one.** `xkb`'s modifier decode walked `range(len(mod_names))`, which stops
  short when a NULL-named index leaves a hole below a named modifier — so a
  character needing that modifier could be typed without it. It walks the real
  modifier indices now.
- **A per-window screenshot prefers the member that issued the window.** On
  COSMIC + XWayland an x11-issued window was captured through the
  higher-priority WINDOW_CAPTURE provider's whole-output crop, baking in
  whatever occluded it, where the issuing member's own per-window grab reads
  the window un-occluded — the same "prefer the issuer" rule the window
  operations already follow.
- **A per-window screenshot re-homes the handle before measuring it.** The
  rectangle-plus-crop route asks `_geometry_of` for the window's bounds, and
  its fallback — the branch taken when the window's own member serves no
  WINDOW_GEOMETRY — handed the provider the original handle rather than
  re-homing it the way every other cross-backend window call does. On a
  session whose window list comes from a WINDOW_EVENTS-only member
  (`kwinevents` paired with `x11`, no kdotool installed), `screenshot
  (window=…)` reached `X11Backend.geometry()` with a KWin UUID string and
  died inside python-xlib with a bare `AttributeError` — the exact crash
  class `_issuer` exists to prevent. A raw handle is still left alone, since
  only its caller knows whose namespace it came from.
- **`press_key`/`tap_key` accept the keypad, the brackets and `Page_Up` on
  uinput.** The backend translates X11 keysym names — the spelling this
  package documents — into evdev's, and the table was missing three families
  that other backends accept: `Page_Up`/`Page_Down` (X11's own aliases for
  `Prior`/`Next`, and the spelling `docs/input.md`'s key-name table teaches),
  `bracketleft`/`bracketright`/`period`, and the whole keypad
  (`KP_Add` … `KP_9`). Each raised `unknown key name` here while the
  identical call worked on X11, Windows and macOS, so a script written from
  the documentation died on the one Linux backend that needs no X server.
- **A uinput `type_text` that dies mid-character no longer leaves Shift
  held.** The Shift for a capital was pressed, the character written, and
  Shift released with nothing unwinding the press if the character's own
  write raised in between. The device is held open for the session, so the
  kernel kept Shift logically down for every later keystroke — the rest of
  the run typing capitals and symbols, with nothing raised to say why. Same
  invariant, and the same deliberate not-a-`finally` shape, as
  `Session.drag` and `send_keys`. Verified against a real kernel device
  rather than a mock: on Ubuntu 26.10 (GNOME/Wayland) the write for the
  shifted character was made to fail against a live uinput device, and the
  kernel's own key state for that device — `EVIOCGKEY`, not anything
  pyguitest reports about itself — showed Shift back up afterwards, where
  without the unwind it showed Shift still held.
- **`close()` on the libei backend attempts every step.** The four teardown
  steps ran bare, so a device whose EIS connection had already gone away
  server-side — a compositor restart mid-run, the commonest way
  `stop_emulating()` raises — skipped the keymap's fd and the portal
  `Session.Close()` below it, stranding the approved input-injection grant
  in xdg-desktop-portal until the process exited. Every step now runs and
  the first failure is raised once they all have. Verified against a real
  approved grant, which needs a consent dialog and so a human at the box:
  on Ubuntu 26.10 (GNOME/Wayland), with emulation actually started and
  `stop_emulating` made to raise, the portal's `Session.Close()` was still
  called and the injected `RuntimeError` was the one raised.
- **A Ctrl-C while waiting for input capture no longer leaves the pointer
  diverted.** Verified on a real InputCapture session on Ubuntu 26.10,
  again from the box: interrupting the wait left `disable()` called and
  re-raised the `KeyboardInterrupt`.
  `wait_for_pointer_activation` sits in a main loop until someone
  physically crosses a barrier, which makes interrupting it the expected way
  out rather than an exotic one — and the `PortalError` clauses could not
  catch that, so capture stayed enabled and the barriers stayed armed after
  the test was abandoned. Guarded with the same `BaseException` reach the
  `eiinput` constructor already uses for its own long wait.
- **A capture session COSMIC stops is reported, not waited out.**
  `ext_image_copy_capture_session_v1.stopped` was unhandled in the
  buffer-constraint negotiation, where no frame object exists yet to carry a
  `failed` event — so a window that closed as `capture(window=…)` started
  left the loop waiting for a message that was never coming, surfacing ten
  seconds later as a bare socket timeout naming nothing.
- **A nested `send_keys` group no longer releases its parent's modifier.**
  The held modifiers were one flat list and any `)` released all of it, so
  `send_keys("^(+(l)x)")` -- Ctrl+Shift+l, then Ctrl+x -- tapped `x` with
  nothing held at all: the inner `)` let go of Shift *and* Ctrl. Each `(`
  now records the depth it opened at and its `)` releases exactly what it
  added. The docstring's own `^(+(l))` example never showed this, because
  with nothing between the two `)` an early release looks identical, which
  is why the existing test could not catch it either. An unmatched `)`
  still releases everything, as it always has.
- **`quote_for_type` round-trips a carriage return.** `\r` is not
  `send_keys` syntax, so it passed through unescaped -- and then raised
  `ValueError("no static key mapping")`, because the shared character table
  carried `\n` and `\t` and not `\r`. The documented
  `send_keys(quote_for_type(text))` therefore broke on any text with
  Windows line endings, with an error the contract did not list (it names
  `&` as its one exception). `\r` now maps to Return like `\n`, matching
  what X11Backend's own table has always done; a CRLF sends two Returns,
  since both characters are line endings and dropping one would silently
  edit the caller's text.
- **A `wait_*` call no longer overshoots its own timeout.** `_poll_until`
  checked the deadline before sleeping and then slept the full `interval`,
  so the last pass ran over by up to one interval: `timeout=0.05` with
  `interval=1.0` blocked for a full second, twenty times the bound it was
  given. The sleep is clamped to what is left, the way the sibling
  `_in_event_slices` already clamped its slice. Every public method built
  on the helper inherits the fix -- `wait_until`, `wait_for_element`,
  `wait_until_gone`, `wait_for_file`, `wait_for_process`,
  `wait_window_close` and `wait_for_window`'s polling branch.
- **`wait_for_process` can report a match at pid 0.** The poll loop decided
  "found" by truthiness, and a pid of `0` is falsy -- so Windows' System
  Idle Process, which `CreateToolhelp32Snapshot` enumerates like any other,
  matched on every single poll and still timed out reporting `None`,
  indistinguishable from a process that never started.
- **`{PAUSE}` with no number raises instead of doing nothing.** It set a
  flag that nothing consumed, so the call pressed nothing, waited for
  nothing and said nothing -- the one malformed `{}` construct in the
  grammar that was swallowed rather than reported. `{PAUSE TAB}`, which
  silently dropped the pause and tapped Tab, raises too.
- **`{PAUSE 0}` is a no-op rather than an error about repeat counts.** The
  non-positive guard ran before the code knew whether the number was a
  pause or a repeat, so a zero-length pause was refused as a "non-positive
  repeat count" -- an accurate complaint about the wrong thing, pointing a
  caller at counts when they had written a pause.
- **`pyguitest inspect` no longer prints an unknown checked state as
  "unchecked".** `Element.checked`/`.selected` are `bool | None`, and
  `None` means the toolkit published no state at all -- which Windows UIA
  and macOS AX both do for a control that is checkable by role. The tree
  dump collapsed it into `[unchecked]`, showing a confirmed-looking state
  nobody had read; it now says `checked unknown`. The same
  collapse-of-None-into-False that `expect_checked`'s failure message was
  rewritten to stop making.
- **`doctor`'s keymap-unsafe warning is no longer suppressed by a tool it
  cannot use.** The guard asked `tools.best(INPUT_TOOLS,
  keymap_safe_only=True)`, which calls `discover()` with its defaults and
  so performs no compositor filtering -- a strictly larger set than the
  list the note itself names. On a GNOME/Mutter Wayland session with
  `wtype` and `ydotool` both installed, the usable set is `('ydotool',)`
  and is keymap-unsafe, but `best()` answered `wtype`: installed,
  keymap-safe, and excluded from that session by its own
  `compositors={"wlroots","cosmic"}`. So the warning stayed silent in
  exactly the session where it is true, and where a reader trusting `wtype`
  gets a tool that types nothing at all. The question is now asked of the
  same filtered set the note reports.
- **A handle from another backend is no longer reported as a vanished
  window.** Every X11 failure shared one sentence: a window that really had
  been destroyed makes Xlib raise, and "window is gone" is right for it --
  but a handle from another backend's namespace (a KWin UUID string, a GNOME
  Shell stable_sequence integer) is not a window object at all, so the
  failure is an `AttributeError` for an Xlib method it does not have. Calling
  that "window is gone" described a window that was on screen the whole time,
  and leaked python-xlib's own type error into the message. Found live on KDE
  Wayland with the members forced to `kwinevents` + `x11`:
  `screenshot(window=...)` on a native Wayland window answered "window is
  gone: 'str' object has no attribute 'get_geometry'". It now says it is not
  an X11 window handle, names the type, and points at the real cause -- X11
  does not see native Wayland windows at all, so there is nothing for the
  composite's re-homing to re-home onto either.
- **`move_window`/`resize_window` ask as a user action, not as the
  application.** `_NET_MOVERESIZE_WINDOW` carried EWMH source indication 1
  ("the application itself"), which §9.11 expressly lets a window manager
  treat differently from a request made on a user's behalf — demote, reorder
  or ignore. It was the one request in the X11 backend still claiming that;
  `close_window` and `maximize_window` already send 2, for the reason
  `close_window`'s docstring spells out.
- **A mid-construction failure in the KWin events backend releases the bus
  name.** `_host_service()` claims `org.pyguitest.KWinEvents` and exports
  the object before the KWin script is loaded, and a script that fails to
  load is a documented reason construction raises. Nothing could release the
  name afterwards — `close()` is never reached on an object no caller was
  handed — and because it was claimed without `DO_NOT_QUEUE`, a later
  `connect()` in the same process queued behind the abandoned ownership and
  then timed out blaming "another instance", which was this process all
  along.
- **UI Automation's desktop element is asked for safely.**
  `GetRootElement()` was the one COM call in the backend left unwrapped, so
  an RPC failure to an out-of-process provider came out of `root_element()`
  and `find_elements()` as a raw `COMError` rather than the typed refusal
  every other call in that module translates it into.
- **A clipboard holding non-UTF-8 bytes raises this package's own error.**
  The selection is whatever the last application put there, and a legacy
  X11 application's Latin-1 text decodes to nothing: `subprocess` raised a
  bare `UnicodeDecodeError` from inside the strict decode, breaking the
  module's contract that a clipboard failure arrives as a `PyGUITestError`.
  Still strict rather than lossy — handing back mojibake would leave
  `assert_clipboard` comparing against a silently mangled string.

- Tests now pin the argument guards that were documented and unexercised:
  `click_via`'s refusal of an unknown route (and acceptance of the three
  real ones), `glide`'s negative duration and non-positive rate, `drag`'s
  negative settle, `find_windows` refusing to match every window, and
  `elements` refusing a `Window` as a container. Each fails when its guard
  is removed. Argument validation is the easiest thing to delete by
  accident and the hardest to notice gone: every sane input still works.

- **A negative repeat count in `send_keys` was pressed as a key.**
  `{a -1}` reached the key-name branch instead of the count branch, because
  the gate was `token.isdigit()` and that is False for `"-1"` — so the
  token was handed to the backend as a key called `-1`, surfacing as
  `ValueError: unknown key name '-1'`, which blames the key vocabulary for
  a malformed count. It also left `count`'s own "non-positive repeat count"
  guard reachable by a literal zero alone. A signed integer now counts as
  numeric, so `{a -1}` is refused the way `{a 0}` always was, and
  `{PAUSE n}` refuses a negative n rather than reaching `wait()` with a
  negative number of seconds. Found by writing tests for the grammar edges
  the reference had just started promising.

### Documentation

- **`examples/07_keys_and_pointer.py` could not run.** It sent
  `"hello{SPACE}world"`, and `SPACE` is not a key name: the shared aliases
  spell it `{SPC}`/`{SPA}`, win32's longer spellings do not include it, and
  it is not an X11 keysym name either. `send_keys` does not reject an
  unknown brace name — it hands the name to the backend — so the line
  raised `ValueError: unknown key name 'SPACE'` on X11 and on Windows,
  working only on uinput, whose own table happens to map it through to
  `KEY_SPACE`. Now `{SPC}`, and `tests/test_docs.py` checks every brace
  name in every shipped example and doc against the aliases and the keysym
  table, so a name no backend can resolve cannot ship again.
- **The `{}` key aliases were documented nowhere.** `send_keys` named
  `KEY_ALIASES`, a name that appeared in no document, so the only way to
  learn the forty-eight abbreviations was to read `backends/base.py`.
  `docs/api.md` now has a **Key names** section, generated from
  `GUIBackend.KEY_ALIASES`/`MODIFIER_KEYS` so it cannot drift, listing
  every alias against the key it names, every modifier prefix, and the two
  per-platform differences that were previously stated as flat facts: `#`
  is the `Meta_L` keysym on the Unix backends rather than Super (`{LSK}`/
  `{RSK}` are Super), and `&` does not exist on macOS, where
  `MacquartzBackend` has no such modifier and types a literal ampersand
  instead.
- **`send_keys`'s grammar was missing most of itself.** Now documented:
  that groups nest and a `)` releases exactly what its own `(` added (with
  `^(+(l)x)` as the example, where the old `^(+(l))` could not show it
  because nothing sits between the two `)`); that `{PAUSE n}`'s number is
  required, `{PAUSE}` and `{PAUSE TAB}` raising rather than waiting for
  nothing, and `{PAUSE 0}` being a legal no-op; that `\r` sends Enter and
  `\t` sends Tab; that a repeat count works on any key or character and
  must be positive; and what a bare `(...)`, an unmatched `)`, and an
  unclosed group at the end of a string each do.
- **`quote_for_type` promised a round trip it does not make.** Its contract
  read "sends `text` literally", but whitespace is neither escaped nor
  literal: `\n` and `\r` each send Enter and `\t` sends Tab, so text with
  Windows line endings sends *two* Returns per break (`"a\r\nb"` arrives as
  a, Enter, Enter, b) and a tab arrives as a focus change. The docstring
  now says so and points at `type_text` for text that must arrive exactly
  as written.
- **`wait_for_window` listed the wrong set of event-driven backends.** It
  named `win32`, GNOME Shell, KWin, sway and niri, omitting COSMIC — which
  declares `WINDOW_EVENTS` and implements both `window_events` and
  `wait_for_window`, and which api.md's own capability table already
  listed. The docs claimed polling on Pop!_OS where there is notification.
- **The six convenience locators never said they raise.** `button`,
  `text_field`, `dropdown`, `checkbox`, `menu_item` and `link` show a
  return type of `Element` and delegate to `element()`, which raises
  `ElementNotFound` — stated in `element()`'s docstring and in none of
  theirs, inviting `if gui.button("Save"):`. Each now says it, and
  `require()` names the `CapabilityUnsupported` it raises, which the call
  api.md's opening example puts on its second line had never done.
- **The two `expect_*` default deadlines differ, and nothing said so.**
  `expect_element` and `expect_window` default to `timeout=None` and wait
  indefinitely, matching the `wait_*` calls they wrap; the six
  state-checking expectations default to five seconds. So an element that
  never appears hangs a run where a value that never settles fails. Both
  docstrings and the new group blurb now say it.
- **`docs/api.md` was discarding documentation it already had.** Its
  "Other" bucket held twenty-seven of the hundred `Session` members,
  including the whole `expect_*` family scattered alphabetically between
  `is_window_cursor` and `row_values`; there is now an **Expectations**
  group and every member sits in a named section, "Other" being empty.
  Eight `Environment` fields were missing from the page altogether —
  `session_type` and `compositor` among them, which getting-started.md
  tells a reader to look at — because a dataclass field with no
  class-level default is invisible to `inspect.getmembers`. Nineteen more
  carried PEP 257 attribute docstrings that the generator threw away,
  leaving opaque names (`has_wgc`, `has_listen_event`, `dpi_awareness`)
  against empty cells. Class bodies were dropped in favour of the summary
  line alone, so `Window`'s own warning that `handle` is backend-private
  and that a stale X11 id can silently address a different window reached
  no page. And each exception got one line, so `CapabilityUnsupported`'s
  `.capability`/`.backend`/`.reason`/`.hint` — the attributes its docstring
  calls "the intended pattern for test suites spanning several desktops" —
  were undocumented, as was `PermissionRequired` being a *subclass* of it,
  which decides whether `except CapabilityUnsupported` quietly turns a
  missing grant into a skip.
- **The reference now documents every public name it names.** Added:
  `CapabilitySet`'s own `by_tier`/`missing`/`report`, which a reader
  holding `gui.capabilities` could not find; a **Session object** section
  carrying the constructor's `event_delay`/`key_delay`/`click_via`
  parameters and the four readable instance attributes, none of which the
  page had (an attribute assigned in `__init__` is not a class member, so
  nothing enumerated them); a **Helper modules** section for
  `pyguitest.inspect`, `pyguitest.compat` and the three `pyguitest.session`
  probes, each a public `__all__` that appeared nowhere; and `Role`'s three
  `*_ROLES` groups, which sat in the flat list of role names where a reader
  would take `WINDOW_ROLES` for a role and pass it to `element(role=...)`.
- **Every table row says something.** Thirty-six rows named a field and
  then left the description blank — `has_input_group`, `uinput_writable`,
  `session_type`, `Window.handle`, `ImageMatch.score` among them. All now
  carry PEP 257 attribute docstrings in their class bodies; `Window` and
  `Screen` grew bare annotations to hang them on, which add no class
  attribute and so cannot clash with `__slots__`.
- `tests/test_api_docs.py` gained the checks the byte-comparison cannot
  make: no row may have an empty description, there may be no catch-all
  "Other" section, and every public `Session` member must appear in exactly
  one group. All three fail when the defect they describe is put back.
- `docs/recipes.md`'s one-line grammar summary omitted `&`, `~`, nesting
  groups, repeat counts and `{PAUSE}`, and now links the **Key names**
  section instead of half-listing it.
- **`click_via`'s whole reference entry was "Returns `str`".** Its
  docstring said "see `__init__`", which the reference does not render, so
  the three legal routes (`"action"`, `"pointer"`, `"auto"`) and the
  `ValueError` on anything else were documented nowhere a reader looks.
  Both now live on the property itself.
- **Five calls raised exceptions their docstrings never named**: `glide`
  (`ValueError` on a negative `duration` or a non-positive `rate`), `drag`
  (`ValueError` on a negative `settle`), `find_windows` (`ValueError` with
  no filter at all), `elements` (`TypeError` when `within` is a Window
  rather than an Element) and `wait_for_idle` (`PyGUITestError` where the
  clock is coarser than `interval`).
- Two `Environment` fields pointed at private helpers a reader cannot
  follow — `macos_version` at `_darwin_version`, `foreground_is_elevated`
  at its own probe — and now state the fact instead.
- `docs/input.md` told readers to run `pyguitest report`, a subcommand that
  does not exist — the capability report runs on the bare `pyguitest`
  invocation.
- `docs/ai-assistants.md`'s title-matching rule recommended `app_id=` for a
  set of calls that included `window_element`, which takes only a title.
- `docs/developers/structure.md`'s backend tree had drifted five files
  behind the directory (macos, macquartz, clipboard, inputcapture,
  kwinevents).
- The `## [0.20.2]` section had no link-reference footer and `[0.21.0]`'s
  compare range skipped it. `## [0.15.1]` had the same pair of defects —
  no footer, and `[0.16.0]` comparing from `v0.15.0` straight past it — so
  the diff attributed to 0.16.0 covered 0.15.1's changes too.
- `docs/validation.md` gains the dated record of the WINDOW_CLOSE /
  WINDOW_MAXIMIZE live runs across the fleet.

## [0.25.0] — 2026-11-10

A minor rather than a patch, by the same rule 0.24.0 applied: behaviour a
script can see. macOS `activate_window()`'s refusal changed exception type —
a script catching `CapabilityUnsupported` around it must catch
`PyGUITestError` now — and `HandshakeRefusalWarning` is a new exported name.

### Fixed

- **A compositor that refuses the handshake no longer crashes `connect()` on
  COSMIC.** 0.24.0 taught the COSMIC connection to surface `wl_display.error`
  as a typed `PyGUITestError` — the right loud answer on an established
  connection, but `connect_cosmic()`'s best-effort probe only expected
  `OSError`-family failures, so a compositor answering the *handshake* with a
  protocol error escaped every caller built to fall back quietly, and the
  socket was left open on the way out. The probe now treats that refusal as
  "no backend here", closes the socket, keeps the compositor's own sentence
  as a `HandshakeRefusalWarning` (new, exported, filterable like
  `CaptureFallbackWarning`), and lets detection continue.
- **`minimize_window(window=w)` routes to the issuing backend too.** The
  0.24.0 window-routing fix only engaged when the window was passed
  positionally; the keyword spelling fell back to plain capability routing
  and could hand a backend a handle it cannot read — the exact bug the fix
  closed. The keyword spelling is now folded into the positional slot before
  routing, for every window-argument operation.
- **macOS `activate_window()`'s refusal is retryable again.** The 0.24.0
  change that made a failed application activation raise chose
  `CapabilityUnsupported` — the one type `Session.focus_window` treats as
  "asking is impossible" and gives up on after a single attempt. A window
  server declining to make an application frontmost right now is the
  transient, focus-stealing-prevention-shaped failure the retry loop exists
  to out-wait, so that refusal is now a plain `PyGUITestError`, matching what
  Windows raises for a foreground contest — while a window the server lists
  no owning process for keeps the fast-fail, since no retry can conjure an
  application to activate. `focus_window` also pauses briefly between failed
  attempts now; back-to-back retries inside the same millisecond out-waited
  nothing.
- **A `minimize_window`/`activate_window` that is the first call on a COSMIC
  window from the event path no longer raises spuriously.** A window handed
  back by `wait_for_window`/`window_events` carries no COSMIC management
  handle until a sync binds one, so a management call before any
  `windows()`/`geometry()` raised `WindowNotFound` for a window that was
  open and listed. The bind is now triggered on demand. (Found during this
  release's live validation on Pop!_OS.)

## [0.24.0] — 2026-11-07

A minor rather than a patch, because behaviour changes that a script can
see. Two are worth reading before upgrading:

- **`wait_for_window` now answers with the same window `find_window` does**
  when several share a title -- the last of `windows()`, not the first -- on
  every event-driven backend. A script relying on the old answer on GNOME,
  COSMIC, sway, Hyprland, niri or KWin gets a different window.
- **macOS `activate_window()` now raises** where it used to return having
  only raised the window: the application activation is what decides
  success, because that is what decides where keyboard input goes.

And one that is breaking for a caller who passed them positionally:
`ExternalTool`'s flags and `discover`'s filters are keyword-only, so a
mistake that used to put one flag's value in another field is now a
`TypeError`. The first three positional arguments of `ExternalTool` are
unchanged.

A review-backlog pass: every unresolved CodeRabbit finding across this
repository's pull-request history, triaged against current code and fixed
where it was still real. Grouped by what a caller would notice.

### Fixed

- **`wait_for_window` and `find_window` named different windows when two
  shared a title.** `Session.find_window` is documented as the *topmost*
  match ("last of `windows()` wins") and the polling path honours it, but
  the event-driven fast path returned the *first* match on
  `gnomeshell`, `cosmic`, the sway/Hyprland/niri window backends and
  `kwinevents` — only `win32` had adopted the rule. So the two calls
  disagreed about which window one title meant, which is the collision
  `find_window` itself was fixed for.
- **A window operation could be routed to a member that cannot read its
  handle.** `CompositeBackend` forces a window-*listing* member to be one
  that can also place windows, which left `minimize_window` and
  `resize_window` routed by plain priority: on COSMIC with XWayland present
  the list comes from `x11` and the minimize went to `cosmic`, which cannot
  read an Xlib handle and raised `WindowNotFound` for a window that was open
  and listed. niri has the same shape for `resize_window`. A window
  operation now prefers the member that issued the window, and a window from
  an events-only member is re-homed to the provider rather than refused.
- **An event wait could spin.** `_in_event_slices` started its next attempt
  immediately when a backend's event stream ended early — a compositor
  restart, or `swaymsg` closing its socket — so `timeout=None` became a busy
  loop that looked like a hang. The unused part of each slice is now slept
  out.
- **`Application.restart()` could die on a broken pipe.** Closing a buffered
  `stdin` flushes it, after `stop()` has killed the only reader, so a caller
  that wrote without flushing got a `BrokenPipeError` from the middle of the
  cleanup: `stdout`/`stderr` left open and no replacement launched.
- **macOS `activate_window()` reported success when only the raise worked.**
  The method's own documentation calls that the dangerous outcome — the
  window looks activated to every query this package can make and keyboard
  input still goes elsewhere — and the success gate accepted it anyway. The
  application activation now decides, and the refusal says whether the
  window was raised.
- **`PackagedAppProcess.wait(timeout=0)` never asked the kernel.** The
  deadline check ran before the first wait, so `Application.stop(timeout=0)`
  reported "still running" for a process that had exited and `restart()`
  then refused to relaunch. The handle is now queried once, clamped to 0 ms,
  before the deadline is consulted.
- **macOS `select()` could clear what it selected.** A radio button with no
  `AXSelected` and no `AXPress` was clicked, and the click wrote `not
  checked` — so choosing an already-selected option cleared it. A tab
  publishing only a writable `AXValue` had no value route at all after
  0.23.0 read its role in context. Both now take a value write that *sets*
  rather than toggles; a check box still toggles.
- **macOS `element_at` could answer from a covered window.** When the
  front-most window was identified and its own hit test declined the point,
  the system-wide call ran anyway — and it carries no stacking order, so it
  could name an element behind the window that had just said no.
- **COSMIC window rectangles went stale when an output moved.** The output
  origin was added when the toplevel geometry arrived, so a monitor moved in
  the display settings left every window on it offset by the difference —
  and that rectangle is what hit-testing and `click_element` use.
- **COSMIC discarded `wl_display.error`.** A protocol error names the
  object, a code and a message, and all three were dropped unread; the
  failure then surfaced as the generic closed-connection `OSError`.
- **macquartz released a button with another button's click count.** Only
  the most recent press was remembered, so with two buttons held the release
  of the first carried the wrong count — and a double-click is usually
  handled on release.
- **`portal.get_clipboard()` swallowed `BackendUnavailable`.** It is a
  `PyGUITestError`, so a dead Clipboard interface was recorded as "this MIME
  type was refused", every remaining type was tried against it, and the
  caller got a generic "could not be read as text".
- **The AT-SPI combo-box setter reported a found option as missing.**
  dogtail's `combovalue` looks the option up and *then* clicks it, so a
  failed click was reported as "no option named X" — a diagnosis pointing at
  the caller's string instead of the widget that refused.
- **`HyprlandCLI.dispatch` reported a missing `hyprctl` as a refusal.**
  `FileNotFoundError` is an `OSError`, so it came back as the daemon's reply
  text and `_checked` said "hyprland refused" for a request that never ran.
- **`pyguitest migrate` could pass without scanning everything.** A Perl
  file it could not read was named on stderr and skipped, and the exit
  status — which is what a CI gate reads — ignored it.
- **`Session.click_via` is validated where it is set.** A misspelling used
  to be found by the first element click that took the session default,
  which is a long way from the line that made it.
- **`CapabilitySet`'s reflected operators refuse a non-set operand.**
  `frozenset(other)` accepts any iterable, so `["x"] | caps` came back a
  `CapabilitySet` where the builtin raises `TypeError`.
- **`ExternalTool`'s flags and `discover`'s filters are keyword-only.**
  Three fields had been inserted ahead of existing ones, each shifting a
  positional slot, so a downstream positional caller could have one flag's
  value land in another's field silently. The first three positional
  arguments are unchanged.
- **UIA's control-view condition is normalised.** A NULL COM interface
  pointer is not `None`, so it survived the `is not None` guard and reached
  `CreateAndCondition`, where a search that should have fallen back to the
  raw view raised instead.
- **The GNOME Shell extension no longer leaks a reserved temp file.** A
  failure from `close()` after `create()` succeeded left a 0600
  `.<stem>.<uuid>.tmp` beside the destination, which no caller knew to
  discard.

### Documentation

- Generated signatures in `docs/api.md` now carry the `*` separator.
  Every keyword-only parameter was rendered as positional, so the documented
  `find_window(title, app_id, pid)` was three positional arguments where the
  real call takes one and a copied line raised `TypeError`.
- `Session.expect_checked` no longer advises testing `Element.checked` for
  `None` as a portable guard: AT-SPI answers a real bool for every element,
  so on Linux "publishes no checked state" and "unchecked" are the same
  answer, and `expect_checked(checked=False)` can pass against a toolkit that
  never reported it. The transition is what to assert there.
- The macOS permission claims in the README, `getting-started.md`,
  `install.md` and `ai-assistants.md` said *every* capability is gated on a
  grant. Window listing, geometry and activation, the screen list and the
  pointer position are not: CoreGraphics answers them with nothing granted.
- `run_app` says it blocks, and points at `start_app` for a GUI launch.
- Corrected or scoped: the portal clipboard's missing PRIMARY selection, the
  Linux input routes that need no prerequisite at all (X11/XTest, `wtype`),
  the Windows guidance for comparing `app.pid` against the window list
  (`pyguitest inspect` reports no pids) and the one case where an activated
  packaged app is adopted without being owned, `Application.restart()`'s
  behaviour with a mutable `command`, `move_mouse_naturally`'s event bound
  (the overshoot adds three points the old formula left out), the
  final-leg-only overshoot in `examples/10_natural_mouse.py`,
  `GetMousePos`'s three-value list context in the migration table, the
  README's stale macOS torture-test status, niri's status in
  `validation.md`, the Mutter XTest failure count, the pointer probe's
  at-least-one assertion, the TCC comparison, the 0.22.1 summary against the
  `request` option it adds, and `unittest discover`'s actual reason for
  skipping `06_a_real_test.py`.

### Internal

- CI: the advisory newest-ruff/mypy job runs its format and type steps even
  when `ruff check` fails, which is the drift it exists to report; the
  publish job requires a tag *push* rather than any ref that looks like one.
- `scripts/pre-commit-test.sh` checks for `dbus-daemon` before requiring the
  portal tests not to skip — dbusmock starts a private bus whether or not
  the shell has one, so its absence was reported as a failing check.
- Cross-page link fragments are checked by `tests/test_docs.py`: a renamed
  heading broke every link into it from another page while the suite stayed
  green.
- `examples/06_a_real_test.py` guards `TEXT_ENTRY` before typing, and
  `examples/_natural_motion_validate.py` no longer raises before it can
  report a failure when no motion events arrive.

## [0.23.0] — 2026-11-06

A minor rather than a patch because `Element.role` answers differently on
macOS: two AX roles are now read in the context of their container, so a Qt
tab reports `page tab` where it reported `radio button`, and a Qt list row
reports `list item` where it reported `table row`. Code that matched the old
spelling has to accept the new one — `pyguitest-torture-test`'s macOS driver
is the known case, and it now accepts either.

Everything here came out of replaying one recorded script across seven
desktops; the measurements are in `docs/validation.md`.

### Fixed

- **Keystrokes other than typed text did nothing on COSMIC.** `wtype` claims
  `KEY_EVENT` and `TEXT_ENTRY`, and composition order put it ahead of
  `uinput`, so it served both. Its typing does reach an application there —
  its *named keys* do not: `wtype -k Return` exits zero and nothing receives
  it. A recorded Return was therefore lost in silence, with a backend that
  could have sent it sitting unused in the same composite. `ExternalTool`
  grew `withheld_on` for this: on COSMIC `wtype` keeps `TEXT_ENTRY`, which is
  the only keymap-safe way to type there, and gives up its claim on
  `KEY_EVENT` so `uinput` serves it. Measured before and after on the same
  box: a `set_text` followed by Return committed nothing at any delay, and
  commits reliably now. wlroots is unaffected — the same call works there,
  which is why this is per-compositor rather than a change to the tool's
  capabilities.

- **`role="page tab"` and `role="list item"` matched nothing on macOS.** AX
  publishes a tab as an `AXRadioButton` inside an `AXTabGroup` and a list row
  as an `AXRow` inside an `AXList`, with no subrole on either to tell it from
  an ordinary radio button or table row — measured; both subroles are empty.
  `_AX_PARENT_ROLES` reads those two in the context of their parent, so they
  report the names every other backend uses, and a search for either no
  longer returns the other. The cost is one parent read, and only for an
  element whose own role is one of those two.

- **A Qt list row on macOS had no accessible name at all.** The `AXRow`
  publishes an empty title, description *and* value, while the text a person
  reads sits on an `AXStaticText` child — so a row plainly visible on screen
  could not be found by its own name. `Element.name` falls back to its cells'
  text for a row that names nothing itself.

- **`Element.select()` on macOS refused the controls it was most needed
  for.** It wrote `kAXSelectedAttribute` and raised where none was published
  — which is every Qt tab, and a Qt list row publishes no press either. For
  the roles whose activation *is* their selection (page tab, list item, table
  row, radio button) it now ends at `click()`, which already knows to try
  `AXPress`, then a value write, then the selected write, then the element's
  rectangle. A push button still refuses: clicking one is not selecting it.

Together these take a recorded script from driving three of six controls on
macOS to all six, and from five of six to all six on COSMIC.

## 0.22.1 — 2026-11-06 (never released; shipped in 0.23.0)

This version was written up but never tagged or published. Everything
below first reached users in 0.23.0, so `pip install pyguitest==0.22.1`
has never resolved and the entry is kept only for the record.

A patch: no call is added or removed, and no signature changes. What changes
is which backends a plain `connect()` composes on macOS, and it changes
because the old answer was a defect. One new knob comes with it -- the
`request` backend option below, which is how the behaviour the `opt_in` flag
used to guard stays reachable -- so "no API" means no new *call*, not no new
option.

### Fixed

- **macOS input injection reaches a plain `connect()`.** `macquartz` was
  registered `opt_in`, so automatic composition skipped it -- and it is the
  only input backend on that platform. A session opened without naming
  backends therefore reported no `KEY_EVENT`, `POINTER_BUTTON`,
  `POINTER_MOVE`, `POINTER_SCROLL` or `TEXT_ENTRY` at all, on the one
  platform of the three whose input backend was left out of automatic
  composition: `win32` and the Linux `input`/`pointer` backends are all
  composed by default. Anything that typed or clicked on a Mac had to know
  to write `connect(backend=["macquartz", "macos"])` first, and every script
  pyguitest-recorder generates opens a plain `connect()` and then declares
  what it needs with `gui.require(...)` -- so each one raised
  `CapabilityUnsupported` on its first statement and drove nothing.

  The flag was there because the constructor *asked* for the PostEvent
  grant, which is exactly what `register`'s `opt_in` reserves it for. That
  request now lives behind a `request` option
  (`connect(backend="macquartz", backend_options={"request": True})`),
  which is how `macos` has always gated the Accessibility grant -- ADR 004
  §4's preflight/prompt split spelled as an option rather than as a registry
  flag. Constructing asks for nothing, and `capabilities` reads
  `CGPreflightPostEventAccess`, the non-prompting form, live. So the two
  macOS backends now follow one rule instead of two, and automatic
  composition has no side effect left to guard against.

  A machine that has not granted PostEvent is refused exactly as clearly as
  before: the preflight says no, `capabilities` is empty, and `require()`
  names the capability rather than letting an injected event go quietly
  nowhere. Verified on macOS 26.7 (Tahoe): a plain `connect()` now composes
  `macos+macquartz+capture:screencapture+clipboard:pbcopy` and reports the
  input capabilities, and a recorder-generated script that previously failed
  on its first statement now runs.


## [0.22.0] — 2026-11-05

A minor rather than a patch because `start_app` gains behaviour on two
platforms (a macOS `.app` bundle and a Windows packaged application each
launch as an application) and the window lookups gain a parameter
(`pid=`). The xkb fix below rode along from what began as a 0.21.1
staging.

### Added

- **`start_app` launches a macOS application bundle as one.** Both ways a
  caller could previously reach for failed, measured live on macOS 26.7
  against TextEdit rather than inferred: the bundle's own binary, exec'd
  directly the way example 04 launches gedit, is SIGKILLed at launch
  (exit status 137, deterministic, no crash report, no window) -- the
  measured shape of launch-constraint enforcement; and `open -a` launches
  the app but hands `Application` a launcher that exits in under a
  second, so `pid` named a dead process, `is_running()` answered False
  under a live window, and `terminate()` left the real application
  untouched (measured: TextEdit outlived it).

  A list command naming a `.app` bundle -- the bundle itself, its own
  `CFBundleExecutable` (any other file inside a bundle is left to Popen:
  launching the whole app in a helper's place would run something the
  caller did not name), or a bare installed-application name that is not
  on PATH (PATH wins, so a real executable named like an app launches
  exactly as before) -- now goes through LaunchServices
  (`NSWorkspace`, a new instance every time, so a copy already running
  elsewhere is not reactivated and handed over), and the returned
  `Application` tracks the application's *real* process. Two documented
  differences remain on that path, both consequences of launchd being the
  parent: `returncode` is 0 for any observed exit, and there are no
  pipes, so of Popen's kwargs only `env=` applies -- anything else raises
  rather than being dropped silently. The new `pyguitest.macapp` module
  carries the mechanism and the full measurements.

- **`start_app` launches a Windows packaged application as one.** The same
  gap in a different costume, measured live on Windows 10 22H2: the
  System32 `calc.exe` is a stub that hands off to the packaged Calculator
  and exits, so the `Application` built on it reported `is_running()`
  False under a live window, a pid matching nothing on screen, and a
  `terminate()` that touched nothing (the Calculator outlived it). A stub
  cannot be told from a real program until it has already exited, so that
  spelling is documented as the trap rather than rerouted on a guess; the
  way out is the application's AUMID — bare
  (`["Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"]`, what
  `Get-StartApps` lists; PATH still wins over the shape, on purpose) or in
  the Explorer spelling (`["shell:AppsFolder\\<AUMID>"]`) — which goes
  through `ActivateApplication`, the API that reports the real process id.

  Windows is more generous to the resulting `Application` than macOS was:
  process handles for non-children are waitable and carry the real exit
  code, so `returncode` is the application's actual one (`stop()` on the
  live Calculator returned 1, `TerminateProcess`'s code — measured) with
  no observed-exit sentinel, and `wait()` blocks on the handle rather than
  polling. No Popen kwargs apply, `env=` included (activation offers no
  environment control): any kwarg raises rather than being dropped.

  Two platform behaviours ride along, documented on `pyguitest.winapp`.
  A single-instance packaged app that is *already running* is reactivated
  rather than launched, and this API cannot force a fresh instance — so
  that case raises rather than handing back a process the session did not
  start, which leaving a `with` block would then terminate, closing a
  window the test never opened (`launch_app_id(..., adopt_existing=True)`
  takes it anyway, for a caller who knows the instance is theirs). And a
  *UWP-hosted* packaged app's window belongs to `ApplicationFrameHost.exe`
  rather than to the app's own process — measured: Calculator's window
  carried the frame host's pid — so `pid=` finds nothing for one of those
  and `title` is the filter to use. A packaged full-trust (desktop bridge)
  app owns its windows, where `pid=` works and is the better filter, a
  title being able to collide with another window carrying it. The
  lifecycle calls act on the real app either way.

- **`find_windows`, `find_window`, `wait_for_window` and `expect_window`
  take `pid=`.** The filter to reach for when a window's title is not
  knowable up front -- the ordinary case for a document-based macOS
  application, which titles its window after the *document*: measured,
  a fresh TextEdit's window is "Untitled", so waiting on "TextEdit"
  finds nothing, silently. `wait_for_window(pid=app.pid)` finds it
  regardless of title, which is exactly what the bundle launch above
  makes possible by reporting the real pid. Combines with `title` and
  `app_id` the way those two already combine; like `app_id`, it matches
  nothing on a backend that cannot fill `Window.pid`, rather than
  everything.

### Changed

- **`Application.stop()` bounds the wait after its own `kill()`, and
  answers `None` when the program is still running.** A SIGKILL to a child
  cannot be declined, so the previously unbounded wait was safe for
  everything `start_app` used to return — but the macOS application path
  signals a process this one did not fork, and the kernel can refuse that
  outright (`EPERM`), leaving `stop()` waiting for an exit that was never
  coming. Blocking forever inside cleanup, while an exception is already
  unwinding, is a suite that wedges with no message at all; `None` says so
  instead. `restart()` now raises `PyGUITestError` in that same case rather
  than launching a second instance on top of the one it could not stop,
  which would leave the first orphaned with only the new one reachable.

### Fixed

- **A bundle's own executable named with different capitalisation fell
  through to `Popen`.** The check compared the path's last component against
  `CFBundleExecutable` as text, and APFS volumes are case-insensitive by
  default — so `.../MacOS/textedit` is the very same file the plist calls
  `TextEdit`, and routing it to `Popen` hit precisely the SIGKILL-at-launch
  measured above. The comparison is now `os.path.samefile`, which answers to
  the filesystem rather than to the spelling: every spelling a volume accepts
  resolves, while a genuinely different file — a helper beside the
  executable, a distinct case variant on a case-sensitive volume — stays on
  the `Popen` path, where launching the whole application in its place would
  run something the caller did not name.

- **Bundle detection searched this process's `PATH`, not the one the launch
  would use.** `start_app(["TextEdit"], env=...)` resolves a bare name
  against the `PATH` in `env`, because that is what `Popen` would search —
  so an executable on the caller's own `PATH` now wins over an installed
  application of the same name, which is the PATH-wins rule the detection
  documents, previously inverted whenever `env=` carried a different `PATH`.

- **A macOS bundle launch that timed out could leave an untracked
  application on screen.** LaunchServices offers no way to cancel a launch,
  so a timeout now *disowns* it: the completion handler stays registered and
  terminates an application that arrives after the waiter gave up, rather
  than leaving a window no `Application` will ever close. The handoff is
  taken under a lock, so a completion landing in the same instant as the
  timeout is either returned to the caller or cleaned up — never both, and
  never neither.

- **`BundleProcess` identified its application by pid number alone.** A pid
  the kernel has recycled reads as alive, and `stop()` signals through that
  same check — so a long-held handle to an application that had exited could
  aim SIGTERM at an unrelated process. Identity is now a `kqueue`
  `EVFILT_PROC`/`NOTE_EXIT` registration taken at construction, which the
  kernel binds to *that* process, so the exit it reports is the
  application's own and a recycled pid can never be mistaken for it. Where
  the registration cannot be taken the probe falls back to the pid, and the
  class documents which guarantee is in force.

- **`PackagedAppProcess.wait()` could block forever on a finite timeout.**
  `dwMilliseconds` is a `DWORD` whose "wait forever" sentinel sits inside the
  range a caller can ask for: `timeout=4294967.295` converted to exactly
  `INFINITE`, and anything larger wrapped to a *short* wait that expired
  early. Both silently. Long finite waits are now sliced against a deadline
  tracked in `time.monotonic()`, so the timeout asked for is the one that
  applies.

- **`PackagedAppProcess.terminate()` raised for an application that had
  already exited.** Windows rejects terminating a dead process, which is the
  ordinary outcome when the application exits between the poll and the
  `TerminateProcess` — and raising there meant `Application.stop()` throwing
  while unwinding someone else's exception, replacing the real failure with a
  complaint about an application that had, in fact, stopped. The process is
  re-polled after a failed call, with the original error preserved for one
  that really is still running.

- **Repeated packaged-app activations left COM initialisation unbalanced.**
  Every `CoInitialize` that returns owes a `CoUninitialize`, `S_FALSE`
  included; an `app.restart()` loop added one per iteration and released
  none, which keeps the apartment from ever being torn down. The count is
  now balanced on every path, with the activation manager released before the
  apartment it came from.

- **`xkb.available()` returned `True` on a `libxkbcommon` too old to use.**
  `available()` only checked that `libxkbcommon.so.0` could be `dlopen`ed,
  not that it exports the specific symbols `_bind` wires up — so on
  Fedora 19's `libxkbcommon` 0.3.0 (2013, three years before
  `xkb_keymap_min_keycode` existed), the check passed and `Keymap.__init__`
  crashed with a raw `AttributeError` from deep inside `_bind` instead of
  the `RuntimeError` a caller checking `available()` first already expects.

  `available()` now checks every symbol `_bind` configures via `hasattr`,
  not just the library file itself; `Keymap.__init__` also catches an
  `AttributeError` from `_bind` and re-raises it as the same `RuntimeError`,
  so a caller that constructs one directly without checking `available()`
  first still fails cleanly rather than crashing. Verified live on
  Fedora 19: the 17 real-keymap tests that used to error now skip cleanly,
  and the rest of the suite (2504 tests) is unaffected.

## [0.21.0] — 2026-11-04

Everything here was found by driving a GTK4 (4.24.1) application through
the public API on the fleet — the first GTK4 fixture pyguitest-torture-test
has had — and each fix was then re-run live against it on Debian GNOME,
Pop!_OS/COSMIC, Omarchy/Hyprland and KaOS/niri. The placement work was then
re-measured with a census application that opens every kind of toplevel
GTK3, GTK4 and Qt have (file, message, colour, font and about dialogs, a
plain dialog, a second window, an assistant/wizard, a popup menu) on those
four plus Ubuntu GNOME, Fedora KDE, and X11 under Linux Mint's Cinnamon and
GhostBSD's marco — and finally checked the only way that settles placement,
by clicking at every placed rectangle and asking the control whether the
click arrived (22 of 22 on niri, 21 of 21 on KDE, 19 of 19 on COSMIC, 22
of 22 on Hyprland — the last of those a miss until the uinput fix below,
which that census is what found — and, over the X server's own
rectangles, 27 of 27 on GhostBSD and 17 of 17 on Mint). A minor
rather than a patch because `Element.click()`,
`extents()`, `wait_until_gone()` and the x11 backend's `windows()` and
`active_window()` all answer differently in cases they answered before, and
because `Role` gains members (which is what pins the recorder's `PROFILE`
to this line).

### Added

- **`Role.SWITCH`, `Role.TREE_TABLE` and `Role.LEVEL_BAR`.** The roles a
  GTK4 `GtkSwitch`, `GtkColumnView` and `GtkLevelBar` report, measured live.
  None is an alias of an existing member: Qt has no switch (a `QCheckBox` is
  `check box`), a `GtkColumnView` is GTK's replacement for the deprecated
  `GtkTreeView` yet reports `tree table` rather than `tree`, and its cells
  publish `listitem.scroll-to` rather than `click`/`press`, so code written
  against `tree`'s action-click pattern would find nothing to act on if the
  two were folded together. A level bar is a read-only value display like a
  `progress bar`, but a distinct role with nothing mapping the two.

- **`Element.click()` takes a control's `activate` action as a last resort.**
  Only after every click-like verb (`click`, `press`, `toggle`, `show-menu`)
  has failed to match, and only on a role that is not text-bearing
  (`Role.TEXT_ROLES`). A GTK4 `GtkExpander` publishes `activate` and nothing
  else — no `click`, no `press` — so `click()` fell straight through to the
  coordinate route, and on a session where the toolkit publishes no usable
  screen position either it never drove the control at all; the
  torture-test driver had been routing `do_action("activate")` itself to
  paper over that, which is now gone. The role gate is the point: a plain
  `GtkEntry` publishes `activate` as *its* only action too, and there it
  means "the user pressed Enter", so an entry still takes the coordinate
  route (or refuses, where there is none) rather than silently submitting a
  form on a call that asked for a click. Measured live on all four Wayland
  boxes: the expander opens (`Toggled: More Options = open`), the entry's
  status is untouched.

### Changed

- **`extents()` places an element whose toolkit does not know where its
  window is, instead of believing it.** GTK4 4.24.1, measured live on every
  desktop in the fleet: every one of its AT-SPI nodes — the frame and the
  deepest child alike — reports its *screen* position as `(0, 0)` with a
  correct size, on X11 exactly as on Wayland, while Qt and GTK3 in the same
  X11 session report real positions. Before, that answer was taken at its
  word and every control of such an application was reported at the
  screen's corner, confidently. The same nodes answer truthfully in AT-SPI's
  *window* coordinate type (`Atspi.CoordType.WINDOW`, relative to their own
  toplevel) — measured for GTK3, GTK4 and Qt, under Mutter, KWin, COSMIC,
  Hyprland, niri and X11 — so that is what the backend now reads for an
  application it cannot believe, and adds the toplevel's real screen
  position from the sibling `WINDOW_GEOMETRY` backend (`x11` on such a
  session; `gnomeshell`, `kwin`, `cosmic` on their desktops). The verdict
  is per application and, for every toolkit measured, needs no listing to
  reach: a frame answering `(0, 0)` on screen *and* the same rectangle in
  window coordinates has never been told where it is, and a frame whose two
  rectangles *differ* has — a toolkit can only answer the two coordinate
  types differently by subtracting an origin it was told (GTK3 on X11 puts
  its frame at `(0, -titlebar)` in window coordinates, Qt subtracts the
  toplevel's origin), so its screen answer is believed on that alone. Only a
  frame answering one rectangle for both types, off the origin, is checked
  against every toplevel the sibling lists for its pid, within 50 px, and
  only a real comparison is cached — a window the sibling has not listed yet
  is trusted for now, not for the session. The second rule was added after
  the listing check condemned a sound application on GhostBSD: a GTK3
  assistant the application never titled was missing from the x11 listing
  (see below), the only plausibly-sized toplevel left for its pid was the
  main window 337 px away, and the whole application was placed by that main
  window from then on — the assistant's button reported at `(139, 113)`
  where it sat at `(401, 359)`. The one shape the first rule cannot tell
  from GTK4 is a window genuinely at the screen's corner, and it is placed
  to the same number its raw answer would have been. A session with
  no sibling geometry source is exactly as before. `element_at()` asks such
  an application in window coordinates, with the point moved into them by
  the window's real position, rather than passing it over — the recorder's
  X11 capture resolving a click on a GTK4 window found nothing before.
  Where the sibling lists no window of a plausible size for the frame, the
  answer is `CapabilityUnsupported(ELEMENT_GEOMETRY)` with the element's
  (correct) size and the advice to wait for the window or drive the control
  through its action, not `(0, 0, w, h)` and not `None` (which means the
  element has no rectangle). `geometry()` on such an application's own
  AT-SPI `Window` still answers what the toolkit says.

- **On Wayland, an element in a dialog is placed by the dialog's own
  position, and a client-side-decorated window's by where its content
  starts.** Two placement bugs measured together on GNOME, KDE and COSMIC,
  for GTK3 and Qt alike, by opening every kind of toplevel each toolkit has.
  First, pid names an application, not a window: the sibling backend lists
  a main window and its open dialog under one pid, main window first, and
  every control in the dialog was placed by the main window's position —
  a dialog's OK button came back hundreds of pixels from where it was. The
  sibling's listings are now ranked, a window carrying the frame's own
  title first and then by how closely its size fits the frame's, and a
  listing further than 160 px from the frame's size on either axis is not
  a candidate at all. Two refinements from the census, both for a GTK3
  assistant the application never titled, which on Debian and Ubuntu GNOME
  was placed by the application's main window and reported 41 px off: an
  empty name matches an empty title, so a nameless frame ranks its
  application's untitled window above its titled main window the way a
  named frame ranks the window carrying its name (the fallback for a source
  that lists no pid at all, COSMIC's, still needs a non-empty title, or an
  empty one would match every untitled window on the desktop); and a
  listing wider but shorter than the frame, or narrower but taller, is not
  a candidate whatever the magnitudes — decoration makes a window larger
  than its content on both axes or smaller on both, never one of each, and
  the main window was 41 narrower and 52 taller with a *smaller* misfit
  than the assistant's own listing, 52 off on both axes for Mutter's
  shadow. What that leaves unplaceable, on a source with no pids, is a
  frame the source cannot name: an untitled one, or one whose accessible
  name is not its window title — GTK3's `GtkMessageDialog` reports its
  name as `Question` on COSMIC whatever its title — and there the answer
  is the typed `CapabilityUnsupported`, not a guess. Second, the two sides
  count decorations differently
  and the difference was ignored: a GTK3 client-side-decorated toplevel
  reports itself 52 px bigger than the window Mutter places (its drop
  shadow, content starting at `(26, 23)` inside), a Qt window under Mutter
  is 40 px *smaller* than the compositor's (a server-side titlebar and 1 px
  border), under KWin 28 px (titlebar alone), and GTK4 agrees with the
  compositor exactly. Each shape is now read off the size difference and,
  for a shadow, off where the frame's children start, so a button at
  `(34, 93)` in a GTK3 frame listed at `(750, 438)` is answered at
  `(758, 508)` — the point it is actually drawn at — where it used to be
  answered at `(784, 531)`. The arithmetic is one rule for X11 and Wayland;
  see `_client_inset` in the atspi backend for the four cases and the
  measurements behind each. One correction from the click census: the
  shadow margin read off the children is bounded by *half* the size
  difference, not the whole of it. A `GtkAssistant`'s header panel reports
  no rectangle, so the first child with one was the page's content at
  `(46, 80)`, and clamped to the 52 px difference that placed the button
  30 px too high on niri — a shadow is symmetric or offset downward, never
  toward the top-left, so its near side cannot exceed half, which lands
  the assistant within 4 px and moves no margin measured before (26/23 of
  52, 20 of 40, 45 of 90).

### Fixed

- **On niri, every `move_mouse()` landed at two thirds of its x and three
  quarters of its y.** The uinput device's absolute axes are declared for
  the screen size when it is created, and the wlroots branch of that lookup
  asked only `swaymsg` and `hyprctl` — neither of which a niri desktop has
  — so the device was declared for the 1920x1080 fallback on KaOS's
  1280x800 output and libinput scaled every position onto it. The
  2026-10-14 KaOS validation had recorded `POINTER_MOVE` true, and it was:
  the device was created; no click had been checked. niri's own `Outputs`
  request, the one `screens()` already reads, is now the source, chosen on
  `NIRI_SOCKET` the way the backend itself is. Measured by a sweep of 121
  clicks around a placed dialog button: none arrived before, the centre
  arrives now.

- **A uinput `move_mouse()` to where it last put the pointer was no event
  at all, and on Hyprland the click after it went to the wrong window.**
  The kernel drops an absolute event whose value equals the axis's current
  one before any handler sees it, so writing the same pair again reached
  neither libinput nor the compositor. Most compositors tell a window that
  maps under a stationary pointer that the pointer is there; Hyprland only
  re-picks the surface under the pointer on motion, so a dialog opened
  under the pointer left by the click that cancelled the previous one got
  the next click delivered to the window beneath it. The census was what
  showed it: the one miss on Omarchy, a GTK4 Open dialog's Cancel at the
  exact point the Save dialog's Cancel had just answered, two clicks
  ignored and a third after a one-pixel nudge answered — the same for
  GTK3, and the same sequence on KDE, COSMIC, niri, GNOME and X11
  answering the first click. The backend now steps one pixel aside before
  a repeated position, so every `move_mouse()` is a motion; that also
  covers a pointer moved by another device in between, which the repeated
  write would have left where it was. 22 of 22 on Hyprland after.

- **`NIRI_SOCKET` on its own makes the session a wlroots one, as `SWAYSOCK`
  and `HYPRLAND_INSTANCE_SIGNATURE` already did.** niri on KaOS is started
  by greetd with no `XDG_CURRENT_DESKTOP` and only hands one to the clients
  it spawns, so a `connect()` from an ssh shell — `NIRI_SOCKET` recovered
  from the socket file — reported `compositor other` and composed without
  the niri backend, which is why `extents()` there refused every element
  with "the compositor reports no position" while the compositor was
  happily reporting positions. `pyguitest debug`'s environment block now
  prints `NIRI_SOCKET` beside the other two.

- **The x11 backend's `windows()` lists an untitled window, as `title=""`,
  instead of dropping it.** Its listing was "every toplevel with a title",
  which is not what the base contract (every toplevel currently known) or
  any other backend answers: win32 and the Wayland backends have always
  listed an untitled window as `""`. Measured live on GhostBSD's marco with
  the census application, two whole dialogs were unreachable by everything
  built on the list — `find_windows`, `window_at`, and the placement above,
  which puts an element on screen by the listing of its window. GTK4's
  `Gtk.AlertDialog` sets no WM_NAME at all (and no accessible name), so its
  buttons' `extents()` raised `CapabilityUnsupported`; a GTK3
  `GtkAssistant` the application never titled was placed by the
  application's main window, the only listing left with its pid, and
  reported 262 px off. Both now place correctly on GhostBSD and Mint. The
  root window is still not a toplevel on the tree-walk path (mapped,
  non-override-redirect and nameless, it would otherwise list as a
  screen-sized window under every point), and a window that closes between
  the listing and its title read is still skipped rather than listed as
  untitled — `_title` now tells the two apart.

- **The x11 backend's `active_window()` answers with the toplevel the
  listing knows, not the toolkit's focus child.** GDK3 gives every toplevel
  a mapped 1x1 InputOnly child at (-1, -1) and sets the X input focus on
  *that*, so `XGetInputFocus` answered an untitled, pid-less window nothing
  lists, and `wait_window_focus()` on a GTK3 dialog stayed False for as long
  as the dialog held focus — while the Escape sent on the strength of that
  answer closed the dialog anyway, which is how the torture-test driver
  recorded four "never took keyboard focus" findings per run on GhostBSD's
  marco and Mint's Cinnamon, against Qt's own file, colour and font
  choosers, which are GTK3 dialogs under the `gtk3` platform theme. A
  Qt-drawn dialog focuses its toplevel directly and never showed it. The
  focused window is now climbed to the nearest ancestor the window manager
  lists (`_NET_CLIENT_LIST_STACKING`), or to the child of the root where
  there is no list; the root itself, a popup no manager lists, and an
  ancestry that cannot be read are handed back as they were. Pre-existing
  — 0.20.2 answers the same — and measured on marco: focus on `0x4200008`,
  the InputOnly child of `0x4200007` "Census File", reported as the dialog
  now, and both drivers' Qt runs went from four dialog-focus failures each
  to every control verified. The same InputOnly window is also no longer a
  toplevel on the tree-walk listing path: it is mapped and not
  override-redirect, so without a client list it would have been listed
  beside its parent as a second, untitled window of the same pid.

- **`Role.ALERT` and `Role.FILE_CHOOSER`, and both count as windows.** What
  a message box and a file dialog really publish on the bus, measured live
  on seven desktops: GTK3's `GtkMessageDialog` and Qt's `QMessageBox` are
  `alert`, `GtkFileChooserDialog` (and so Qt's `QFileDialog` on a GTK
  platform theme) is `file chooser` — neither is `dialog`, and GTK4's
  `Gtk.AlertDialog` is a plain `dialog`. Before, `windows()` listed neither,
  so a driver waiting for a Save dialog never saw it, and the walk from a
  control up to its window passed straight through either to the
  application: every control in a Save or message dialog had no window to
  be placed in and its `extents()` were refused on every Wayland desktop.
  Both are in `Role.WINDOW_ROLES` now, and the ascent also stops at an
  application's direct child whatever role it publishes — AT-SPI hangs every
  toplevel straight off its application, so that child *is* the window, for
  roles no toolkit has published yet.

- **`wait_until_gone()` treats a match that is present but no longer visible
  as gone.** Closing a GTK4 popover with Escape leaves the menu's node in
  the tree, `showing` False, for long enough that a 2-second
  `wait_until_gone(role="menu")` had something to find on its first several
  polls and timed out. A caller watching a toast or a spinner disappear
  means "gone from my screen", not "every trace garbage-collected" — and a
  plain `Element`, unlike a `Window`, carries nothing a caller could re-check
  the specific node against anyway. Each match's own `.visible` is read
  rather than passing `visible=` into every backend's `find_elements` for a
  filter nobody asked for; a node that cannot even answer counts as gone,
  the way stale-node reads degrade everywhere else. Measured live: True in
  ~0.13 s on all four boxes.

- **`detect()` says *why* dogtail is unusable when the process has already
  pinned GTK to another version.** `has_dogtail` came from a spec-and-loader
  check that never imports anything, so a test that did
  `gi.require_version("Gtk", "4.0")` before `connect()` kept getting
  `has_dogtail=True` right up to the `ValueError: Namespace Gtk is already
  loaded with version 4.0` that dogtail's own import then raised. It is now
  False there, with a note naming the pinned version and the fix (import GTK
  after `connect(backend=["atspi"])`, or run element automation in a
  separate process) — distinct from the "not installed" note, whose advice
  (install the `atspi` extra) would do nothing for this. Asked through
  `gi.get_required_version`, which is read-only, so finding out does not
  itself pin GTK to 3.0 on a caller that has not yet chosen.

- **The x11 backend's `geometry()`, `window_at()`, `move_window()`/
  `resize_window()` and `capture(window=)` now agree about where a
  client-side-decorated window's own edge is, instead of each answering a
  different rectangle that includes the compositor's translucent drop
  shadow.** A GTK3 or GTK4 toplevel under a compositing window manager on
  X11 (measured on marco) makes its actual X window bigger on every side
  than the window the user sees, and declares the margin itself as
  `_GTK_FRAME_EXTENTS` (`CARDINAL[4]`: left, right, top, bottom) — a fact
  the x11 backend was not reading at all, so `geometry()` answered the
  X window's own, shadow-inflated rectangle, `window_at()` treated a click
  in the shadow as landing inside the window, a `move_window()`/
  `resize_window()` positioned the X window's corner rather than the
  corner the user would recognize as the window's, and a `window=` capture
  included a translucent border around the real content. Measured: an X
  window at `(0, 28, 1024, 716)` with extents `(30, 30, 24, 41)` is really a
  `(30, 52, 964, 651)` window, and all four now agree on that rectangle
  through one shared helper. The property is read fresh on every call,
  never cached: a maximized window has GTK zero its own extents (so the
  whole X window is the answer, correctly), a window launched with no
  compositor running declares no property at all (GTK draws a 1 px solid
  outline *inside* the X window instead of a shadow outside it, so nothing
  needs subtracting), and toggling compositing live is reflected on the
  next read. A margin that would swallow the window entirely — larger than
  the X window itself, which should not happen but is not trusted blindly
  — is ignored rather than producing a negative or inverted rectangle. The
  atspi backend's own placement work above is unaffected: for a GTK4
  toplevel it already computes a zero inset against this backend's
  `geometry()`, which is what made the shadow invisible from the accessible
  tree's own numbers while being very visible to anything that asked the
  X server directly — a driver's `element_at()` for a point just outside
  the visible window, in the shadow, used to find the window's own
  controls; it now correctly finds nothing, or whatever the desktop has
  there.

### Tests

- `wait_until_gone`'s visibility filter, the `activate` fallback and its role
  gate, the per-application coordinate verdict and placement on X11 (a
  toolkit that knows its position trusted without the listing being
  consulted, one that tells the two coordinate types apart believed over a
  listing that would have condemned it, one that knows nothing placed, a
  window genuinely at the origin, decoration tolerance, no geometry source,
  the verdict cached once per pid but the position re-read every call, a
  dialog matched to its own listing among several, title ranking, an
  unlisted application not cached, `element_at` hit-testing in window
  coordinates and leaving out an unplaceable toplevel, Wayland untouched),
  the placement arithmetic on Wayland with each measured shape as its own
  test (CSD shadow, split border, titlebar alone, exact agreement, a
  margin clamped to half the difference, the niri assistant whose header
  has no rectangle, a symmetric fallback, a titlebar the toolkit was told
  about, a file chooser placed by its own listing, size and title ranking,
  a nameless frame ranking its untitled listing over the main window, a
  listing wider-but-shorter refused as a candidate, an empty name matching
  nothing on a pid-less source, an implausible listing refused, a moved
  window followed), the x11 listing of an untitled window on both the EWMH
  and tree-walk paths with the root still left out and a window gone
  between the listing and its title read still skipped, the x11 active
  window climbed from a toplevel's InputOnly focus child (stopping at the
  managed client rather than its reparenting frame, a popup no manager
  lists reported as itself, the child of the root without a client list,
  a tree read failing mid-climb handing back the focused window) and that
  child left out of the tree-walk listing, the two toplevel
  roles in `windows()` and `Role`, the five GTK4 roles and their
  non-aliasing, the dogtail GTK-pin conflict in `detect()`, each of the
  three wlroots compositors' own IPC variable classifying the session on
  its own, the uinput screen size asked of niri over its IPC (a disabled
  output skipped, a two-output layout boxed, a refusal falling back), and
  a repeated uinput position stepping aside first (a different position
  still one motion, the first move to the origin still a motion, the last
  column stepping left) — across `test_session.py`, `test_atspi.py`,
  `test_x11.py`, `test_roles.py`, `test_backends.py`, `test_uinput.py`
  and `test_api.py`.

### Documentation

- **The generated API reference names what a call returns, not only what it
  takes.** 0.20.1 gave every call a Parameters table generated from
  `inspect.signature` so the required/optional split could not drift from
  the code; the return side had no equivalent, so a reader learned it only
  from whatever prose the docstring happened to carry -- present for some
  calls, absent for others, and the thing most worth a table of its own:
  `Element.value`, `Element.visible` and `Application.returncode` are
  exactly the members whose per-platform return shape this project has
  spent real effort getting right and wrong and right again (see 0.20.0
  above). `scripts/gen-api-docs.py` now reads `inspect.signature(fn)
  .return_annotation` the same way it reads parameters, and prints a
  **Returns** line right under the Parameters table for every Session
  method, Element/Application property and method, and module-level
  function -- checked live: all 91 Session methods and its one property,
  all 32 Element members (13 methods and 19 properties, `value` and
  `visible` among them), all 13 Application members (8 methods and 5
  properties, `returncode` among them) and every module-level function
  already carry a return annotation, so nothing here needed a docstring
  change to work. A call whose annotation is `None` gets no line, the
  same way a call with no arguments gets no Parameters table, rather than
  cluttering the page with "Returns `None`" on the 36 of 91 Session
  methods that are side-effect only. One method, `capture_on_failure`,
  returns a private helper class (`_CaptureOnFailure`) that no caller can
  import or is meant to name -- printing it verbatim would read as a
  leaked internal, not documentation
  -- so a return annotation naming any underscore-prefixed type is treated
  the same as no annotation at all and the method's own docstring, which
  already explains the context-manager usage, remains the only place that
  return value is described.

## [0.20.2] — 2026-11-03

### Security

- **The GNOME Shell extension's `CaptureWindow` wrote through a
  caller-supplied path, so a destination naming a symlink had its *target*
  overwritten — by gnome-shell, on behalf of whatever could reach the session
  bus.** The method validates that the path is absolute, which reads like a
  containment check and is not one: it exists because the Shell's working
  directory is not the caller's. Both PNG writers then took that path and
  opened it following symlinks (Cairo's `writeToPNG` on the pre-Mutter-51
  path, GdkPixbuf's `savev` on the current one).

  The image is now written to a randomly named, mode-0600 file beside the
  destination and renamed over it. `rename` replaces a symlink rather than
  following it, so a caller can no longer clobber a file it did not name; the
  temp name is random and created `O_CREAT|O_EXCL`, so nothing can be planted
  at it; and the write became atomic, where a failure partway through used to
  leave a truncated PNG that a caller would read as the screenshot.

  Confining the destination to one directory was the other option and was
  rejected: the caller chooses the path — `backends/gnomeshell.py` hands over
  a `mkstemp` name — so a fixed directory would break every existing caller
  to restrict a path they already control. Validated inside a live GNOME
  Shell 51.1: capture still produces a correct PNG at the window's own
  dimensions, and a capture aimed at a symlink leaves the target's contents
  untouched.

- **The extension's exposure is now documented as measured rather than
  assumed.** It was already stated that anything reaching the session bus can
  capture any window with no prompt; what was missing is that the same
  interface is a *file-write proxy*, and what that means for a confined
  caller. Tested against a real Flatpak sandbox on GNOME Shell 51.1: an app
  is blocked by default and with an ordinary portal-only `--talk-name`, and
  reachable with `--talk-name=org.gnome.Shell` or `--socket=session-bus` —
  permissions Flatpak itself treats as sandbox-weakening. In both reachable
  cases a sandbox that could not see `~/.cache` had a screenshot of another
  application's window written into it.

  The extension cannot refuse such a caller, which is why this is documented
  rather than filtered: Flatpak confines bus access with `xdg-dbus-proxy`,
  and that proxy is a *host* process, so `GetConnectionUnixProcessID` returns
  the proxy's pid rather than the application's and
  `/proc/<pid>/root/.flatpak-info` — the usual way a service recognises a
  sandboxed caller — is absent. Measured directly against `xdg-dbus-proxy
  --filter --talk=org.gnome.Shell`.

- **Added `SECURITY.md`**: a private reporting channel, a threat model that
  separates "this library can control other applications" (the product) from
  "a capability was obtained beyond its authorization" (a vulnerability), and
  the known, deliberate exposures so they need not be re-reported.

- **The extension's `version-name` is now `0.5.0-safewrite`**, up from
  `0.4.0-appid`. Nothing reads it programmatically, but the shell keeps
  running the code it loaded at login, so after this change an installed copy
  and a loaded copy can differ for a whole session — and `version-name` is
  what tells them apart. The older string is still named in the docs and in
  `validate-gnome-extension.sh` as the build that *added* `wm_class` to
  `ListWindows`; that boundary is unaffected by the bump.

### Added

- **`NAMED_ROLES` and `SESSION_CAPABILITIES` are exported.** Both carried
  full public docstrings and `docs/api.md` already referred a reader to
  `NAMED_ROLES` — "`roles` overrides NAMED_ROLES, which documents where the
  default line is drawn" — while neither was in `__all__`, so
  `from pyguitest import *` did not bring them and the generated reference
  had nowhere for that sentence to point. Nothing new becomes reachable:
  `pyguitest.NAMED_ROLES` already worked.

### Fixed

- **The generated API reference described module-level constants defined in
  `__init__.py` with an empty cell.** `gen-api-docs.py`'s `note_for()`
  searched `sys.modules` for names starting with `pyguitest.`, which excludes
  the package root itself — so a constant *defined* in `__init__.py` had no
  candidate module to read its attribute docstring from. `TIERS` hid this by
  living in `capabilities` and merely being imported into `__init__`, where
  the prefix filter found it anyway. The root is now searched too, first,
  which costs nothing: a name only imported there carries no note and the
  existing first-candidate-with-a-note rule moves on.

- **`move_mouse_naturally`'s `rate` is documented as the floor it is.** The
  docstring called it "events per second", which invites reading it as a cap;
  the per-leg floor that guarantees every `via` waypoint is landed on can
  push the total past `duration * rate`. The worst case is many unevenly
  spaced waypoints over a short move, where one leg takes almost the whole
  budget and every other leg still gets its one event: `n` legs emit up to
  `2n+1` against a budget of `n+1`, approaching twice the rate without
  reaching it. No behaviour change — the walk was always correct, and
  landing on every waypoint requires it.

### Tests

- **The extension's JavaScript has automated coverage for the first time.**
  Everything in `extension.js` imports `gi://Shell`, whose typelib ships with
  gnome-shell, so none of it could be loaded off a GNOME machine and
  `scripts/validate-gnome-extension.sh` was the only thing that ever
  exercised it. The write path is now its own module, `safewrite.js`, needing
  only GLib and Gio, and `gnome-shell-extension/safewrite-test.js` drives it
  through `gjs` — the symlink case, the 0600 window before the rename,
  cleanup after a failed write, long and multibyte destination names, and the
  real Cairo and GdkPixbuf write sequences both capture paths use.
  `tests/test_gnomeshell.py` runs it, skipping where `gjs` is absent or the
  extension source is not in the tree (an installed copy, or the sdist, which
  ships only the extension's README).

### CI

- **`ruff` and `mypy` are pinned in the lint job**, with a separate
  `lint-next` job that runs the same checks against the newest releases and
  is allowed to fail. Bare names resolved to whatever shipped that morning,
  so a newly default-on rule or a tightened inference could turn `main` red
  on a commit that changed nothing — and the fix then lands under time
  pressure, which is the worst moment to judge whether a newly-flagged
  pattern is worth fixing.

## [0.20.1] — 2026-11-02

### Fixed

- **`Element.find(role=...)` and `Element.child(role=...)` silently matched
  nothing on a current at-spi2.** Both built a `dogtail.predicate.
  GenericPredicate`, which compares the role asked for against the single
  spelling the bus reports — and at-spi2 renamed `ATSPI_ROLE_PUSH_BUTTON` to
  `ATSPI_ROLE_BUTTON` without changing the integer. So on at-spi2-core 2.62.1
  (Fedora 45), `find(role=Role.PUSH_BUTTON)` returned `[]`, which is not an
  error and says nothing: measured live, `elements(role="push button")` found
  two buttons in a window whose own `frame.find(role="push button")` found
  none, with `is_ancestor_of` confirming they were descendants.

  `roles.spellings()` exists for exactly this rename and the Session-level
  search already went through it — `_build_predicate`'s docstring says it
  *replaced* the `GenericPredicate` call — but `Element.find` was left behind
  on the old one, so the two search layers had drifted onto two matchers and
  only one knew about the rename. Both now use `_build_predicate`, which also
  brings its entry-reported-as-text fallback to the element-scoped search.

  This narrows rather than widens what is asked of dogtail, which matters
  because several versions have to work. Of the two things
  `find_all_descendants` accepts, the plain function is the stable one —
  dogtail checks `isinstance(pred, LambdaType)` and calls it. The predicate
  *object* protocol is what moved: the constructor keyword (`roleName` →
  `role_name`, kept only by a compatibility shim), the method the walk calls
  on it (`matches` → `satisfied_by_node`), and the role spelling it compares
  against. Constructing one meant depending on all three; passing a function
  depends on none. The suite had not caught it because its fake tree models
  only the older spelling; it now asserts the two layers agree per role under
  either spelling, rather than one assertion per role.

- **The clipboard was served by `wl-copy` on sessions with no Wayland at
  all.** `wl-copy` is first in `CLIPBOARD_TOOLS` and was gated on
  `mutter_incompatible` alone, which answers "can this work on GNOME" and
  nothing about whether a Wayland compositor is running. On an X11 session
  under any other compositor — Xfce, i3, MATE, Cinnamon, LXQt, KDE-on-X11 —
  it was therefore selected, every `set_clipboard`/`get_clipboard` failed
  with "Failed to connect to a Wayland server", and `xclip` went untried
  though it was installed and next in line. The fallback loop could not
  recover: construction succeeds, because `wl-copy` is on PATH and answers
  `--version` with no display, and only the read or write fails.

  `doctor` reported `CLIPBOARD` available and "Nothing missing" throughout,
  which is what made it expensive rather than obvious. There is now a
  `wayland_only` flag, the mirror of the existing `x11_only`, set on
  `wl-copy` and passed from both `_clipboard_factory` and the environment
  report; on XWayland both are true, which is right, since both kinds of
  client are reachable there. Asserted as an invariant over the whole group —
  a clipboard tool speaks one display protocol or the other, so exactly one
  of the two flags must be set on each — rather than only on the tool that
  had the bug.

- **`Element.choose()` let dogtail's own `SearchError` escape.** It is a
  plain `Exception`, not a `PyGUITestError`, so the one public call raised a
  catchable error on Windows and macOS (both `ElementNotFound`) and an
  uncatchable dogtail internal on Linux — and a caller following this
  method's own documented advice, catch the failure and print `options()`,
  could not catch it at all. It now raises `ElementNotFound` naming the
  option and listing what the control does offer, chained with `from` so
  dogtail's traceback stays reachable.

- **`Element.checkable` was False for every check box and radio button on
  GTK 3.** It read the `CHECKABLE` state alone, and GTK 3 publishes none:
  measured on GTK 3.24.52 with at-spi2-core 2.62.1, a `Gtk.CheckButton`'s
  whole state set is `ENABLED`, `FOCUSABLE`, `SENSITIVE`, `SHOWING`,
  `VISIBLE` — while `checked` tracked the widget correctly all along. Since
  both `Element.checked` and `Session.expect_checked` tell a caller to read
  `checkable` first on a control they do not know, following that advice
  skipped working checkboxes on the toolkit most Linux applications are
  written in.

  It now falls back to the role (check box, radio button, toggle button,
  check menu item, radio menu item) when no state is published. That list is
  private to the AT-SPI backend rather than a group beside `Role`'s public
  `WINDOW_ROLES`/`TEXT_ROLES`/`CHOICE_ROLES`: those exist for callers to pass
  to `elements(role=...)`, while this is one backend's workaround for one
  toolkit's missing state. Publishing it would have added API surface, and so
  required a minor rather than a patch release — which the recorder's
  `PROFILE` is pinned to. The fallback only widens the answer where the state
  is absent,
  so a toolkit that does publish `CHECKABLE` still decides for itself, and no
  element gains a `checked` value it did not already have — the same shape as
  `expanded`, which reads the state set directly for its own version of this
  problem. `expect_checked`'s docstring now says what the guard does and does
  not rule out.

- **`pyguitest doctor` named window tools that could not drive anything
  here.** `WINDOW_TOOLS` was discovered with no gate at all, unlike the
  capture, input and clipboard groups beside it, so every one of those
  desktops' IPC clients was offered wherever its binary happened to be
  installed. Observed on a Fedora 45 GNOME box with sway installed for
  `scripts/headless-sway-session.sh`: the `tools` line — the one place a
  reader looks to find out what this desktop can do — listed `swaymsg`.
  Each entry now names the compositors it can drive. Family-level, because
  that is the granularity `Compositor` has; `for_compositor` still makes the
  finer distinction where it matters, by each compositor's own environment
  signature rather than by which binaries are present.

### Documentation

- **`docs/api.md` named a capability for almost every call and defined it
  2000 lines away.** *Needs* carried bare names -- `ELEMENT_TREE` and
  thirty-one others -- and the table saying what they mean sat at line 2455
  of a 2590-line page, below every call that needed one. The names are also
  opaque on first read: nothing in `ELEMENT_TREE` says it is the thing that
  lets `gui.button("Save")` find a control by name, or that a desktop with
  no accessibility bridge running does not have it, so every lookup fails
  there while typing and clicking still work. All 103 mentions are now links
  to the 32 rows that define them, and the reading guide says what a
  capability *is* rather than only how to query one.

- **Nothing on the page said which arguments were required.** The index
  table published the whole signature in one cell, which for
  `move_mouse_naturally` is fourteen parameters and 368 characters: a wall
  rather than an answer, and it never revealed that two of those are
  required and twelve have defaults. Each call now carries a Parameters
  table -- name, type, and either the default or **required** -- generated
  from `inspect.signature` so it cannot drift from the code, 98 of them with
  78 required markers. The index shows `move_mouse_naturally(x, y, ...)` and
  links to the full signature, wrapped one parameter per line.

- **`connect()` was documented in one line with no signature at all**,
  despite being the first call in every script, so the arguments that decide
  how a whole run behaves -- which backends, the click strategy, the
  inter-event and inter-key delays -- appeared nowhere on the page. The
  module-level functions now get the same treatment as the methods.

- **Examples where the parameters are the part a reader cannot guess**, added
  to fourteen docstrings: `element` (seven filters, previously twenty words
  of documentation), `drag`, `glide`, `move_mouse_naturally`, `locate_image`,
  `screenshot`, `expect_text`, `expect_checked`, `assert_focused`,
  `wait_until_gone`, `tree_items`, `find_window`, `wait_for_process` and
  `wait_for_idle`. Each shows the optional arguments doing something, since
  an example that restates the summary line earns nothing.

- **Docstring examples are now fenced as Python, and therefore checked.**
  An indented example rendered as an untagged code block, invisible to
  anything looking for a fence and unhighlighted; promoting it also hands it
  to the formatter, which found four existing examples with non-canonical
  spacing. A block only claims to be Python if it actually parses -- several
  indented blocks here are legends rather than code, `send_keys`' `{}`
  grammar among them, and tagging those `python` gave them nonsense
  highlighting. Adjacent example paragraphs merge into one block instead of
  stacking as several.

- `test_docs.py`'s in-page anchor checks accept an explicit `<a id="...">`
  anchor as a link target alongside a heading, which is what the capability
  rows use; a link to one resolves exactly as a heading anchor does.

## [0.20.0] — 2026-10-30

### Fixed

- **The two warning categories the package emits were not exported either.**
  `CaptureFallbackWarning` (a capture tool that is installed, was selected
  and does not work) and `KeymapWarning` (typed text that will not survive
  the session's keyboard layout) are both described in `docs/install.md` as
  things a reader will see, and both carry something a suite would want to
  escalate -- but doing that needs `simplefilter("error", ...)` or
  `-W error::...`, which needs the class, and they were reachable only by
  importing `backends.composite` and `backends.input` directly. Now exported
  and documented, with the same invariant asserted generically for warnings
  as for errors.

- **`focus_window()` abandoned its own retry on the first failure.** The
  retry loop caught every exception and returned False, so one transient
  failure on the first pass consumed the remaining `attempts` -- on the one
  call whose entire purpose is to out-wait a window manager that grants focus
  late. A `BackendCallTimeout` is the real-world instance: a window-manager
  call that hung and was abandoned, which this package has a dedicated
  exception type for precisely because it is worth retrying.

  The two failures are now distinguished. `CapabilityUnsupported` still
  reports False immediately -- asking is impossible, so no number of attempts
  changes the answer, and retrying it would only cost `attempts` identical
  refusals. Everything else continues to the next attempt. The contract is
  unchanged: it still never raises, and still returns False once the attempts
  are exhausted.

- **`CaptureRegionUnsupported` was raised by the library but unreachable by
  callers.** `cosmic` raises it for a well-formed on-screen region its
  per-output capture cannot serve, and the only handler is inside
  `CompositeBackend` -- so a session built on that backend *alone*
  propagated it to a caller who could neither
  `from pyguitest import CaptureRegionUnsupported` nor catch it as
  `CapabilityUnsupported`, since it descends straight from `PyGUITestError`.
  It was also missing from docs/api.md, which builds its Exceptions table
  from `__all__`. Now exported and documented.

  Measured on the COSMIC box rather than inferred, which corrected the
  spelling: `cosmic` is **not** a nameable backend, so
  `connect(backend="cosmic")` raises `BackendUnavailable`. The route in is
  the nameable compositor-window-control family -- `connect(backend=
  "windows")` on a COSMIC session returns a bare `CosmicBackend`, not a
  composite, so nothing sits above it to catch. Triggering the raise itself
  additionally needs a region straddling two outputs, which a single-output
  VM cannot produce; the propagation path is what was measured.

  `tests/test_api.py::TestPublicExports` had three hand-written cases for
  exactly this failure, one per exception previously found missing; naming
  them individually is what let the fourth through. It now asserts the
  invariant generically -- every exception class defined in `pyguitest.errors`
  appears in `pyguitest.__all__` -- so the next one cannot slip.

- **`Element.value` answered dogtail's raw `False` on Linux for every
  control without a Value interface**, where the annotation promises
  `float | None` and the other two backends deliver it. The read passed
  dogtail's answer straight through, and dogtail reports `False` -- not None,
  and not an error -- for anything with no Value interface. Measured on live
  trees on two boxes before the fix: of nineteen roles on a GNOME desktop and
  twenty-eight on a KDE one, only `slider`, `level bar` and `scroll bar` gave
  a float and **every other role gave a bool**, while `uia` and `macos` both
  gave None. The practical cost is that `if element.value is not None:` --
  the guard the annotation invites -- was true for a push button on Linux and
  false for the same button on Windows and macOS, so a portable check for
  "does this control have a position" quietly did the opposite thing per
  platform. Now coerced the way `macos.Element.value` already was: a float
  where the toolkit sent a number, None otherwise, with bools and strings
  excluded even though Python counts `True` as an int -- a ticked check box
  must not read as a position of 1.0.

  **Behaviour change for Linux callers** who relied on the falsey value: the
  answer is now None rather than `False`. Both are falsey, so `if not
  element.value` is unaffected; `element.value == False` and
  `isinstance(element.value, bool)` are not. Nothing inside pyguitest,
  pyguitest-recorder or the torture-test suite reads `Element.value`, so the
  blast radius is external callers only.

  The rule now lives once, as `backends.base.numeric_value`, and all three
  `Element.value` reads go through it. It had been written out separately in
  each backend, which is how they came to differ: the bool exclusion was in
  `atspi` and `macos` but **not in `uia`**, so a provider answering
  `CurrentValue` with a boolean would have had Windows report a position
  where the other two reported None. Unreachable on real UIA data -- the
  pattern's value is a `double` -- but it was a live drift vector in a
  contract the three are supposed to share, and it is closed.

  One platform difference survives on purpose, because it is AX's data and
  not this package's shape: macOS reports a number for a *tick* as well as
  for a position, so a check box there answers `value == 0.0` beside
  `checked is False` where Linux and Windows answer None. `isinstance(value,
  float)` therefore still does not mean "this is a slider" -- the role does.

### Documentation

- **The install guide no longer promises a working pointer on Wayland, and
  this contradicts what 0.17.0 recorded.** `docs/install.md`'s COSMIC row
  used to say "the pointer comes from uinput". The reasoning behind it still
  holds — COSMIC implements no unprivileged virtual-pointer protocol, so
  uinput is the only thing left to try — but on four Wayland sessions
  (Pop!_OS/COSMIC, Debian 13/GNOME, a local GNOME desktop, Fedora KDE/KWin)
  `uinput` pointer events were measured as accepted by the kernel and
  dropped before the compositor saw them, while keyboard injection through
  the very same device worked.

  That is the opposite of what 0.17.0's entry below reports for the same
  compositor: "a uinput pointer click landing on the exact pixel requested
  (confirmed by screenshot, and by clicking a real button)" on Pop!_OS
  24.04. Both were live runs, and **what differed between them is not
  recorded** — neither the COSMIC release nor which member the `pointer`
  backend chose (it can serve uinput *or* ydotool, and only one of those is
  the path measured as dropped). Re-measuring on the current Pop!_OS box
  could not settle it either: `POINTER_QUERY` is unavailable on both COSMIC
  and GNOME there, so the library cannot read the cursor back to confirm a
  move, and only driving a real widget end to end would. Until that is run,
  the guide tells readers to treat a working synthetic pointer on Wayland as
  something to verify on their own session rather than to assume, which is
  true under either result.

- **The thin docstrings across the public `Element` and `Application`
  surfaces are now thorough**, finishing the pass 0.17.0 did for `Session`.
  They were the two that pass left behind, and the asymmetry showed:
  `Element` had 24 of its 32 members on a single line and `Application` 11
  of 13, and since `docs/api.md` publishes the first paragraph of each
  docstring, that one line *was* the entire public reference for them.
  `Element` is a Protocol with three implementations, so what it was missing
  was exactly what no single backend's own docstring could say -- where the
  three agree and where they do not. Now recorded: `role` answers in
  at-spi's spelling on every platform (UIA control types and macOS AX roles
  are both translated on the way out, which is what makes one
  `Role.PUSH_BUTTON` locator match everywhere, and `unknown` is the
  no-mapping answer); `visible` means three different things and is lenient
  on Windows and macOS but not on Linux, with UIA counting a row scrolled
  out of a list as hidden where AX cannot see that at all; `actions` comes
  back sorted on Linux and Windows but in AX's preference order on macOS, so
  it is a set and not a sequence; `do_action`, `set_text`, `select` and
  `collapse` raise typed refusals on Windows and macOS where Linux passes
  the request to the toolkit as given; `find`/`child` search descendants at
  any depth and report no match rather than raising; `is_ancestor_of` is
  strict and compares by the platform's own element equality, not Python
  identity; `text` and `value` are the nullable pair, and which elements
  answer `text` is a platform answer (an at-spi label reports None where a
  macOS static text answers); `checkable`/`selectable`/`expandable` are the
  reads that gate `checked`/`selected`/`expanded`, and on Windows and macOS
  are the same signal the matching action acts on.
- **Two `Application` docstrings were wrong, not merely thin.**
  `returncode` said "or None while it is still running"; it is also None
  *after* the program has exited and before anything has reaped it, because
  `subprocess` fills the attribute in from `poll()`/`wait()` rather than
  from the exit itself -- so a bare read straight after a program quits
  still answers None. And `terminate`/`kill`/`send_signal` were documented
  as "Send SIGTERM"/"Send SIGKILL"/"Send an arbitrary signal" on a library
  that supports Windows, where there are no POSIX signals: both of the
  first two map to `TerminateProcess` (so `kill()` is not more forceful
  than `terminate()` there, and neither can be declined or handled), and
  `send_signal` accepts only `SIGTERM`, `CTRL_C_EVENT` and
  `CTRL_BREAK_EVENT`, raising `ValueError` for anything else. Also now
  recorded: `pid` and `is_running()` describe the process `start_app`
  started, which is not always the one that draws the window -- a launcher
  that spawns the application and exits (macOS `open -a`, a wrapper script)
  leaves `pid` pointing at the launcher, so it will not match an
  `Element.pid` or `Window.pid`, and `is_running()` reads False while the
  window is still up. The string form of `command` is explicitly *not* the
  usual cause, measured both ways: the shell `exec`s a simple command, so
  the string and list forms report the same pid, and only a string the
  shell cannot finish with an exec (a background job, a pipeline) leaves
  the shell itself there.
- **`Element.value`'s docstring now records the measured per-platform
  shapes** behind the fix above, including the surviving macOS difference and
  the reason `isinstance(value, float)` is not a test for "this is a slider".
- **`Element.name`, `.role` and `.description` are a `str` subclass on
  macOS**, not `str` itself -- PyObjC's `pyobjc_unicode`. `isinstance(x,
  str)` holds and equality and concatenation behave, but `type(x) is str`
  does not, which is now noted so an exact-type check is not written against
  it.
- **`expect_text`, `expect_checked` and `expect_showing` now say that they
  spend `timeout` twice.** Each waits for the element and then waits for the
  state, passing the same `timeout` to both, so the worst case is double
  what the argument reads as -- and the two phases fail differently, with a
  missing control raising `ElementNotFound` and a wrong state raising
  `AssertionError`. `expect_checked` additionally records the trap that a
  control whose toolkit publishes no checked state compares `None` against
  the wanted bool, times out, and then reports "but it is unchecked".

## [0.19.1] — 2026-10-29

### Fixed

- **`pyguitest migrate` now reads Perl instead of searching it for
  spellings.** The scanner was one regular expression over the raw text, so
  a name counted wherever its letters appeared: in a comment, in POD, in a
  string or a heredoc, as a hash key, as `$GetMousePos`, as a method on some
  other object, as another module's function of the same name. Each of
  those inflated the cost of a port, and the worst of them was visible in
  CI — a script that merely *mentioned* `GetMousePos` in a comment, one of
  the six calls with no Wayland path, exited 1. A new tokenizer
  (`pyguitest.perlscan`) walks the source and counts only what Perl would
  call: a bare `name`, `&name`, `\&name`, and `X11::GUITest::name`. It sees
  through comments, POD, `__END__`, every quote form (`q qq qw qr m s tr y`
  with any delimiter), heredocs (stacked, `<<~`, quoted), the sigil
  variables, `->name` and `name->`, `Other::name`, `name =>`, `$h{name}` and
  `$h{-name}`, labels and `goto name`, and it settles the two things Perl
  settles by context — `/` as divide or pattern, `%` and `*` as operator or
  sigil — from the token before. A construct it cannot close (an
  unterminated quote, a heredoc with no terminator) falls back to ordinary
  characters, so a wrong guess costs a span, never the rest of the file, and
  a file made of them cannot cost quadratic time. Validated differentially
  against Perl's own compiler over 150 real files: on the X11::GUITest
  distribution's scripts, every call the compiler resolves is found and none
  is invented. The cost is that **counts go down, and an exit code can
  change from 1 to 0** — correctly, but a CI step that was red because of a
  comment will turn green. Strings are not searched, so a call hidden in
  `eval "..."` or `"@{[ ... ]}"` is not seen either.

  Two new per-file notes say where the count cannot be trusted. A file that
  never names `X11::GUITest` (no `use`, no `require`, no qualified call) is
  matched on spelling alone, and says so; a file that defines its own sub or
  `use constant` of an export's name (`sub WaitSeconds`) has its unqualified
  calls to it set aside as the file's own, and says so, while the qualified
  `X11::GUITest::WaitSeconds` still counts. `--json` carries both as
  `imports_guitest` and `shadowed`. `.pod` files are no longer walked in a
  directory scan, being documentation.

- **The migration table now warns about every call that ports without an
  error and means something else.** These compile, run and do the wrong
  thing, so a rename that looks complete is not. `SetEventSendDelay` and
  `SetKeySendDelay` took **milliseconds**, returned the old value and
  started at 10 and 0 — `Session(event_delay=, key_delay=)` take **seconds**,
  so a copied `10` waits ten seconds per event. `FindWindowLike` and
  `WaitWindowLike` matched `/pattern/i` — case-insensitive, unanchored, a
  regex — where `find_windows("text")` is a case-sensitive literal
  substring; `re.compile(..., re.I)` restores it. The `WaitWindow*` family
  gave up after ten seconds and returned lists or 1/0, where
  `wait_for_window` and `wait_window_close` wait forever by default and
  return a `Window | None` and a `bool`. `WaitWindowViewable` waited;
  `is_window_viewable` reads once. `ClickWindow` clicked the top-left corner
  plus offsets, default left button, returning 1 or 0. `StartApp` returned
  the pid only if the child outlived a one-second sleep, and `RunApp`
  returned `system()`'s wait status (the exit code times 256), where
  `start_app` and `run_app` return an `Application` and a `CompletedProcess`.
  Each is in the row's note, so `pyguitest migrate` prints it beside the
  call, and in a new "Where a straight port changes meaning" section of
  [recipes.md](docs/recipes.md), which also gains the missing
  `WaitWindowViewable` row. Tests pin the pyguitest side of each difference
  to the live API, so a note cannot outlive the behaviour it warns about.

- **`quote_for_type` documents why it leaves `&` alone.** It matches
  `QuoteStringForSendKeys` in not escaping `&` (AltGr), so a quoted `&` is
  still read by `send_keys` as a modifier; write `{&}` for a literal one. The
  behaviour is unchanged and pinned by an existing test — what was missing
  was the sentence saying so, and a test that `{&}` really does type an
  ampersand.

## [0.19.0] — 2026-10-20

### Fixed

- **`Session.drag()` no longer leaves the button virtually held when the
  drag dies between press and release.** The release is now attempted even
  when the press's own post-event delay or the motion in between raises —
  best-effort, with the original error the one that propagates (a dead
  backend fails the cleanup release too, and that second error used to be
  the kind that masks the first; an interrupt arriving *during* the
  cleanup still wins, deliberately). A button left down outlives the
  script: every pointer move the *user* then makes is a drag, with nothing
  on screen to say why.

- **`send_keys()` cleanup follows the same rule.** The modifier release on
  the way out of a failed send no longer masks the keystroke error that
  caused the unwind, and a shifted literal whose tap fails now releases
  its automatic Shift — previously that Shift was held outside the
  grammar's own bookkeeping, so nothing could ever release it and it
  silently shift-modified everything the user typed next.

- **A portal error during `wait_for_pointer_activation()` no longer leaks
  a raw `libei` exception or leaves pointer barriers armed.** Only the
  timeout was caught; python-libei's new `PortalProtocolError` (a
  malformed compositor signal) and a session closed mid-wait now disable
  the capture session best-effort and surface as this package's own
  `PyGUITestError`, like every other portal failure in that backend.

- **Fractional capture regions are now covered instead of silently
  truncated.** `region=` coordinates arrive fractional honestly — element
  extents on a 150% display, the midpoint of an odd width — and the shared
  validation used `int()`, which shaved the right and bottom edges off and
  rounded *toward zero*, so an origin at x=-0.5 on a monitor left of the
  primary moved right while every positive one moved left. The origin now
  floors and the far edge ceils, so every pixel the caller named is in the
  capture; integer regions pass through unchanged, and a NaN or infinite
  value — or a pair of finite values whose far edge overflows, an integer
  beyond double range, or an origin so large float precision collapses the
  size to zero — is rejected with a `ValueError` naming the region instead
  of surfacing as a bare `floor()`/`ceil()`/`float()` error. Because
  covering can legitimately land one pixel past a screen edge for an
  edge-flush region, every capture path that knows its bounds now applies
  one shared fit (`fit_region`): up to one pixel of overhang per side —
  exactly as much as covering can add — is fitted back, and anything
  further outside is refused with a `ValueError` naming both rectangles.
  That one policy now covers the capture-then-crop tools
  (gnome-screenshot, spectacle), the Screenshot-portal crop (which
  previously had no bounds check at all and silently returned a smaller
  image), X11 `GetImage` and COSMIC (which previously refused the covered
  edge region outright — and, being typed capability errors, could
  permanently blacklist the backend in a composite over one stale
  rectangle; a bad region is now a `ValueError`, which the composite
  propagates instead of caching), and Windows GDI (which previously
  blitted past the virtual desktop and returned black pixels under a
  success exit). The direct-geometry tools (grim, `import`,
  `screencapture`) have no bounds to fit against and keep each tool's own
  edge behaviour. A third capture outcome joins the two above: a region that
  is on-screen but spans two outputs, which COSMIC cannot crop across its
  per-output buffers yet a whole-desktop member (`portalcapture`, which
  shoots the whole screen and crops) can, now raises the new typed
  `CaptureRegionUnsupported` rather than a `ValueError`, so the composite
  tries the next capture member without either blacklisting COSMIC or
  hard-failing the caller. The `ValueError` is reserved for a region off
  every screen, which no member can serve.

### Changed

- **`find_elements` now answers a role-filtered search through the AT-SPI
  Collection interface instead of walking the tree node by node.** Where the
  search root advertises Collection (checked, never assumed; anything else
  falls back to the old walk with no change in results), one query replaces
  the thousands of per-node round trips dogtail's descendant walk made. Live
  on the torture fixture (Qt/at-spi2 2.61): the structural query dropped from
  ~3,500 AT-SPI round trips to one, and a full-fixture `find_elements` from
  ~3.5s to ~0.2s, with byte-identical results across 24 role/name/visible
  queries. The same predicate still runs over the returned candidates, so
  every non-role filter and the entry-reported-as-text nuance are unchanged.
  Beyond speed this sharply cuts the bus pressure behind the
  `BackendCallTimeout` hangs. `Element.role` is also memoized and no longer
  reads `roleName` twice per call (it is immutable for an accessible).

- **`pyguitest doctor` now tells apart a window-control extension that is
  missing from one that is installed but not loaded this session.** On GNOME
  the extension can be enabled yet `INACTIVE` — GNOME activates extensions
  only at login, and GNOME 45+ removed the runtime reload, so `gnome-extensions
  enable` over SSH leaves it inactive until a relogin. That state reads as
  broken input (clicks land via AT-SPI actions while every keyboard-focus
  control silently fails), and the doctor previously said "install it by
  hand", sending people to reinstall what was already there. A new
  `session.gnome_extension_state()` probe (subprocess, like
  `toolkit_accessibility()` and for the same bus-caching reason) feeds the
  advice, which now says to log out and back in; the `GnomeShellBackend`
  unavailable message names the same case. Found live on Ubuntu 26.10 /
  GNOME Shell 51.

## [0.18.0] — 2026-10-16

### Added

- **`pyguitest.require_version("0.18")` / `gui.require_version()`** — a
  travelling script's floor on the package itself, the counterpart of
  `gui.require()` for capabilities. A generated or shared script states the
  release it was checked against and an older install fails at that line
  with the new typed `VersionTooOld` error naming both versions and the pip
  upgrade command, instead of part way through a run with an
  `AttributeError` on an API the older release does not have. The floor is
  compared numerically per component ("0.17" accepts every 0.17.x) and is a
  floor, not a pin — newer releases pass, matching the `>=` a requirements
  file would state.

## [0.17.1] — 2026-10-15

### Fixed

- **`pyguitest migrate` told users that six calls it has shipped for months
  have no replacement.** The migration table in `pyguitest.compat` still
  carried `replacement=None` for every `Tier.NO_PATH` function, so a scan of
  a real Perl script printed

      T6  GetMousePos  -> (no replacement -- rethink this call)
          Track the position you last set

  for `GetMousePos`, `IsKeyPressed`, `IsMouseButtonPressed`, `SetWindowName`,
  `LowerWindow` and `IsWindowCursor` — all six of which are
  `Session.pointer_position`, `is_key_pressed`, `is_button_pressed`,
  `set_window_title`, `lower_window` and `is_window_cursor` today, on X11 and
  `win32` plus macOS for the pointer read. `docs/recipes.md` already named
  them, so the one tool a migrating user is told to trust disagreed with the
  prose beside it, and sent anyone porting an X11 or Windows script away from
  a call that works on their own desktop. `IsWindow` and `IsWindowViewable`
  were stale the same way (`is_window_open`, `is_window_viewable`), as were
  their notes. A tier is a statement about Wayland, not about availability:
  `compat.unavailable()` keeps its six, now documented as "cannot be ported
  to Wayland", and the new `compat.unported()` is the two calls with no
  spelling anywhere — `GetScreenDepth` and `GetWindowsFromPid`. The scan
  reports those two groups separately, since one is a question about which
  target the port is for and the other is work with no mechanical answer.
- **The cheat sheet's last row named platforms where it should have named
  methods.** `docs/recipes.md` listed `IsKeyPressed` and four others against
  a "pyguitest" column reading "X11 and Microsoft Windows", leaving the
  actual replacements unwritten; `docs/developers/wayland-audit.md` still
  concluded those six "should not exist", which the shipped API settled the
  other way.

- **`extents()` answered `None` for an element whose window has no
  position, and callers unpacking the rectangle got
  `TypeError: cannot unpack non-iterable NoneType object`.** On a native
  Wayland session an element's AT-SPI rectangle is window-relative, and
  turning it into a screen one needs the window's position from a sibling
  backend. niri reports no position at all for a tiled window
  (`tile_pos_in_workspace_view` is null even with the window plainly on
  screen -- measured on niri 26.04), so that lookup failed for every
  element in the tree, and `extents()` folded "the window has no position"
  into `None`, the answer reserved for "this element has no rectangle".
  It now raises `CapabilityUnsupported` naming the real cause, the
  element's (valid) size, and what to do instead: ask `is_window_viewable`
  about the window, and drive the element through its accessible action
  rather than a coordinate.
- **Every window control on the `hyprland` backend was silently doing
  nothing on current Hyprland.** `activate_window`, `move_window`,
  `resize_window` and `minimize_window` all go through one dispatch helper,
  which sent Hyprland's long-standing
  `<command> <params>,address:0x...` syntax. Hyprland now parses a dispatch
  as Lua and rejects that outright -- measured on Omarchy:

      hyprctl dispatch focuswindow address:0x6284119cfb40
      error: [string "return hl.dispatch(focuswindow address:0x6284..."]:1:
             ')' expected near 'address'
       -> Note: dispatch in lua is a shorthand for hl.dispatch(...), your
          syntax might need to be updated.

  The daemon answered with an error string, nothing happened, and nothing
  raised, so a caller could not tell. The Lua spelling is sent instead --
  `hl.dsp.focus({ window = "address:0x..." })`,
  `hl.dsp.window.move({ x = ..., y = ..., window = ... })`,
  `hl.dsp.window.resize({ x = ..., y = ..., window = ... })`, and
  `hl.dsp.window.move({ workspace = "special:minimized", follow = false,
  ... })` for minimize -- and which syntax a daemon wants is *discovered*
  rather than assumed: the legacy form goes out once, and a Lua parse
  complaint in the reply switches this backend over for the rest of the
  session. A rejected legacy request changes nothing on the daemon, so
  discovery costs one wasted request on a new Hyprland and none at all on an
  older one, which keeps both working from the same code. Verified live
  through pyguitest's own API afterwards: `move_window(w, 640, 480)` and
  `resize_window(w, 1100, 820)` both took effect, where before the fix the
  window did not move at all.

  This is what broke a torture-test run on Omarchy that had passed the day
  before: with `activate_window` failing quietly, no window ever held
  focus, every key `wtype` sent went nowhere, and 27 interactions reported
  nothing. Focus is still not obtainable on that particular session for a
  separate reason that is not pyguitest's -- `hyprctl activewindow` answers
  `Invalid` with one mapped, visible, `acceptsInput` window present, and
  `hl.dsp.focus` is accepted and has no effect, while `move` and `resize`
  through the same channel work -- so `wait_window_focus` correctly returns
  False there, and a driver that ignores that answer is the thing to fix
  next.

- **A refused Hyprland dispatch now raises instead of returning quietly.**
  The daemon answers an accepted dispatch with the single word `ok`, in
  both syntaxes; anything else is its account of why it did nothing --
  `warning: =[C]:-1: hl.focus: window not found` for a window that has gone,
  `error: ...` for a request it would not take. The backend handed that
  string back to callers that never read it, so after the syntax fix above
  a refused request was still a silent no-op, and the first symptom was
  still three layers away. Every dispatch reply is checked now: a "not
  found" raises `WindowNotFound`, like every other lookup in the module,
  and any other refusal raises `PyGUITestError` with the daemon's text in
  it. Verified live on Omarchy: `activate_window` on a handle that no
  longer exists raises `WindowNotFound` carrying the daemon's own words.

- **`minimize_window()` on Hyprland opened the special workspace it was
  hiding the window on.** The Lua spelling of "move silently" is
  `follow = false` -- what Hyprland's and Omarchy's own bindings use. The
  backend sent `silent = true`, which the Lua dispatcher does not know and
  ignored, so the move *followed* the window: minimizing a focused window
  put it on `special:minimized` and opened that workspace on the monitor,
  window still on screen. Measured live on 0.56.2, where `follow = false`
  leaves the monitor's `specialWorkspace` at id 0.

- **`is_window_viewable()` and `window_at()` on Hyprland counted windows
  that were not on screen.** Both read `mapped` and `hidden` alone. A
  window moved to an inactive workspace, or minimized onto a closed special
  one, reports `mapped=true hidden=false` and keeps its full rectangle --
  `hidden` is Hyprland's flag for a window folded into a group's tabs, not
  for "off screen" -- so a minimized window was viewable, and a point
  inside its stale rectangle could be answered with it over the window the
  user was actually looking at. Both now also require the window's
  workspace to be one some monitor is displaying (its `activeWorkspace`,
  or its `specialWorkspace` when one is open), and skip that test only
  where the daemon reports no workspaces to compare against. Verified live
  on Omarchy: False while minimized, `window_at()` no longer finds the
  minimized window, True again after restore.

- **`move_window()` and `resize_window()` on Hyprland did nothing to a
  tiled window.** A tiled window's position and size belong to the layout,
  and the daemon answers `ok` to a pixel move or resize of one without
  changing anything -- measured live on 0.56.2, where a freshly opened
  terminal stayed at (12, 38) through `window.move`. Both now float the
  window first (`hl.dsp.window.float({ action = "on", ... })`, or
  `setfloating` on an older daemon), exactly as the `sway` backend has
  always chained `floating enable` in for the same reason, after which the
  same requests land exactly: (100, 100) and 500x400 live. An already
  floating window is unaffected.

- **The `hyprctl` transport (`HyprlandCLI`) was unusable on a current
  Hyprland.** `hyprctl dispatch` exits 7 with the daemon's refusal on
  *stdout* and stderr empty; the transport raised `OSError` built from
  stderr alone, so the syntax discovery above never saw the text it keys
  off, and every window operation failed with `hyprctl dispatch ...
  failed: ` and nothing after the colon. It also split the request on
  whitespace, which a Lua expression survives only by luck. The request now
  goes as one argument and a refusal comes back as the reply text, the way
  the socket transport returns it; the shared runner names stdout when
  stderr is empty, so any failure through it has a reason in it. Verified
  live: the CLI transport discovers the Lua syntax and moves a window.

- **`Element.click(via="pointer")` on `atspi` turned a hung extents lookup
  into "cannot be clicked."** The pointer rung reads the element's
  rectangle through the session, and its `except Exception` caught the new
  `BackendCallTimeout` along with everything else, converting a stuck
  AT-SPI call into `ElementNotActionable`. The timeout passes through now,
  as it does in every other `except Exception` in the module, so a hang
  and a refusal stay different facts. The rung's four cases -- session
  pointer used, no pointer, no rectangle, hang -- each have a test now;
  the comment that said they did was ahead of the code.

- **`Element.click(via="pointer")` no longer refuses on every Linux and BSD
  desktop that is not GNOME.** The `atspi` backend's pointer rung was
  dogtail's own `Node.click()` alone, and modern dogtail injects through
  GNOME's `gnome-ponytail-daemon`, so on GhostBSD/X11, KWin or sway it
  refused outright -- `ElementNotActionable`, naming a daemon those desktops
  have never had -- while the `x11`/`uinput`/compositor pointer the same
  session was built with could click perfectly well. It now falls through to
  `click_by_pointer`, the rung UI Automation and AX already end on, which
  makes "three backends, one contract" true rather than nearly true.
  dogtail's failure is kept as the `__cause__`, because it names the rung
  that is actually missing; where the session has no pointer or the element
  publishes no rectangle, the same typed refusal is raised as before. Found
  replaying a recorded script on GhostBSD, in a session whose x11 pointer
  had just served thousands of `gui.click()` calls; the roadmap had this
  logged as a known, unfixed gap on KWin and sway.

- **`is_window_viewable()` on the `niri` backend answered False for a window
  that was plainly on screen.** It read `tile_pos_in_workspace_view`, on the
  understanding that niri gives a tile a position within the workspace view
  exactly when it is visible. The first live niri session this project has
  ever reached disproved that: on niri 26.04 a kitty window that was
  focused, alone on its output, on the active workspace and filling half the
  screen reported that field as null, so the answer came back False for the
  window the user was looking at -- wrong, rather than a refusal, which is
  the failure this library cares most about avoiding. A tile position now
  means visible; a null means hidden only where niri gave *some other window
  on that workspace* a position, which proves the field is in use; and where
  nothing on the workspace has one, the question falls back to whether that
  workspace is the one being displayed. Both halves matter -- reading the
  field alone is wrong on this niri, and reading the workspace alone would
  call a window scrolled out of view visible, since it sits on an active
  workspace just the same. `geometry()` still refuses when niri reports no
  position, because there is nothing to compute one from, but it no longer
  claims the window is scrolled away as the reason; `window_at()` can
  likewise answer None over a visible window on such a session, which is now
  documented where that is decided rather than left to be discovered.

### Added

- **`pyguitest migrate` covers the other half of `qw(:ALL)`.** `@EXPORT_OK`
  is 50 functions, but a script importing the module wholesale also gets the
  `:CONST` tag — `DEF_WAIT`, the ten `M_*` button names and ~85 `XC_*`
  cursor shapes — and the scanner was silent on all of them. They are
  tabulated in `compat.CONSTANTS` (with `compat.constant()` folding every
  cursor shape onto one row) and reported with the calls: `M_RIGHT` is
  `click(3)`, `M_UP` is a `scroll(dy=1)` detent rather than button 4,
  `DEF_WAIT` is the module's 10-second default against a pyguitest
  `timeout=None` that waits forever, and an `XC_*` shape passes through to
  `is_window_cursor()` unchanged.
- **`pyguitest migrate` now reports line numbers, walks directories, and
  speaks `--json`.** A count says how much work a port is; a line number
  says where, so each call lists the lines it appears on. A path that is a
  directory is walked for `.pl`, `.pm`, `.t`, `.cgi`, `.perl` and `.pod`
  sources (a file named on the command line is still read whatever it is
  called), and `--json` emits the per-file calls, constants, tiers and the
  two blocked lists for a CI step that wants more than an exit status.

## [0.17.0] — 2026-10-13

### Added

- **`BackendCallTimeout`: the `atspi` backend no longer hangs forever on a
  genuinely stuck underlying call.** Every direct dogtail/GI call in the
  backend now runs bounded instead of called directly -- not just the
  read-only paths (`find_elements`, `extents`, every `Element` property via
  `_node_attr`), but every action and mutation too: `Element.click`,
  `focus`, `set_text`, `do_action`, `select`, `expand`/`collapse`, `choose`,
  `find`, `is_ancestor_of`, the coordinate-click fallback, the whole
  `element_at` hit-test walk, and the `AtspiBackend` window methods
  (`windows`, `active_window`, `is_window_viewable`, `activate_window`,
  `geometry`) plus the internal `_frame_pid` helper. Confirmed live
  (GhostBSD, then again on Pop!_OS/COSMIC driving the same torture-test
  fixture): a single AT-SPI call can lock up completely -- not slow, stuck,
  no exception, nothing left to poll -- and every `wait_for_*`/`wait_until`
  timeout in the calling script was powerless against it, since each one
  only checks its own deadline *between* calls to a function that itself
  never returns control to Python at all. Chasing this one call site at a
  time was a dead end too, twice: fixing `find_elements`/`extents`/`pid`
  first closed one observed hang and simply moved the stall to a different,
  still-unguarded property; later, fixing only `click()` left `grabFocus`,
  `select`, `choose`'s combo-value write, and every window method equally
  exposed. The fix now covers every such call site in the module, not a
  hand-picked subset. `signal.alarm` does not reliably help either
  (confirmed live it did not interrupt this specific hang): the call is
  stuck inside a blocking native GI/D-Bus call that never hands control
  back to the interpreter loop, and CPython only delivers a pending signal
  between bytecode instructions. The fix is a worker-thread join with a
  timeout instead -- it cannot stop the stuck call (nothing in Python can),
  but it reliably lets the caller move on, raising the new
  `BackendCallTimeout` rather than hanging the whole session.
  `BackendCallTimeout` is deliberately let through every `except Exception`
  that used to fold a quick ordinary failure into `None`/a default -- a hang
  is not the same fact as an honest "no answer," and callers need to tell
  them apart. Configurable per session via
  `connect(backend_options={"atspi": {"call_timeout": ...}})` (default 20s,
  generous against this project's own documented AT-SPI costs elsewhere).
  Other backends are unaffected; this is atspi-specific because it is the
  only one with a confirmed instance of this failure so far. Confirmed live,
  end to end: a full torture-test run that previously made zero progress
  for its entire time budget now completes a full 9-tab, ~46-menu-leaf walk
  in one pass on GhostBSD, and a separate, genuinely stuck `click()` call on
  Pop!_OS/COSMIC degrades to one bounded failure instead of hanging the
  whole run.

- **`Role.DIAL`, `Role.SPLIT_PANE`, `Role.LAYERED_PANE` and `Role.FILLER`.**
  Four at-spi role names a caller could reach before only by hardcoding the
  raw string, now named beside the other constants. Found torturing a Qt
  kitchen-sink application: a `QDial` publishes `dial`, and
  `gui.element(role=Role.DIAL, ...)` raised `AttributeError` because no such
  constant existed; a `QSplitter` publishes `split pane` (which `macos.py`
  already mapped from `AXSplitGroup` by the literal string, with a comment
  noting the missing constant); `QToolBox` publishes `layered pane`; and
  `QStackedWidget`, `QGraphicsView`, `QTabWidget` and `QKeySequenceEdit` all
  publish `filler`.

- **`Element.click(via=...)` — choose the click pathway.** `via="action"` is
  the accessible action only and raises `ElementNotActionable` where there is
  none; `via="pointer"` is the user pathway only (extents, move, click) and
  requires `ELEMENT_GEOMETRY` + `POINTER_MOVE` + `POINTER_BUTTON` up front, so
  a headless or consent-less session fails at the call rather than a no-op
  later; `via="auto"` (the default) is today's ladder, unchanged. `None` means
  "use the session default" — a new `Session.click_via` attribute, default
  `"auto"`, settable mid-run so one assignment can switch a whole suite's
  policy. `double_click(via=...)` takes it too, where `"action"` is an honest
  refusal (no toolkit publishes a double-click action) instead of today's
  silent pointer click. `via=` chooses which route is *attempted*, never
  whether a refusal is swallowed: a published action that refuses — a disabled
  button, an HRESULT — still does not fall through to the pointer.

- **`find_elements`/`elements`'s `role` accepts several roles at once.**
  `role=(Role.PUSH_BUTTON, Role.CHECK_BOX)` matches either, in one search.
  Every backend's role filter already resolved through `roles.spellings()`,
  so this is one small change there (a sequence now returns the union of
  each role's own spellings) that every backend inherits for free. Found
  while driving a torture-test application's ~130-element window on
  GhostBSD's AT-SPI: one role-by-role search of a page's 16 interactive
  roles — the obvious way to enumerate "every actable control" — cost over a
  minute, because each `find_elements(role=X)` call walks the whole subtree
  in scope regardless of what matches, and 16 calls walk the same subtree
  16 times. The same 16 roles in one `find_elements(role=ACTABLE_ROLES)`
  call costs one walk, a few seconds — confirmed live, same desktop, same
  window.

- **`Compositor.COSMIC`, and window control for Pop!_OS 24.04's COSMIC
  desktop.** COSMIC (System76's Smithay compositor) speaks none of the
  protocols the other window backends drive — not sway/i3's IPC, not
  Hyprland's socket, not niri's IPC, not KWin's scripting API — and has no
  `kdotool`/`wmctrl`-style CLI. A new `cosmic` backend is a small stdlib-only
  Wayland client that binds COSMIC's own `zcosmic_toplevel_info_v1` and
  `zcosmic_toplevel_manager_v1` globals (layered on the standard
  `ext_foreign_toplevel_list_v1`) to serve `WINDOW_LIST`, `WINDOW_STATE`,
  `WINDOW_GEOMETRY`, `WINDOW_ACTIVATE`, `WINDOW_MINIMIZE` and
  `WINDOW_AT_POINT`. Detection keys off `XDG_CURRENT_DESKTOP=COSMIC`.

- **COSMIC: `SCREEN_CAPTURE`/`WINDOW_CAPTURE`, `SCREEN_INFO`,
  `WINDOW_EVENTS`, and a pointer.** The `cosmic` backend now also binds
  `ext_image_copy_capture_manager_v1` (screen, window and region capture
  into a memfd shm buffer, claimed only when the globals exist) and
  `wl_output` (`screens()`), and streams `window_events()`/
  `wait_for_window()` from the toplevel list's own push events. COSMIC has
  no unprivileged virtual-pointer protocol — `zwlr_virtual_pointer_manager_v1`
  is absent — so a new `pointer` backend factory (priority 65, just under
  `input`) fills the gap a typing-only winner (`wtype` here) leaves, via
  uinput or `ydotool`; `_screen_size()` gained a COSMIC source so uinput's
  absolute axes are sized from the real output. All of it live-verified on
  Pop!_OS 24.04: screen/window/region capture, `screens()`, open/close/title
  window events, and a uinput pointer click landing on the exact pixel
  requested (confirmed by screenshot, and by clicking a real button).

### Fixed

- **`active_window()` on the `atspi` backend no longer needs pyatspi, and no
  longer calls a dogtail method that modern dogtail does not have.** Two
  pre-existing faults stacked here, and the first hid the second. It called
  `window.handle.getState()`, a camelCase alias dogtail 2.1.0 has dropped,
  so it raised `AttributeError: 'Accessible' object has no attribute
  'getState'` -- confirmed live on Debian 13 and Pop!_OS/COSMIC, where the
  handle is a dogtail-extended `Atspi.Accessible` rather than a `Node`.
  Fixing that exposed the real blocker: `_state_active()` imported pyatspi
  for one constant, and on those boxes `import pyatspi` fails with
  `AttributeError` -- a broken install rather than a missing one, which no
  "is it installed" check would catch. So the call raised
  `CapabilityUnsupported` from inside a capability the backend had already
  advertised: `supports(Capability.WINDOW_STATE)` answered `True` while
  every call through it failed.

  Both are gone because the state is now read by *name* through the existing
  `_node_state_names` helper (`"ACTIVE" in names`) rather than compared
  against pyatspi's constant -- the same decision `expanded`/`expandable`
  already made, for the same reason, and it needs neither pyatspi nor a
  camelCase alias. `state_set` is present on every dogtail generation.
  `wait_window_focus()` and `focus_window()` sit directly on top of this, so
  both were unusable on those two desktops and are not any more. Found by a
  torture-test driver run that died on its first window-focus wait.
- **The `uinput` backend's virtual device no longer declares `KEY_POWER`,
  which was making synthetic input silently do nothing at all.** Confirmed
  live (Debian 13, GNOME/Wayland, a fresh reboot ruled out session drift as
  the cause): the device's keyboard-range capability sweep included
  `KEY_POWER` (116), and `udevadm info` showed that alone was enough for
  `systemd-udevd` to tag the whole device `power-switch`
  (`CURRENT_TAGS=:power-switch:`) instead of the `seat`/`uaccess` tags
  logind grants an ordinary input device for the active session. Without
  `uaccess`, Mutter can never open the device -- every click and keystroke
  this backend sent was accepted by the kernel and then silently dropped,
  session-wide, with no exception anywhere to catch, surviving a reboot
  since it is a deterministic classification rather than transient state. No
  GUI test needs to simulate a hardware power button; `KEY_POWER` is now
  excluded from the declared range, nothing else about it changed.

- **`macos`'s `windows()` no longer drops a genuinely on-screen modal
  dialog.** Confirmed live: a Qt `QFileDialog` opened app-modal reports
  `kCGWindowLayer=8` (`NSModalPanelWindowLevel`), not `0` -- `_visible_entry`
  required exactly layer `0`, so a driver waiting for "a new window after
  this click" never saw a file/color/font picker that was plainly on
  screen and fully interactive, even though `gui.elements(role="window")`
  (a different, AX-only lookup) already found it. Layer `8` is now let
  through alongside `0`; the junk layers the original measurement ruled
  out (the Dock at `20`, the menu bar at `24`, Control Center at `25`, and
  layer `0`'s own non-window helper surfaces) are each their own specific
  layer, and none of them is `8`.

- **`macos`'s `activate_window()` now activates the application, not just
  the window.** It performed `AXRaise` and, when that succeeded, never ran
  the AppKit `NSRunningApplication.activate` branch at all. The two answer
  different questions: `AXRaise` reorders one window *within* its
  application -- which is what `windows()`/`active_window()` read -- while
  the AppKit activation is what makes the application frontmost and gives
  it the **key window**, and `macquartz` posts keys with
  `CGEventPost(kCGHIDEventTap, ...)`, which the window server routes to the
  frontmost application's key window rather than to whichever window was
  raised last. Confirmed live (macOS 26.7): after an `AXRaise` alone,
  `active_window()` named the window and `NSWorkspace`'s own
  `frontmostApplication()` named the app, while text typed immediately
  afterwards went to a different application entirely -- a window
  activated for every purpose except the one a test usually wants it for.
  Both routes now run; only a machine where *neither* answered is a
  refusal. See `docs/validation.md` for the measurements.

- **`ELEMENT_GEOMETRY` on pure Wayland can now be restored by a sibling
  backend.** AT-SPI's own screen coordinates there are not garbage, just
  mislabeled: confirmed live (Debian 13, GNOME/Mutter) a toplevel frame's
  own extents report `(0, 0, ...)` and a child inside it reports its true
  offset *within* that frame -- window-relative, presented as if it were
  screen-absolute, because a pure Wayland client is genuinely never told
  where it sits. `atspi.py` used to withhold `ELEMENT_GEOMETRY` outright
  there, unconditionally, with no way back in. A sibling backend that
  really is told its window positions -- the `gnomeshell` extension's
  `ListWindows`, the only one checked so far -- now gets wired in
  automatically (`backends/__init__.py::_combine`, new
  `AtspiBackend.set_window_geometry_source`) whenever both are present in
  the same session, and `extents()` adds that real offset to its own
  rectangle. `element_at()` is not part of this yet -- it compares a
  caller's screen-absolute point directly against each candidate's own,
  still-relative rectangle, which needs the point corrected per-window
  mid-walk, not a single offset; it still refuses outright on Wayland.

- **`atspi.py`'s `windows()` never set `Window.pid`.** The constructor call
  building each `Window` from a toplevel frame passed `handle`/`title`/
  `app_id` and nothing else, leaving `pid` at `base.Window`'s own default
  of `None` -- on every window this backend ever listed, on any desktop.
  Harmless wherever something else supplies window listing instead (the
  `gnomeshell`/`kwinevents`/x11 backends' own `windows()` do set it), which
  is exactly why this went unnoticed: found only once a script connected
  with `atspi` as the *sole* source of window listing -- GNOME Wayland
  with no foreign-toplevel protocol and no `pyguitest-window-control`
  extension installed, confirmed live on Debian 13. A caller matching
  `find_windows(title=...)` against a known pid got `None` back every
  time and silently matched nothing, and every element search meant to be
  scoped `within=` that window instead fell back to searching the entire
  desktop's accessible tree. `windows()` now reads the frame's own process
  id the same way `Element.pid` already does.

- **`Element.role` on AT-SPI reported the raw, version-dependent spelling,
  not `Role.PUSH_BUTTON`'s.** at-spi2 2.61.1 renamed `ATSPI_ROLE_PUSH_BUTTON`
  to `ATSPI_ROLE_BUTTON` without moving the integer (see `roles.py`'s own
  `_ALIASES`), which `find_elements(role=...)` already hid on the way in via
  `spellings()` -- but `element.role` read back whichever raw string that
  at-spi2 reported, un-normalized. Harmless as long as nothing compared it
  back against anything, which is exactly what stopped being true once
  `find_elements(role=ACTABLE_ROLES)` (above) made "search once, then read
  each match's own `.role` to tell them apart" the natural way to drive a
  page of mixed controls: on an at-spi2 that uses the new spelling, every
  push button's role came back `"button"`, matching none of a caller's own
  `(name, "push button")` records. `Element.role` now runs the raw name
  through the same alias table in reverse, so it always answers
  `Role.PUSH_BUTTON`, on either at-spi2 generation.

- **Four `atspi.py` bugs found torturing a Qt application on Debian 13's
  at-spi2-core 2.56.2** (older than the 2.61.1 this backend was otherwise
  exercised against), all confirmed live and covered by tests:
  - **No `ATSPI_ROLE_ENTRY`.** A single-line `QLineEdit` and a multi-line
    `QTextEdit` both report role `"text"` on 2.56, so `find_elements(role=
    "entry")` and `Element.role` found nothing for ordinary text fields.
    Told apart now by the `EDITABLE`-and-not-`MULTI_LINE` states, the one
    distinction this at-spi2 keeps accurate.
  - **A reaped node's state names came back unusable.** `getattr(state,
    "name", str(state))` silently fell through to `str()`'s repr
    (`"<enum ATSPI_STATE_EDITABLE of type Atspi.StateType>"`) on PyGObject
    builds with no `.name` attribute on a state flag — confirmed live on
    2.56 — making every state-based check (read-only fields, the entry/text
    split above) see nothing. Falls back to stripping the `ATSPI_STATE_`
    prefix off `.value_name` when `.name` is absent.
  - **`queryComponent()` does not exist on this PyGObject build.** The
    camelCase alias PyGObject adds on some builds is not GI-native, and its
    absence broke `extents()` and `element_at()` (via `_at_point`) with a
    bare `AttributeError`. Both fall back to the GI-native call through
    `Atspi.Component` directly.
  - **`import pyatspi` itself can raise, not just fail to exist.**
    `python3-pyatspi` 2.46.1 against this PyGObject does `del
    Atspi.Accessible.children` in its own init code, which raises
    `AttributeError` since newer PyGObject never defines that attribute —
    reaching `_pyatspi()` wrapped in nothing, so `ELEMENT_GEOMETRY` looked
    entirely unavailable rather than merely missing one optional import.
    `_pyatspi()` now catches `Exception`, not just `ImportError`, and
    `_extents()` falls back to `Atspi.CoordType.SCREEN` (the same
    underlying enum value `pyatspi.DESKTOP_COORDS` names) when `_pyatspi()`
    itself fails — so `element_at()`/`extents()` no longer hard-depend on
    an import this backend never otherwise needed.


- **macOS `element_at` now respects stacking order.** The system-wide
  `AXUIElementCopyElementAtPosition` carries no z-order, so a point over the
  front-most window answered with a widget in a window stacked *underneath* it
  — measured live, recording a click named an element in the window behind the
  one actually pressed. `element_at` now hit-tests within the front-most
  window first (found via `CGWindowList`'s front-to-back order) and falls back
  to the system-wide hit test only for menus, the Dock and other surfaces that
  are not layer-0 windows.

- **`Session.dropdown(name)` on a Qt combo box.** A Qt combo box publishes its
  *current text* as the accessible name and discards the name set on it, so a
  stable name like `"Country"` travels in the accessible *description* instead
  — and `dropdown("Country")` raised `ElementNotFound` because it only matched
  the name. `dropdown()` now tries the description before giving up, so the
  README's own `gui.dropdown("Country").choose("Sweden")` example resolves
  against a Qt application.

- **`Element.choose()` on an editable Qt combo box.** The docstring claimed
  it used "the combo box's own value setter", but the implementation was
  dogtail's `combovalue`, which finds the chosen item and calls
  `doActionNamed("click")` on it. Qt's combo-box items publish no `click`
  action (only `toggle`), and the box implements neither the Selection nor
  the Value interface, so the call raised `ActionNotSupported` on every
  editable `QComboBox` — which is exactly the shape of the README's own
  `gui.dropdown(...).choose(...)` example. `choose()` now writes the combo's
  `text` child, the entry Qt publishes for an editable box, and falls back
  to `combovalue` only where no such child exists, which keeps GTK's
  menu-item combos working.

- **`Element.click()` on a submenu entry.** A submenu's own "click" is "open
  this menu", and Qt publishes `Show Menu` alone on its submenu items -- so
  `menu_item("Tools").click()` found no clickable verb and fell to the
  coordinate path, which hangs where there is no pointer (a headless
  session) and answers for the wrong thing where there is. `click()` now
  acts through a `show menu` action as a last resort, after `click`/`press`/
  `toggle`, so a recorded click on a submenu replays as opening that menu
  rather than a pointer move.

- **`wtype`-sent modifier combos (`send_keys("^(c)")` and the like) silently
  did nothing, on every `wtype`-based session, not only COSMIC's.** Each
  `press_key`/`release_key` call ran `wtype -P <key>`/`-p <key>` as its own
  subprocess; wtype's own man page: "the modifiers get released automatically
  once the program terminates", so the process holding Ctrl down exited
  (releasing it) before the next process even started pressing the key it was
  meant to combine with. Confirmed live against a real COSMIC app: `Ctrl+A`
  selected nothing and `Ctrl+C` copied nothing, every call reporting success.
  Even batched into one process, `-P Control_L`/`-p Control_L` turned out not
  to register as a held *modifier* at all -- only wtype's own `-M ctrl`/
  `-m ctrl` does, confirmed by running both directly against the same app one
  call apart. `press_key`/`release_key` now queue every press and release for
  `wtype` and run them as one invocation once nothing is left held, routing a
  recognized modifier (Control/Shift/Alt/Meta/Super, AltGr, Caps Lock) through
  `-M`/`-m` instead of `-P`/`-p`. Re-verified live: `send_keys("^(a)")` then
  `send_keys("^(c)")` now really select and copy. `type_text()` now raises
  rather than silently typing unmodified text if a caller interleaves it
  with a modifier `press_key()` already opened -- a real, documented call
  shape (`Session` exposes `press_key`/`type_text`/`release_key`
  separately) that the batching above cannot honor: it would run in a
  process of its own, started after the held key's process (and the hold
  with it) has already ended. `send_keys()` itself never hits this --
  every character inside a chord goes through `tap_key`, never `type_text`.

- **`ydotool` 0.1.x advertised a pointer and keyboard it could not actually
  drive, and the 1.0+ gate that replaced it checked the wrong socket and
  accepted a daemon that was not there.** This adapter's command table
  speaks `ydotool` 1.0's syntax (`mousemove --absolute -x`, hex click codes,
  `key CODE:1`), but Ubuntu and Debian both still ship 0.1.8, whose CLI
  shares none of it -- every call exited with a usage error, on any desktop
  where `ydotool` was the input backend chosen. Construction now probes
  `ydotool mousemove --help` for `--absolute` (0.1.8's help does not mention
  it) and, for 1.0+, requires a reachable `ydotoold` socket, resolved the
  way the client itself does (confirmed against its own source): `$YDOTOOL_
  SOCKET`, then `$XDG_RUNTIME_DIR/.ydotool_socket`, then `/tmp/.ydotool_
  socket`. A writable `/dev/uinput` is not accepted as a substitute -- the
  1.0+ CLI always talks to `ydotoold` over this socket and never opens
  `/dev/uinput` itself; that fallback belongs to the daemon, a separate
  process, and to this package's own unrelated in-process `UinputBackend`.
  Both gaps meant a real `ydotoold` listening on a non-default
  `$XDG_RUNTIME_DIR` could be reported as absent, and a writable-but-daemon-
  less `/dev/uinput` could compose a backend that still failed on first use.

- **`cosmic`'s screen/window capture leaked a session, pool, buffer and
  frame -- plus the capture source itself -- on every call.** None of them
  were ever sent their protocol `destroy` request, so a long run calling
  `screenshot()` repeatedly kept all of them alive on the compositor,
  including a shm pool the size of the screen each time; the mmap backing
  the pixel buffer was never explicitly closed either. All five are now
  destroyed, child-before-parent, in a `finally` that runs whether the
  capture succeeds or raises. Live-reverified with 15 consecutive
  `screenshot()` calls in just over a second, no error.

- **A region capture on a multi-output COSMIC desktop could crop the wrong
  output's pixels, or fail outright for a region that would actually fit on
  a different output.** `capture(region=...)` always sourced from
  `next(iter(self._conn._outputs))` -- whichever output happened to be
  bound first -- regardless of where the region actually was. It now picks
  the bound output that fully contains the region and raises
  `CapabilityUnsupported` up front if none does, rather than cropping
  against an output the region was never on. A whole-screen capture (no
  region) is still the first bound output only; compositing every output
  into one image is not implemented, now stated outright in `capture()`'s
  own docstring instead of left to be discovered.

- **A `Window` an event-driven `wait_for_window()` issued could carry a
  handle a *different* member backend later received.** `_window_family_provider`
  (composite.py) keeps a `Window`'s issuing backend consistent with whichever
  member later acts on it -- for `WINDOW_LIST`/`STATE`/`GEOMETRY`/`ACTIVATE`.
  `WINDOW_EVENTS` was never in that set, because every event-driven backend so
  far (sway, niri, KWin, the GNOME Shell extension) also provides window
  placement itself, so the member `wait_for_window()`'s fast path called into
  was always safe for its own output. COSMIC's own protocols have no
  move/resize request, so it is the first `WINDOW_EVENTS` backend that does
  not also provide `WINDOW_PLACEMENT` -- and on an XWayland session, X11Backend
  is both present and does provide it, so `_window_family_provider` correctly
  routed `geometry()` to X11Backend while `wait_for_window()`'s fast path had
  handed back a `Window` from `cosmic`. Found live through a pyguitest-recorder
  round trip: a generated script's `gui.geometry(expect_window(...))` crashed
  with `AttributeError: 'int' object has no attribute 'get_geometry'` --
  X11Backend trying to treat a zcosmic toplevel id (`0xFF000001`) as an Xlib
  window object. A new `GUIBackend._normalize_window` (identity by default)
  and `CompositeBackend._normalize_window` (re-homes a mismatched `Window`
  to the family-consistent provider by title/app_id) close the gap;
  `wait_for_window()`'s fast path runs every result through it. Neither
  field is a real cross-backend identity -- two windows can share both, and
  the same application can carry a different app_id on each side of an
  XWayland boundary -- so a match is only trusted when it is the *unique*
  one; an ambiguous or absent match hands back the original, mismatched
  handle rather than guessing which window was meant. Re-verified live: the
  same generated script now replays cleanly.

### Documentation

- **The thin docstrings across the public `Session` API are now thorough**,
  and since `docs/api.md` is generated from them, the API reference gained
  the same detail. The ones rewritten are those whose one-line summary left
  out something a caller gets wrong in practice: `click`/`press_button`
  move nothing and click wherever the pointer already is (and buttons 4/5
  are not how to scroll -- `scroll()` is, in detents);
  `release_key`/`release_button` leak held input state past `close()`,
  which to a user looks like a stuck modifier or drag;
  `press_key`/`tap_key` take backend-native key *names*, not characters,
  and resolve no aliases (that is `send_keys`'s `{}` grammar);
  `type_text` is the keymap-aware path and types into whatever already has
  focus; `windows()` is ordered bottom-to-top, so the topmost window is
  `[-1]` -- the convention `find_window`/`window_at` already resolved ties
  with, documented only on them before; `wait()` is almost always the wrong
  tool, with the per-condition waits named; `geometry`/`move_window`/
  `resize_window` are requests a window manager may clamp or refuse, and
  reading a position back after setting it is unreliable on GNOME's
  XWayland; `screens()` has no primary flag and no per-output position;
  `activate_window` asks once without waiting, and on macOS has to activate
  the *application*, not just raise the window; `set_clipboard` is text-only
  and an X11 selection can vanish with its owning process. Three carry this
  session's own findings: `active_window()` reporting the right window is
  *necessary but not sufficient* for keystrokes to land there (confirmed
  live on macOS, where another process's panel took every keystroke while
  changing no window-manager focus), and `window_at()`/`element_at()` are
  the authoritative check for what a coordinate click will really hit
  (confirmed live, where a widget's centre fell outside its own window,
  landed on the Dock, and launched an unrelated application that then held
  the keyboard for the rest of the run). The six role shorthands
  (`button`, `text_field`, `dropdown`, `checkbox`, `menu_item`, `link`)
  gained their shared contract -- exact name matching, `within=` scoping,
  `ElementNotFound` rather than `None` -- documented once above them rather
  than repeated six times.
- **New troubleshooting entry for `BackendCallTimeout`**, including the
  table that separates it from a `wait_for_*` timeout (one call that never
  returned, versus a condition that never became true), what to do in the
  order worth trying, the `backend_options={"atspi": {"call_timeout": ...}}`
  spelling, and the caveat that raising the error does not kill the call,
  so retrying in a loop accumulates stuck threads.
- **`AtspiBackend.__init__`'s `call_timeout` documentation corrected.** It
  claimed to cover `find_elements`/`extents`; it now lists every backend
  method that honours it, and records the known limitation that `Element`'s
  own methods are bounded to the module default instead, since an element
  holds no reference back to the backend that produced it.

## [0.16.3] — 2026-10-05

### Documentation

- **The front-page demo GIF was updated.** The animated demo shown in the
  README and on PyPI was adjusted; it ships with this release because PyPI
  renders the README from the release's own files rather than from the live
  repository.

### Fixed

- **`connect()` advertised `SCREEN_CAPTURE` on GNOME Wayland and then refused
  every whole-screen capture.** On a Mutter session with `spectacle` installed,
  the capture factory selected it as the only capture member, so the capability
  report read `[yes] SCREEN_CAPTURE` -- and `screenshot()`,
  `screenshot(region=...)` and `locate_image()` all failed. Spectacle is KDE's
  screenshot tool: it captures through KWin and exits non-zero everywhere else,
  printing *"Spectacle requires KDE Plasma's KWin compositor"*. Found torturing
  a live Fedora 44 / GNOME Shell 50.0 Wayland session, where a plain `connect()`
  composed `atspi+uinput+capture:spectacle+imagesearch:compare+x11`, declared
  the capability, and then the first `screenshot()` raised spectacle's own
  error. `hints.py` already knew the honest answer -- no screenshot tool can
  work on GNOME, and the Screenshot portal can, via
  `connect(backend="portalcapture")` -- but the branch that prints it was
  unreachable while `capture_tools` was non-empty.

  `spectacle` now carries `mutter_incompatible`, and `grim` -- which reads
  frames over wlr-screencopy, a protocol Mutter and KWin alike do not
  implement -- carries `wlroots_only`. The capture factory and
  `Environment.capture_tools` gate each on the session's compositor, the same
  way input tools already did. On GNOME Wayland a plain `connect()` now reports
  `SCREEN_CAPTURE` as unsupported, with a `CapabilityUnsupported` that names
  the opt-in portal, and `pyguitest doctor` prints the screenshot hint it
  always intended to. Window capture (an X11/XWayland client's own drawable) is
  unaffected.

- **A capture failure on GNOME read `...the desktop then remembers.. Run
  \`pyguitest doctor\``.** The shared reason string ended in its own period and
  the error appends a `. Run ...` tail, so the stop doubled; the reason no
  longer ends with one.



## [0.16.2] — 2026-10-03

### Fixed

- **`Element.text` and `Element.value` reported the value from before the write
  that changed it.** Both read `kAXValueAttribute` through the memoizing
  `_read`, which exists for a measured reason: a read is a cross-process round
  trip (1.83 ms over SSH), and an attribute that *identifies* an element cannot
  change while the element is the same element. A value can. The application
  changes it under a held element -- a field the user types into, a window whose
  document loads -- and `set_text` changes it too, so a script that wrote a field
  and read it back was told what the field held *first*. Measured on a live Mac
  as `''` from a field that had just been given a string, which reads exactly
  like a `set_text` that silently did nothing, and sent a live probe chasing the
  wrong end of the write.

  `checked` reads that same attribute and had always read it fresh, as do
  `selected`, `expanded`, `focused`, `selectable` and `expandable`; `text` and
  `value` were the two properties that remembered a value the caller had just
  written. Both now read through `_state`, which never remembers.

  The suite agreed with the bug until now, because the macOS fake recorded a
  value write without applying it -- a real element answers what it was just told
  to hold -- so the fake applies the write, and four tests pin the read-backs:
  the two properties read the attribute on every call (the count of reads is the
  assertion), a field the application changed under a held element reads the new
  text, a slider moved under one reads the new position, and a field written
  through `set_text` reads back the string it was given.

  Re-running the same probe against this fix on the live Mac is what closes it:
  the field answers `'pyguitest wrote this over ssh'` where it had answered
  `''`, from the same `Element` that performed the write.

- **`windows()` listed windows a window manager would never manage, so it
  answered differently depending on whether one was running.** The fallback for
  a desktop whose window manager maintains no `_NET_CLIENT_LIST_STACKING` walks
  the raw X tree, and that walk was unfiltered: on a display with no window
  manager it listed GTK's override-redirect popups -- a combo box's drop-down, a
  menu -- and the accessibility bridge's own hidden 10x10 toplevel, each titled
  after the program and sharing its application's pid. An EWMH client list holds
  none of them, because a window manager takes a window on only after a
  `MapRequest` and never takes on an override-redirect one.

  The visible cost was `window_at`: measured live, a combo box's drop-down
  landed over the widget the pointer was asked about, so `window_at` named the
  popup where a window manager's own list names the application's window --
  deterministically, 40 asks out of 40, for every point the drop-down covered.
  Anything matching on pid then saw one application as several windows, which
  is exactly what a recorder resolving a click through both the accessibility
  tree and the window list depends on not happening: it refused the element it
  had resolved correctly, and the click came out as a bare coordinate.

  The tree walk now stands in for the set a window manager maintains: mapped,
  and not override-redirect. `_NET_CLIENT_LIST_STACKING` is left exactly as the
  window manager reports it, minimized windows on it included -- it unmaps those
  clients by design, so filtering there would hide windows a caller can still
  restore.

## [0.16.1] — 2026-10-01

### Changed

- **The package metadata links its two siblings.** `[project.urls]` gains
  `recorder` (pyguitest-recorder, which `pyguitest record` hands off to) and
  `python-libei` (the `eiinput` backend's library), so the PyPI sidebar leads from
  a GUI-automation search to the recorder and to the Wayland input library. The
  description, keywords and classifiers were checked against what is shipped and
  left as they were.

### Documentation

- **`geometry()` means a different rectangle depending on which backend answers.**
  On GNOME with the extension, a plain `connect()` reports the window's visible
  frame and the X11 backend reports its client area: 37 pixels apart for a GTK3
  window under XWayland on GNOME Shell 51.0. `docs/troubleshooting.md` records the
  measurement, what it broke (pyguitest-recorder's window-relative coordinate
  clicks, which replayed 37 pixels too high), and the pinned session that avoids
  it. The mismatch itself is not fixed: which rectangle `geometry()` means is a
  design decision across backends.

- **On GNOME, XTest injection raises a consent prompt, and `connect()`'s list order
  decides whether it is the injector.** Naming `x11` ahead of the input backend
  made every pointer and keyboard call raise `xdg-desktop-portal-gnome`'s "Allow
  Remote Interaction" dialog on GNOME Shell 51, with the script carrying on behind
  it. `docs/input.md` now says so, with the measured versions, the ordering that
  avoids it, and what was not established. Found when a replay harness pinned its
  backends in the wrong order.

### Fixed

- **`Element.click()` on a GTK switch raised `ElementNotActionable` on GNOME, though
  the switch publishes an action.** AT-SPI's `click()` acted only through an action
  named `click` or `press`; a `GtkSwitch` publishes `toggle` alone, so the click fell
  to a coordinate click, which on GNOME needs the ponytail daemon. UI Automation's
  `click()` already acts through `toggle`, and pyguitest-recorder counts `toggle` as
  a click action on every platform, so a recorded click on a switch was rendered as
  `.click()` and failed on replay. Found replaying a recorded session against a live
  GNOME Wayland desktop. `click` and `press` still win where an element has them.

- **Every uinput pointer move landed one pixel short, and the last row and column
  could not be reached.** The virtual device declared its absolute axes as
  `0..width`, but libinput maps a value onto the screen as
  `(v - min) * size / (max - min + 1)`, so that spreads `width + 1` values over
  `width` pixels. Measured on a real 1920x974 GNOME Wayland session with a
  fullscreen probe window logging true root coordinates: a move to (523, 220)
  arrived at (522, 219), (1919, 0) at (1918, 0), and 198 of 200 targets were
  off by a pixel. The axes are now declared `0..size-1`; the same 200 targets
  landed exactly, 199 of 199 that produced a motion. A one-pixel error is
  invisible on a button and decisive on a scroll bar, a window border or a
  1px-wide splitter. Found while validating recorded-and-replayed GUI sessions
  against a live desktop.

- **Without `xrandr` and without a recognised compositor, uinput was sized for
  1920x1080 and said nothing.** On a 1920x974 display every `move_mouse()` then
  landed about a tenth of the screen too high -- a click meant for a text field
  pressed a toolbar button. The environment that triggers it is ordinary: Fedora
  ships no `xrandr`, and a shell with no `XDG_CURRENT_DESKTOP` (an SSH session
  into a running desktop, `sudo`, a service, a container) gives no compositor to
  ask. `_screen_size` now reads the X root window's size over python-xlib as its
  last X11/XWayland source, which is the number `xrandr` would have printed since
  XWayland sizes the root to the compositor's layout. It says nothing, as before,
  where python-xlib or a reachable display is missing.

- **A screenshot region that hangs off the screen came back as a smaller or
  empty image.** On GNOME and KDE the capture tools have no rectangle mode, so
  the whole screen is captured and cropped with ImageMagick, which does not
  refuse a rectangle outside the image: `50x50+-10+5` of a 200x100 screenshot
  is 40x50, and `50x50+300+5` is a 1x1 image with a warning and exit 0 -- a
  plausible picture of the wrong thing, the outcome `check_region` exists to
  prevent. Found by working through an external audit's region-handling
  questions against the code. The crop path now raises `ValueError` naming the
  screenshot's size when the region has a negative origin or is not wholly
  inside it. The PNG size reader moved to `pyguitest.png.png_size` so the
  backends can share it.

- **The documentation said window titles were regexes; a plain string is
  matched literally.** `docs/recipes.md` and `docs/ai-assistants.md` both
  said `find_window` and its siblings match a regex, so `find_window("^Save")`
  looked right and matched nothing. A plain string is escaped and matched
  as a substring, and only a compiled `re.Pattern` is a pattern, as the code
  has always done. Found in a docs review read as a new user would read
  them, which also turned up the rest of this entry.

- **`pyguitest doctor` on a Mac told you to connect with `macquartz` alone.**
  That session injects input but has no elements or windows. The hint now
  names `connect(backend=["macquartz", "macos"])`, the combination validated
  on a real Mac.

- **Setup and troubleshooting docs corrected against the code.** A clean
  virtualenv showed `python -m pyguitest` does not work from a source checkout
  without installing, which two pages claimed. `troubleshooting.md` chained
  `.click()` onto `wait_for_element`, which returns `None` on timeout (now
  `expect_element`), called a private X11 method through the session, blamed
  `BackendUnavailable` on a plain `connect()` (which never raises it), and
  called pointer and key-state reads X11-only. `input.md` still said Windows
  key events carried no scan code, which 0.16.0 changed. CONTRIBUTING.md,
  the developers index and ADR 004 still described the `macos` backend as
  opt-in; only `macquartz` is. `install.md` had two Windows paragraphs inside
  its macOS section and gave the SPDX license example as MIT. The examples
  README's platform table predated the GNOME extension and the Windows and
  macOS backends, and the extension README quoted a stale `version-name`.

### Documentation

- **macOS setup in one place.** `install.md` now has a permissions table
  (Accessibility, Screen Recording, PostEvent: what each is for and what its
  absence looks like) and shows how to connect with input. `getting-started.md`
  gains a macOS install line and short per-platform notes, and
  `troubleshooting.md` a macOS entry.
- **The virtualenv note moved up.** A virtualenv needs
  `--system-site-packages` to see the distribution's AT-SPI packages, which
  was the last line of a table section; it is now in the README, in
  getting-started and at the top of that section.
- **Tone and length.** Project history and debugging stories on user-facing
  pages were cut down to the behaviour they explain, which CHANGELOG.md and
  validation.md already record. `troubleshooting.md`'s table of contents now
  lists every entry, and `structure.md`'s registry table every backend.

## [0.16.0] — 2026-09-30

### Fixed

- **A full-desktop screenshot on Windows took over three seconds.** `_dib_rows`
  read the capture buffer through ctypes' `.raw` once per row, and `.raw` copies
  the whole buffer every time it is touched -- so a 1920x1080 capture copied 8 MB
  1080 times, 2.65s of a 2.77s screenshot when profiled. The buffer is read once
  now: 3.37s became 0.19s on the same desktop. Every `locate_image` call, which
  captures the whole desktop first, got the same saving.

- **`wait_for_window` dropped a compiled pattern's flags wherever window events
  exist.** On `win32`, GNOME Shell, KWin, sway and niri, Session handed the backend
  `pattern.pattern` -- the source string -- so `re.compile("editor", re.I)`
  arrived as a case-sensitive `"editor"`. Found live on Windows:
  `find_windows` with that pattern found the window, and `wait_for_window` with the
  same one timed out, and the same again on GNOME Shell 51. A compiled pattern now
  reaches the backend as itself, which `re.compile` hands back unchanged; a plain
  string still goes over escaped. Re-measured on both: found in 0.01s.

- **Keys injected on Windows carried no scan code and no extended bit.** The
  docstring said Windows fills both in from the virtual key; measured through a
  separate process's low-level keyboard hook, it fills in neither -- End, Home,
  Shift and Right Control all arrived with scan code 0 and the extended bit clear,
  a key no keyboard sends. `_EXTENDED_VK`, the table that exists to set that bit,
  was never read. Each key event now carries the scan code the active layout gives
  its key and `KEYEVENTF_EXTENDEDKEY` for the navigation cluster and the right-hand
  modifiers, re-measured live with NumLock off and on.

- **`get_clipboard()` on Windows could return text from past the terminator.**
  `CF_UNICODETEXT` ends at its first NUL, but only *trailing* NULs were stripped,
  so bytes an owner left after the terminator came back as part of the text. The
  text now ends at the first NUL.

- **On macOS, `find_window` picked the rearmost of two windows sharing a title.**
  `MacosBackend.windows()` returned the window server's front-to-back order, where
  every other backend returns bottom-to-top and `find_window`/`wait_for_window`
  take the last match as the topmost. Measured with two overlapping windows: it
  named the one behind, whichever that was. `windows()` is bottom-to-top now and
  `active_window` reads its last entry.

- **`double_click()` on macOS was two single clicks to any Cocoa application.**
  AppKit reads a double-click from the event's click count, and `macquartz` never
  set one, so both presses said 1: double-clicking a word in TextEdit selected
  nothing. Presses of the same button inside the user's double-click interval and a
  few points apart now count up, as the window server counts hardware clicks, and
  the word is selected.

- **`drag()` on macOS dragged nothing.** A move posted while a button is held has
  to be a `...MouseDragged` event; `macquartz` posted `kCGEventMouseMoved`, which is
  not delivered as a drag -- a canvas saw the press and the release and no motion
  between them, and the release landed where the press had. Moves under a held
  button are drag events now, and the same drag delivers 44 motion events and ends
  where it was aimed.

- **`locate_image` answered in capture pixels where it promised screen
  coordinates.** It captured the whole desktop and took the image's pixel (0, 0)
  to be screen (0, 0) at one pixel per unit -- wrong on a Windows desktop with a
  monitor left of or above the primary, whose virtual desktop starts at a
  negative coordinate, and on a Retina display, where a capture is two device
  pixels per point. The new optional `GUIBackend.desktop_region()` says where a
  whole-desktop capture starts -- `win32` answers its virtual desktop, `macos` the
  main display in points -- and the scale is read off the captured image's own
  size against it. `within`'s rectangle goes into image pixels the same way, and
  is clipped to the image, so a window hanging off the screen searches the part
  that is on it and one entirely off it finds nothing rather than handing
  ImageMagick a negative crop. A backend with no answer keeps the old reading,
  which is right on any single-monitor, non-HiDPI desktop. Re-measured live on
  Windows against a known rectangle: found exactly, with and without `within`.
  Neither a second monitor nor a Retina display was available, so those two cases
  are covered by tests rather than a live run.

- **An image search could return a match that did not fit on the screen.**
  ImageMagick 7.1.2 scores placements that overhang the image, filling the overhang
  from its default "edge" virtual pixels -- so a dark, flat template "matched" a dark
  bottom edge: a 10-row match at row 97 of a 100-row image, measured, and on a real
  desktop a 40-row match at y=1079 of 1080 -- on Windows and on Fedora's build
  alike. A placement that overhangs the image searched is now refused with an
  error naming the cause rather than handed back as coordinates to click.
  Changing the virtual pixels instead was tried and rejected: `-virtual-pixel
  background` cured it on the Windows build and stopped Fedora's 7.1.2-32 finding
  exact matches at all.

- **A selected radio button read `checked=None` on Windows.** UI Automation
  publishes a radio button as a SelectionItem rather than a Toggle, and `checked`
  only asked the Toggle pattern -- so a set radio button answered None and
  `checkable` False, where AT-SPI reports the same button CHECKED and macOS its
  value as 1. `expect_checked(role=Role.RADIO_BUTTON, ..., checked=True)` passed
  on Linux and failed on Windows against a button that was plainly selected,
  measured on pyguitest-recorder's probe window. A radio button's `checked` is
  now its selection state there, and it is `checkable`.

- **`window_element()` took seconds per call.** It searched the whole desktop's
  accessibility tree once for each of its three window roles, and every search
  scoped `within=` it paid that again: 4.24s per call measured on Windows 11,
  4.55s on macOS 26.7 and 7.72s on GNOME Shell 51. It was enough to push
  pyguitest-recorder's own live Windows check past its 90-second watchdog, which
  stopped the recording part-way through the script it was driving. A window's
  element sits near the root on every backend -- a top-level child on UI
  Automation, an application's direct child on AT-SPI and macOS -- so those two
  levels are searched first, and the full search is kept as the fallback. The
  decoration-proxy rule from 0.15.1 holds either way: where `find_window` names a
  process and the shallow levels have no window from it, the full search still
  decides. The same element comes back on all three desktops, now in 0.11s, 0.62s
  and 0.07s.

- **`wait_window_close(window)` could block forever on a window that had just
  closed.** Where window events exist it checked that the window was still open
  and *then* subscribed -- and a window that closed in between, which is the
  ordinary sequence of clicking Close and waiting for the window to go, produced
  no close event the subscription could ever see. With `timeout=None` the call
  never returned; with a timeout it sat out the whole of it before answering.
  `wait_for_window` had the same gap for a window opening in between. Both now
  wait on events in slices of at most a second and check the current state again
  between them, so a missed event costs at most one slice, while an event that
  does arrive still ends the wait at once -- measured on Windows 11, a window
  opening 2.5s in was found at 2.75s and one closed by another process 1.5s in
  was reported closed at 1.58s.

- **`Application.restart()` left the old process's pipes to the garbage
  collector.** Each came back as a `ResourceWarning` under `-X dev`, twice per
  restart of a program started with `stdout=PIPE`. They are closed now -- not
  drained, since a grandchild holding a pipe would make a drain block -- and the
  docstring says the old process's captured output is discarded.

- **macOS reported a tooltip as `help tag`.** That is AX's private word, spelled
  out by the camel-case fallback; at-spi and UIA both say `tool tip`, so a script
  written against either found nothing on a Mac. Measured on macOS 26.7: hovering
  a TextEdit control adds exactly one `AXHelpTag` to the application's tree, and
  `gui.elements(role="tool tip")` now finds it.

## [0.15.1] — 2026-09-29

### Fixed

- **The front page's cross-references were dead on PyPI.** `README.md` is also the PyPI
  long description, and PyPI renders it alone -- it serves no repository files beside it --
  so all 23 relative links in it (`docs/install.md`, `CONTRIBUTING.md`, `LICENSE`,
  `examples/`, the `docs/developers/` index, and every `docs/` page the Documentation list
  names) were 404s for anyone reading the package page rather than the repository, which is
  where most people meet the project. They are absolute URLs now, and `tests/test_docs.py`
  holds two lines around them: the README may carry no relative file link at all, and every
  absolute link into this repository has to name something that exists -- the question the
  relative-link check asks of the pages under `docs/`, asked of the URL rather than the
  path.

- **Every `CapabilityUnsupported` message now says what to do about it.** The exception
  carried the capability, the backend and the reason, and stopped there -- so the commonest
  failure in the package, a capability this desktop cannot serve at all, read like a bug in
  it rather than a property of the machine. The tail is appended in the exception itself,
  because it is one sentence at all sixty-odd raise sites and a sentence repeated sixty
  times is a sentence that drifts; `PermissionRequired` gets its own, since no install
  closes a missing grant, so that one names the grant and keeps the report for what is left
  after it. Call sites with something more specific to say can pass `hint=`.

- **The capability table names the scale its tier numbers are on.** `T3 per-desktop
  backend` and `T6 deliberately prevented` are Wayland implementation costs, and
  `pyguitest debug` prints that table from Windows and macOS too, where they read as a
  verdict on the desktop in front of you. One caption line now opens
  `CapabilitySet.report()` and says which question the numbers answer; it lives in the
  report rather than in each caller because the report is what gets pasted into a bug
  report.

- **`pyguitest --help` names the command that has no subcommand.** `pyguitest` on its own
  prints the capability report -- the thing a reader reaching for `--help` is most often
  after -- and it was the one behaviour the listing could not show, since every other
  command is a subparser argparse names by itself. The report's own ending went the same
  way: when `hints_for()` has nothing installable to suggest, the output used to stop after
  a table with `[ no]` in it, which reads as "and nothing more to say" where the truth is
  that the gaps are properties of the desktop rather than a missing package; it now says so
  and names `pyguitest debug`.

- **The two environment variables the package reads are written down.** `PYGUITEST_SCREENSHOT_DIR`
  and `PYGUITEST_DOGTAIL_LOGS` were described only in the docstrings of the calls that read
  them, one of which sits in the middle of a 3000-line module -- a knob nobody can find is a
  knob that does not exist. `docs/install.md` documents both, including why dogtail's import
  noise is swallowed and what turning it back on is for, and `tests/test_docs.py` now scans
  `src/` for `PYGUITEST_*` and fails if a third one appears undocumented anywhere the user
  reads.

- **The Windows line in the environment summary says whose DPI awareness it reports.** It
  read `dpi per-monitor`, after the build number and the edition, which reads as a property
  of the display; it is the *process's* awareness mode, and it decides whether the
  coordinates this process reads back and the pixels `SendInput` takes are in the same
  space. An empty probe said `unknown`, which suggests the OS declined to answer, when the
  mode is always defined on Windows and an empty string means both probes
  (`GetThreadDpiAwarenessContext`, then `GetProcessDpiAwareness`) went unanswered; it says
  `not reported` now.

- **`docs/validation.md` opens with what has been run, sorted by desktop.** The file is
  3600 lines of live runs in the order they happened -- the right order for reading how
  something was found, the wrong one for asking whether your own desktop has been tried at
  all. The list at the top is the same record grouped by platform (GNOME, KDE, Ubuntu, X11,
  Windows, macOS, sway), with "not run live" reachable from it, since that is the half that
  stops the rest being a promise. The in-page anchors it links through are checked now as
  well, not only the top-of-page contents bullet lists.

- **The contributor map named the wrong file for two of its entries.**
  `docs/developers/structure.md` listed `adr-001` through `adr-003` and omitted
  `adr-004-macos.md` altogether, and described `session.py` as "runtime environment
  detection" while `Session` -- the class a contributor is usually looking for, and the
  reason `session.py` is 3000 lines of `Environment` rather than of `Session` -- lives in
  `__init__.py`. Both lines now say what is where.

- **`docs/api.md` promised a "session default" timeout that no session has.** The Waiting
  section's intro read "`timeout=None` uses the session default" — hand-written prose in
  `scripts/gen-api-docs.py` rather than text pulled from a docstring, which is why the
  generated-docs test had nothing to disagree with. No such default exists: `Session.__init__`
  takes no timeout, `connect()` forwards none to it, and every `wait_*` here defaults it to
  `None`, `sync` (1.0s) being the only exception — and `None` is not a shorter default, it is
  no deadline at all, which is what `_poll_until` builds from it. So the one thing that
  sentence invited a reader to do, drop the `timeout=` and take the default, was the one
  thing that waits forever; the docstrings it sat above had said so all along
  (`wait_for_window`: "None waits indefinitely"). Found from the recorder side, where
  generated scripts now carry literal, unscaled seconds on every wait: that makes deleting a
  number to take a default the obvious edit a reader makes, and the intro was wrong about
  exactly that case. It now says what the docstrings say, and names `sync` as the exception it
  is, and the other half of that sentence went the same way: "unless the backend can do better"
  now says what better is — `SetWinEventHook` on Windows, a compositor event stream on GNOME
  Shell, KWin, sway and niri — and that macOS, every X11 session and any wait naming `app_id`
  polls every `interval` instead. `Session.wait_for_window`'s own docstring said "sway today",
  which stopped being true when the KWin, GNOME Shell and win32 backends gained
  `WINDOW_EVENTS`, so it names them too, and names macOS and X11 among the pollers.

- **Three more pages were platform-blind: the ones that teach waiting and input.** Found by
  asking, for each paragraph, which platforms it names and which it only looks like it does.
  `docs/recipes.md`'s X11::GUITest cheat sheet put `GetMousePos` in one row with
  `IsKeyPressed` and four others, and followed it with "it can be ported to X11, XWayland and
  Windows" — true of the row, false of the pointer: `pointer_position()` is an ordinary call
  on macOS, which `docs/api.md`'s generated table has said all along (`POINTER_QUERY` is
  `MacosBackend`, `Win32Backend`, `X11Backend`; the other five are two backends). The row is
  split so each case reads as itself, and the sentence after it gives macOS its half.
  `docs/input.md` documented Windows' three injection routes, the Unicode one it picks, and
  the two spellings that differ from X11's, and said nothing at all about a Mac's — where keys
  are named after the legend printed on them (`Super_L` is `command`, `Alt_L` is `option`) and
  `Delete`/`BackSpace` are a collision rather than a spelling difference. It has that section
  now, with the PostEvent grant that stands in for a consent prompt, and its intro no longer
  reads as though four Linux routes were all of them. `docs/getting-started.md` said "every
  wait in pyguitest is a wait for something observable" with `wait(seconds)` and
  `sync(timeout)` in the API beside it; it now names those two exceptions, says `timeout` is
  in seconds with `None` meaning indefinitely, and says which platforms answer a window wait
  with an event rather than a poll.

- **The README's status line named the platforms it had been run against and left macOS out,
  twenty lines above the paragraph saying macOS has driven a real Mac.** `docs/validation.md`
  has carried eight macOS sections since 2026-09-26 — the `macos` backend through the AX read
  path, `macquartz` through an event tap, a `Recorder` round trip, and `locate_image` against a
  real desktop — more than Xfce and a plain X11 session have between them. The sentence's own
  hedge already covers what is narrower about that evidence: "much of it has been run, some of
  it has not" claims that a real session of that kind was driven, not how far each was taken,
  and `validation.md` keeps the limits (one machine, one grant history, no event feed under
  `wait_for_window` yet). The list reads "GNOME, KDE, sway, Xfce, X11, GhostBSD, Windows 11 and
  macOS sessions" now, and lines up with the platform table twenty lines below it. Found by
  asking that sentence which platforms it names and which it only looks like it does — the same
  question the entry above came from. GhostBSD stays, though `validation.md` records no BSD
  run: that claim is the recorder's own live GhostBSD session, and whether a list pointing at
  `validation.md` should carry it is a separate question, not one this change settles.

- **`window_element` could return a same-named decoration instead of the real window.**
  Found live on a real GNOME/Mutter desktop, recording an X11 client with the
  pyguitest-recorder settings pass: an application with no client-side decoration gets a
  second, shell-owned AT-SPI application (`mutter-x11-frames`) that publishes its own
  `frame` carrying the *exact same title* as the real window -- chrome and a `Close`
  button, none of the application's own widgets underneath. `window_element` matched by
  name alone across every AT-SPI application on the desktop, with no way to prefer one
  over the other, and `mutter-x11-frames` enumerated first -- so it returned the
  decoration, and every element search scoped `within=` it found nothing at all, silently.
  `find_window` was never fooled, because it answers from the window manager's own list
  rather than the accessible tree and that proxy is not a real toplevel there; `window_element`
  now uses its `pid`, where one is available, to prefer the element that actually belongs
  to the window rather than merely sharing its title, and falls back to the previous
  name-only match exactly where it always has -- no window in `find_windows`, a backend
  that fills no `pid`, or a backend with ELEMENT_TREE but no WINDOW_LIST, which used to
  raise `CapabilityUnsupported` out of the new lookup instead of falling back.

### Changed

- **The README no longer opens by defining pyguitest against a 2005 Perl module.**
  "It is the Python successor to X11::GUITest" was the second sentence a new reader saw,
  ahead of anything about Wayland, Windows or macOS support -- and the Status line right
  below it led with "covering every X11::GUITest export" rather than with what the
  capability list actually covers now. Read cold, both read as "this exists to replay an
  old X11 API," which undersells a tool whose own platform table two screens down lists
  five session kinds that have nothing to do with X11 at all. The migration scanner
  paragraph and two documentation-link blurbs named it too, for the same reason each time:
  it was the shortest way to say "the thing this replaces," not a claim about current
  scope. All five are reworded to describe the same real features -- cross-platform
  automation, the Wayland-tier scanner, the porting cheat sheet, the 50-export audit --
  without leading with, or naming, X11::GUITest. Nothing about the migration tooling
  changed: `pyguitest migrate`, `docs/recipes.md`'s cheat sheet and
  `docs/developers/wayland-audit.md`'s own title (which is specifically about that
  module and keeps the name) are untouched.

## [0.15.0] — 2026-09-27

### Added

- **`WINDOW_CAPTURE` on Windows, through `PrintWindow` with `PW_RENDERFULLCONTENT`.**
  `screenshot(window=...)` on Windows used to be a crop out of a screen shot —
  `CompositeBackend` looking the window's rectangle up through `WINDOW_GEOMETRY` and
  cutting it out of a full-screen grab — so anything stacked on top of the window was in
  the image, and a window hanging off the edge of the desktop was clipped.
  `Win32Backend` now declares the capability and reads the window's own pixels instead:
  `PrintWindow` asks the window to draw itself into a bitmap of ours, so the screen is
  never consulted. Measured on Windows 11 build 26200 with a probe window deliberately
  occluded by a second one in another process — the capture came back with the probe's own
  pixels while the same rectangle captured as a `region` came back showing the occluder.
  The flag is load-bearing rather than decoration: Calculator, whose client area is
  DirectComposition's, answered **no** non-black pixels at all without it and 101,655 with
  it. Two limits are documented rather than hidden. A minimized window is refused, because
  `PrintWindow` there *succeeds* and returns the parked frame — 249x43, mean brightness
  213 when measured — rather than the window's contents. And the image is the rectangle
  `geometry()` reports, which includes the invisible resize border DWM keeps around a
  window: 9px on the left, right and bottom, black in the image, deliberately not cropped
  so that the image and `geometry()` cannot disagree.

  The live run also caught a bug no fake could. The bitmap the capture draws into was
  deleted before its pixels were read back, which `GetDIBits` answers with
  `0 of 300 scanlines` — and the screen path read its pixels the same way from the same
  helper, so it carried the same defect. The suite had been green because the fake kept
  answering after `DeleteObject`; it now ends an object's life when Windows does, and two
  tests assert the read happens first — putting the deletion back fails them with the live
  message. See `docs/validation.md`.

- **`CLIPBOARD` on macOS, through the `pbcopy`/`pbpaste` the OS already ships.** A Mac had
  no clipboard support at all — `supports(Capability.CLIPBOARD)` answered `False` and
  `get_clipboard()` raised — while `docs/validation.md` claimed in one paragraph that
  `clipboard.py` owned `pbpaste`/`pbcopy` and admitted in another that the capability was
  missing outright. An external review read the first paragraph, reported the feature as
  implemented-but-unvalidated, and that is how the contradiction surfaced. Both names were
  in fact absent from `tools.CLIPBOARD_TOOLS` and from `clipboard.py`'s read/write tables;
  they are now registered, so a Mac gets `CLIPBOARD` from the tool backend the way it already
  got `SCREEN_CAPTURE` from `screencapture` — nothing to install, no extra needed, and no
  PyObjC pasteboard binding to maintain.

  Two measured platform facts shaped it. `pbcopy` **does not fork**: it hands the value to
  the user's pasteboard server and exits, so unlike `wl-copy`/`xclip`/`xsel` it is
  deliberately not in `_FORKS_ON_WRITE` and keeps its captured stderr. And **every
  invocation of it rewrites the pasteboard** — `pbcopy --version < /dev/null` exited 0 and
  left the clipboard empty, and `pbcopy -h` cleared it too — so `ExternalTool` grew a
  `probe_version` field (default `True`, `False` for `pbcopy`) and `version()` answers `None`
  for it rather than destroying whatever the user had copied to fill in a version column.
  Every version probe now also runs with `stdin=subprocess.DEVNULL`, since a probe that
  inherits stdin can block on it. A Mac keeps one selection, so `primary=True` raises
  `CapabilityUnsupported` instead of being aliased to the clipboard — the same choice
  `portal.py` makes — and never answers from a selection the caller did not ask about.

- **`WINDOW_CAPTURE` on macOS, through `screencapture -l`.** A Mac could not capture one
  window natively: `screenshot(window=...)` was the composite's crop path — the
  rectangle resolved by `macos` and cut out of a whole-screen `screencapture` — so
  anything stacked on top of the window was in the image and a window hanging off the
  edge of a display was clipped, and `supports(Capability.WINDOW_CAPTURE)` answered
  `False` there. `MacosBackend` now declares the capability and its `capture()` passes
  the `CGWindowID` every `Window` already carries to the argv builder `capture.py` has
  had since it was written — ADR 004 §1's mechanism, finally with a caller.

  The provider is the window-listing backend rather than the tool backend that owns
  that argv, and it has to be: a `Window`'s handle is backend-private, so a composite
  hands one back only to the member that issued it (`CompositeBackend._issuer`), and on
  a Mac the member that issues window numbers is the AX/CoreGraphics join.
  `capture:screencapture` still declares no `WINDOW_CAPTURE` and still owns whole-screen
  capture, so there is one provider and no ambiguity about which route a window takes —
  the composite's first route simply fires where it used to fall through to the crop.

  Screen Recording gates it, so true to `capture.py`'s own treatment of `screencapture`
  the capability is declared whether or not the grant is in place and refused at the
  call: `capture_window_id` checks it *before* the tool is spawned, so a Mac that has
  denied the grant gets a `PermissionRequired` naming the grant and the interpreter
  instead of the uniformly black PNG that is what `screencapture` writes when denied. It
  is deliberately not withdrawn the way the AX-gated half is — Accessibility buys none
  of this route. Running the tool, the timeout and the "did it write anything" check
  moved to module level in `capture.py` (`_run_tool`, `_check_written`) so both callers
  share one copy rather than macos.py growing a second.

  **Measured on a live Mac, and the live run changed the code.** The argv now carries
  `-o`, which is what makes the image the rectangle `geometry()` reports: the same window
  came back 388x340 without it against a `geometry()` of 320x272 -- the drop shadow as
  black padding, 68 pixels more in each direction for the inactive window measured and
  112 for the key one -- and exactly 320x272 with it. The run also confirmed what the
  route is *for*: with a second window created over the target's centre, the target's
  image kept its own colour at that pixel while the same rectangle cut out of a screen
  shot held the occluder's, and `window_at()` named that occluder at the same
  coordinates, so the comparison had a control rather than an assumption. A window
  hanging off two edges of the display (`geometry()` `(-60, 603, 320, 272)` on a
  1280x800 screen, which took an override of `constrainFrameRect:` to arrange, since
  `NSWindow` otherwise moves a window back onto the screen) came back whole at its full
  size with its own pixels where the screen has none -- and the region route *silently
  clamped* the same rectangle to 260x197, which is the difference between the two routes
  in one pair of measurements.

  One failure cannot be caught, and the run is what showed it: a window that has **closed
  since its id was read** gives exit 0 and a black image of the shadow-padded size, so
  the "did it write anything" check passes and the caller gets a picture of nothing. An
  id that never named a window is the other case -- exit 1, `could not create image from
  window`, no file, which `_run_tool` raises on. The first is written down at
  `capture_window_id` rather than detected, because a genuinely black window is a
  legitimate screenshot of something. See `docs/validation.md` for the run and
  `docs/developers/adr-004-macos.md` for the decision.

  The size assertion is a live test now, because this is the one part of the route a
  fake cannot reach: `tests/test_macos.py`'s `TestLiveWindowCapture` captures a real
  titled window, reads the PNG's IHDR and checks its dimensions against the rectangle
  `geometry()` reports. It skips without PyObjC or without the grant, so CI skips it and
  a development Mac runs it, and it was falsified before being trusted — with `-o`
  removed it fails with `(432, 384)` against `(320, 272)`.

  What "checks against" means came out of the live run, because `screencapture -l` does
  not document its unit: on a display whose backing scale is above 1 the image comes
  back in backing pixels, so the assertion accepts the rectangle in *either* unit — the
  points `geometry()` reports, or those points multiplied by the backing scale of the
  display the window is on. The factor is read from that display and not from
  `Screen.scale`, which is not the same number: measured on a Mac, a display of
  1280x800 points with 1280x800 pixels has a backing scale of 1.0 while `Screen.scale`
  answers 0.75, and at that scale the accepted set collapses to the strict size this
  test always asserted — a real title-bar window at `geometry()` 877x499 came back
  877x499. No display with a backing scale above 1 was available to run, so that branch
  is exercised by the fake rather than measured; the shadow-padded image `-o` exists to
  crop is still rejected at either scale (989x611 for that same window, 112px wider and
  taller), so the tolerance did not buy the size check away. The arithmetic is a plain
  function over (width, height, scale), which is why
  `TestTheWindowCaptureSizeTolerance` can cover both units and the sizes that must stay
  rejected without a Mac. See `docs/validation.md` for the run.

### Fixed

- **`get_clipboard()` on Windows names the cause a desktop actually has.** A clipboard
  holding copied *files* — the ordinary way a Windows user's clipboard stops being text —
  raised `the clipboard holds no CF_UNICODETEXT; an application that publishes only
  CF_TEXT or CF_HTML is the usual cause`, which named the uncommon case and not the common
  one. Found by putting a file list on a live Windows 11 clipboard (`CF_HDROP`) and reading
  it back; the message now names that first and keeps `CF_TEXT`/`CF_HTML`-only owners as the
  other real case. The refusal itself is unchanged, because an empty string would be
  indistinguishable from an empty clipboard.

- **`examples/_clipboard_validate.py` exits 1 when a check fails.** It printed `False` and
  returned 0, so an unattended run could not distinguish a working clipboard from a broken
  one. It now tallies each comparison, names every failure in the summary, and treats the
  end of stdin as "done" so it can run over SSH without a terminal. It also covers the cases
  a clipboard actually goes wrong on — non-ASCII, empty text, a second write replacing the
  first, the value outliving the session that set it, and a repeated write/read cycle —
  rather than one happy path.

- **Documentation that said pyguitest was X11-only, or Windows-less, where the capability
  model now disagrees.** The tier-6 calls gained Windows providers and macOS gained a
  `POINTER_QUERY` this release, and the prose written around them had not caught up:
  `README.md` and `docs/troubleshooting.md` both explained a window screenshot as "under X11 the
  window's own pixels are read ... everywhere else the rectangle is looked up and cut out of a
  full-screen shot", which had a Windows reader on the crop path it left when `PrintWindow`
  landed, and the README's own Windows row still called one window un-occluded "not yet served";
  `docs/ai-assistants.md` told an assistant that `pointer_position()`,
  `is_key_pressed()`, `is_button_pressed()`, `set_window_title()`, `lower_window()` and
  `is_window_cursor()` are "X11 and XWayland only", which is true of a Wayland session and of
  nothing else; and the `docs/api.md` legend still promised an **X11** mark that no row carries,
  while defining that mark as "raises everywhere else" — the opposite of what a reader should
  conclude from it. The generator now defines it as what the capability model actually asks: a
  capability no backend but `X11Backend` provides, which today is no row at all, since Windows
  serves all six and macOS serves `pointer_position()`. `install.md` gained the three install
  facts it was missing — `[macos]` in the sentence that lists the extras (`[windows]` and `[dev]`
  were called "the remaining" ones), the Windows clipboard's needing no package, extra or grant
  because it is `CF_UNICODETEXT` through the Win32 API itself, with no PRIMARY selection beside
  it to ask for, and ImageMagick on macOS, the same `compare` the Windows and Linux tables name.
  `CONTRIBUTING.md` and `docs/README.md` both called a repo with four ADRs "the two ADRs".

- **`CONTRIBUTING.md` documented developing on Windows and said nothing about macOS, and ADR 004
  never said which provider owns a Mac's per-window capture.** The asymmetry was the documentation
  half of a real gap: CI runs a `macos` job and `pyproject.toml` carries a `[macos]` extra, and
  a contributor could reach neither from the file that tells them how to work here. There is now
  a "Developing on macOS" section beside the Windows one — the job, what its probe adds over a
  suite that passes identically on all three platforms, the `[dev,macos]` install, and the two
  things that catch people: both PyObjC backends are `opt_in`, and grants do not travel in a
  repo or survive a recreated virtualenv, because TCC records consent against a binary.
  ADR 004 gains the paragraph its status list was missing — native per-window capture through
  `screencapture -l`, which is **landed**: `MacosBackend` declares `WINDOW_CAPTURE` and its
  `capture()` hands the `CGWindowID` every `Window` already carries to `capture.py`'s argv
  builder, so `supports(WINDOW_CAPTURE)` answers `True` on a Mac. What that list had left out was
  whose route it is — §1's table named `-l` from the start while §6's kept-list named
  `SCREEN_CAPTURE`/`WINDOW_CAPTURE` as one item — and the comment in `capture.py` claiming
  `macos.py` ran that binary with a window id said so before any caller existed: it now names
  `capture_window_id`, which is where the id goes. The live run the ADR was waiting on is in it
  too — what `-l` returns, `-o` included, rather than left as a question.

- **A stock ImageMagick install on Windows serves `IMAGE_LOCATE` now.** `winget install
  ImageMagick.ImageMagick` — the command this repo's own docs and `pyguitest doctor` name —
  lays down ImageMagick 7 with `magick.exe` and **no** legacy commands: verified on Windows
  11 build 26200, where the install directory holds exactly `magick.exe` and `unins000.exe`.
  `IMAGE_TOOLS` knew only `compare`, so on that machine the package was installed, `crop.py`
  was using `magick` to cut regions out happily, and template matching still reported itself
  missing — the one image capability pip cannot supply, unusable by default on the platform
  the docs send people to install it on. `magick` joins the registry as a second entry point
  (last, deliberately: a machine with both, which is what Linux and macOS packages give you,
  keeps selecting `compare` exactly as before), and `ToolImageSearchBackend` builds `magick
  compare` and `magick identify` for it — the same two operations under IM7's dispatcher,
  confirmed live on that install.

- **A template search gets a budget sized to the desktop it was pointed at, instead of 15
  seconds it could not meet.** Measured against the same Windows install: a subimage search
  costs 20–40µs per pixel of haystack on a build with no FFT delegate, which is what that
  package ships — `magick -list delegate` lists none — so 480×270 took 5.07s, 800×600 9.15s,
  960×540 15.08s and 1920×1080 **51.35s**. A full-screen `locate_image()` on an ordinary
  1080p desktop therefore failed outright, and `within=` could not rescue it, since the whole
  desktop is what gets searched. The timeout is now derived from the area searched (`area ×
  40µs`, floored at 15s, capped at five minutes), the error names the budget that expired
  (`timed out after 83s`), and what is left is slowness rather than a spurious timeout —
  `within=` documented as the fix that needs no install, in `Session.locate_image`'s
  docstring, a new troubleshooting section, and the hints and install tables that named the
  legacy command line as a requirement.

- **A template search on macOS was answering with a plausible wrong location rather than with
  the match.** `screencapture` writes PNGs that carry an alpha channel, so every haystack
  `locate_image()` searches on a Mac is RGBA; a template cut out by any other tool is RGB,
  because a crop of a fully opaque image loses its alpha in the PNG encoder and is then
  written as a palette image. ImageMagick's subimage search does not error on that pair — it
  answers with the top-left corner of whatever it searched, exit code 1, nothing on stderr,
  and a score that reads like an ordinary imperfect match. Measured on macOS 26 with
  ImageMagick 7.1.2-31 Q16-HDRI: a 400×300 crop of the real screen searched for a 200×60 crop
  of itself taken at `+100+80` came back `15423.5 (0.235347) @ 0,0`, and searching a window
  capture for a template cut from that same window reported the window's own origin. Synthetic
  noise did exactly the same, so it is the channel sets and not the content, and it is not a
  threshold artifact — `-dissimilarity-threshold 1.0` changed nothing. `-channel RGB`, which
  makes the comparison about colour and not about alpha, located the template in all four
  combinations of RGBA/RGB haystack and template on the same images, and is now part of the
  search's command line, through both the legacy `compare` and `magick compare`. The
  limitation is documented where a caller meets it: a match is made on colour, and alpha is
  not part of one.

- **`--full` called its ImageMagick check a failure on a Windows machine with no ImageMagick,
  where the run meant to say SKIP.** The guard asked `command -v convert`, because ImageMagick
  6's binary is spelled that way — and Windows has a `convert.exe` of its own in `system32`,
  the FAT-to-NTFS one, on PATH on every Windows machine, answering `-version` with `Invalid
  drive specification.` Measured: the guard exits 0, the suite that follows skips its five
  tests that need a real ImageMagick, and `must_not_skip` turns that into a red check — a gate
  reporting a missing tool as a failure on the one platform whose ImageMagick is `magick` and
  whose install has no legacy commands at all. The guard now asks about the two names
  `tools.IMAGE_TOOLS` carries, `compare` first and then `magick`, and requires a version
  banner to prove the name found is really ImageMagick, so a name collision cannot claim a
  check ran. Run both ways on Windows 11: SKIP with nothing installed, PASS with ImageMagick
  7's directory on PATH.

- **The capture's bitmap and memory DC are deleted by one owner, not two.** This release's
  shared `_memory_dc` helper deleted both objects on the way out of its `yield` when the
  draw inside the caller's `with` body failed — so a write that failed mid-capture deleted
  the pair there and then left the caller's own `finally` to hand the same two handles to
  `_release` for a second delete. Deleting a value no longer in use is usually inert, since
  Windows answers 0 for it, but the pair is not the generator's to delete once it has been
  yielded: a value GDI had meanwhile handed out again would take whatever now holds it.
  Found by review reading the new helper, not by a failing test. Measured on Windows 11
  build 26200 with a probe that failed the draw 200 times and allocated the same two kinds
  of object between the failure and the cleanup: the second delete never landed on a live
  object, because the allocation after a freed value answered a *different* value every
  time it was asked (285549300 then 302326516, 318841588 then 335618804), and the tree
  before the fix shows a flat GDI count as well — 0 net change over 200 iterations against
  a detector that three leaked bitmaps falsified first. So the harm was latent rather than
  reproduced, and what the change buys is single ownership: deletion now covers only setup,
  on the two paths where no caller has seen either handle, and the pair belongs to the
  caller from the `yield` on, with the generator deselecting the bitmap and nothing else.
  Two tests count the deletes on both routes' failure paths (`tests/test_win32_backend.py`),
  and the reasoning is written down at the helper. See `docs/validation.md`.

- **Two backend-selection tests emptied the module-level registry for every test after
  them, and the tests that had been leaning on that were fixed with them.** Both replaced
  `backends._REGISTRY` with their own fakes and restored the original through two
  `addCleanup` calls in the order that undoes itself: cleanups run last-added-first, so the
  `extend` that put the real registrations back ran before the `clear` that then threw them
  away, leaving the registry empty for the rest of the process. Invisible in CI, where
  nothing afterwards selects a backend by name; on a Mac the full run reached
  `TestLiveWindowCapture` and failed `BackendUnavailable: unknown backend 'macos';
  available: none` — a test that passes on its own, and a failure that reproduces against
  `tests/test_macos.py` as it stood before this release's size-tolerance change above, so
  the ordering was the cause and not the test.

  The pair is now one helper, `nothing_registered`, whose order cannot be written
  backwards — and putting the registry back showed how much had been passing *because* of
  the wipe. `TestSelection` and `TestSessionFacade` both ask what a session with no
  backends does, and both had been reading a registry another test had emptied; they empty
  it deliberately now. Four more failures came from the same place, equally pre-existing:
  `test_uia_backend`'s `TestAvailability`, because composing a real session loads the type
  library — with the registry restored and nothing else arranged yet,
  `test_falls_back_to_null_when_nothing_registered` composed `uia+win32`, the name its own
  failure carried, and that left the real `UIAutomationClient` module in
  `uia._CLIENT_MODULE` for `client_module()` to answer from without ever asking
  `comtypes_client()` — so those four were reading the cache rather than the seam they are
  tests of. A probe over the whole run still finds one loader left once those tests are
  arranged (`tests/test_win32.py`'s registration test, which asks `uia.available()` because
  that is what it is about), so the reset belongs in the tests that are about the seam:
  `UiaTestCase.setUp` sets the cache to `None` instead of saving whatever it held, which is
  what its own comment had been about all along. Whole-suite numbers, both platforms, with
  the subtest count unchanged at 31843: Windows 11 **1815 passed / 6 failed** before and
  **1821 passed / 0 failed** after, macOS 26.7 **2030 passed / 0 failed**. See
  `docs/validation.md`.

## [0.14.0] — 2026-09-27

### Added

- **`macos`, the AX read path: elements and their actions and geometry, the window
  list and placement, and the screens on a Mac.** `MacosBackend` is registered at
  90, in the read-only band beside `atspi` and `uia`, because its elements are acted
  on through Accessibility itself — no coordinates, no injected input. It serves
  `ELEMENT_TREE`, `ELEMENT_ACTION`, `ELEMENT_GEOMETRY`, the `WINDOW_*` read family,
  `WINDOW_PLACEMENT`, `WINDOW_RESIZE`, `WINDOW_MINIMIZE`, `SCREEN_INFO`, and — as
  ADR 004 §6 said it would — `POINTER_QUERY`, which is the gap `macquartz`
  deliberately left open. A role table translates AX's vocabulary into at-spi's
  (`AXButton` → `push button`, `AXPress` → `click`, `AXValueIndicator` → `thumb`),
  so a script written on Linux keeps working, and a role this package has never
  heard of is spelled out into words rather than reported as `unknown`.

- **A synthetic desktop root, because a Mac has no desktop-wide AX tree.**
  Measured: the system-wide element publishes four attributes and answers
  `kAXChildrenAttribute` with `-25205`. So `root_element()` is a `desktop frame`
  whose children are the applications that answer `AXApplication` — the XPC helpers
  included, which is where a Save panel's own buttons live rather than in the
  application that opened it. `find_elements` walks breadth first from there under a
  depth ceiling and a node budget, because AX has no search: one attribute read is
  one element, and a whole-desktop search measured 0.59 s for 43 push buttons.

- **The window list, joined to CoreGraphics.** `windows()` reports the windows a
  person can see — on screen *and* layer 0, which the live machine showed to be the
  exact pair, where either field alone over-reports by twenty-odd helper surfaces
  (menu-bar-shaped strips, cursor views, a `loginwindow`). Titles come from the AX
  side of the join rather than from CoreGraphics, and that is a grant finding: only
  one of fifteen on-screen entries had a `kCGWindowName`, because macOS withholds
  them without Screen Recording. `geometry()`, `is_window_viewable()` and
  `window_at()` answer without the grant as well, and `active_window()` takes its
  ordering from the window server, because `kAXFocusedApplicationAttribute` answered
  `err=0` on one run and `-25204` on the next, from the same shell.

- **128 tests for it, fake-driven**, so they run on Linux CI the way the rest of the
  macOS suites do — plus a live run on a granted macOS 26.7 Mac over SSH, whose
  numbers `docs/validation.md` now records: the six windows by real title, the
  deep-tree cost ADR 004 called unmeasured (17 nodes, 0.031 s), the hit test, the
  move/resize round trip, and the two bugs below.

- **macOS is now a detected session, with its own vocabulary, probes, advice,
  packaging and input backend.** `SessionType.DARWIN` and `Compositor.QUARTZ`
  are spelled the way `sys.platform` spells the platform, and `_classify()`
  asks the platform *before* it reads any variable — a Mac running XQuartz has
  a `DISPLAY` and is still not an X11 session, which is how `X11Backend` would
  otherwise be handed the fraction of a desktop that X clients draw.
  `detect()` asks the four non-prompting TCC functions (`AXIsProcessTrusted`,
  `CGPreflightScreenCaptureAccess`, `CGPreflightPostEventAccess`,
  `CGPreflightListenEventAccess`) through ctypes rather than PyObjC, so the
  answers exist *before* the extra is installed: "Accessibility is not granted"
  and "the binding is not installed" are two problems with two fixes, and a
  probe that could only speak after `pip install` could not tell them apart.
  Each denial lands in `Environment.notes` and in `hints.py` as its own row,
  naming the *binary* the grant is recorded against — TCC records consent per
  binary, so a reader who granted it to their system Python otherwise reads the
  second prompt as "I already did this".

- **`macquartz`, an opt-in input backend over `CGEventPost`.** Pointer, buttons,
  scroll, keys and text, with no AX call anywhere in it: it preflights
  **PostEvent** and not Accessibility, because Apple's own guidance is that the
  Accessibility privilege is not what posting requires even though System
  Settings files both under one pane. Posting is asynchronous and reports
  nothing, so `INPUT_SYNC` is absent rather than a no-op. `type_text()` posts
  Unicode through `CGEventKeyboardSetUnicodeString` rather than walking the US
  keycode table, so it is layout-independent; `&` (AltGr) is refused instead of
  aliased to Option, which is a real key on a Mac. Registered at 70 beside
  `win32` and `opt_in`, because constructing it *asks* for the PostEvent grant —
  the one place ADR 004 reverses ADR 003, and for the reason `register()`'s
  own docstring gives. Asking turned out not to be prompting; see Fixed below.

- **`capture:screencapture`, and the black-image refusal ADR 004 §8 asks for.**
  The tool ships with macOS, so it is registered like `grim` and `spectacle`;
  the difference is that a denied Screen Recording grant makes it exit 0 with a
  uniformly black image, which is the worst of both failure modes. It is
  refused *before* it runs — one `CGPreflightScreenCaptureAccess` call instead
  of a screenshot and a PNG decoder, and it can say the reason rather than
  inferring it from pixels. `Environment.can_capture` answers from the grant on
  a Mac, because there is no tool to install and the grant is the whole
  question.

- **The `macos` extra.** `pyobjc-framework-ApplicationServices` and
  `pyobjc-framework-Quartz`, each with a `sys_platform == 'darwin'` marker, so
  `pip install "pyguitest[macos]"` on Linux resolves to two skipped
  requirements and installs cleanly. No version floor is pinned: nothing has
  measured an older PyObjC to fail, and a floor nobody has tested is a claim
  rather than a constraint.

- **A `macos` CI job, for the half of this a runner can settle.** It runs the
  suite on `macos-latest` — which passes there for the same reason it passes on
  Linux and Windows — and then a probe that only a Mac can run: `detect()`
  against a real `platform.mac_ver()`, the four TCC preflights against
  really-present frameworks (they must answer `False` on a runner that granted
  nothing, and must not raise), and the `screencapture` refusal. A wrong
  framework path or `argtypes` list is the likeliest way this entry is wrong,
  and no fake can see it. It stopped being advisory on the strength of a run
  against a real Mac: the suite and the probe were both run on a granted macOS
  26.7 Mac (Python 3.13, x86_64) and `docs/validation.md` records what they
  answered, after which the job went into `publish`'s `needs` and lost its
  `continue-on-error` — the path the `windows` job took. That Mac is not the
  runner in three ways, all of them written into the job's own comment: 3.13
  against the job's 3.12, x86_64 against arm64, and granted where a runner
  grants nothing.

- **Live macOS checks, and a `_classify()` that cannot drift from its enum.**
  `tests/test_macos.py` gained a class that drives the real `Quartz` and skips
  itself unless the machine is both a Mac *and* granted PostEvent, so a granted
  Mac runs it while every other machine skips it loudly. It pins the three things
  a fake cannot: that every name in `macquartz._NEEDED` exists in the installed
  PyObjC, that `move_mouse()` lands where the ungated pointer read says it did,
  and that the capability set follows the grant rather than the intent. A second,
  fake-driven class pins the deliberate split that leaves `POINTER_QUERY` to the
  AX backend, so `gui.pointer_position()` refusing on a Mac is a decision under
  test rather than an accident. `tests/test_session.py` now walks one environment
  per `_classify()` branch and asserts the branches and `SessionType` cover each
  other — the check that catches a member added without a branch, or a branch
  returning something no member spells.

- `pyguitest doctor` and `Environment.summary()` on macOS, which gains `ax`,
  `quartz`, `screen-recording`, `post-event` and `input-monitoring` on the
  mechanisms line — listed there so the line cannot say "none detected" beside
  an `input` line reading `CGEventPost`, which is the disagreement the line
  exists to prevent. Two advice rows landed with it that the first pass had
  missed: Input Monitoring was probed, printed and documented but had no `Hint`
  at all, and a Mac holding the PostEvent grant was told nothing about the fact
  that a plain `connect()` still injects nothing, because `macquartz` is
  `opt_in`. That second row is the macOS spelling of the Screenshot portal's:
  the mechanism works and the capability is real, but only for a caller who
  names it. The `input` line now says so too —
  `CGEventPost (opt-in: connect(backend="macquartz"))` — the caveat libei's
  line has carried since it was added.
- **`Session.click_element()`: where an element publishes no accessible action at
  all, `element.click()` now clicks it by coordinate instead of raising.** `uia`
  and `macos` ended their click ladder with `ElementNotActionable` and a hint to
  click by coordinate -- `gui.extents(element)` then `gui.click()` -- and now
  take that step themselves, which is the shape `Element.double_click` already
  had: the element stays the locator, its rectangle is read fresh, and the
  pointer goes to the centre of it. Found by pyguitest-recorder's Windows live
  check, which replays the script it generated against a probe window and
  reached a `SysListView32` *cell* whose only advertised action is the legacy
  MSAA shim, which for that control declares none -- so a recorded click had no
  accessible route to name and the replay stopped there.
  `Session.click_element(element, button=1)` is the same call spelled for an
  element with no session of its own, mirroring `double_click_element`.
  The ladder's loud-failure policy is untouched, which is the point of the
  shape: the pointer is reached only where an element published *nothing*,
  never where a published route refused, so a disabled button's failed Invoke
  is still reported rather than turned into a click that looks like a success.
  An element with no session behind it, or none with a rectangle to aim at,
  still raises the same `ElementNotActionable` a caller already catches, with
  this platform's reason in it. Linux is unchanged: `atspi.Element.click`
  already ends in dogtail's own coordinate click, so this adds nothing there --
  the three backends now agree on one contract, instead of it being built in on
  Linux and left as homework on the other two. Pinned by
  `tests/test_uia_backend.py::TestClickWithoutAPattern`,
  `tests/test_macos_backend.py` and `tests/test_api.py::TestClickElement`,
  including the case that must *not* fall through.

### Changed

- The Windows notes moved out of `detect()` into `_windows_notes()`, beside
  `_darwin_notes()`. Two platforms' permission-and-silence advice written the
  same way is easier to keep consistent than one inline and one extracted —
  and `detect()` had reached the complexity the linter permits.

### Fixed

- **`macquartz` refused fifteen key names a macOS recording emits, and pressed the
  wrong key for a sixteenth.** `press_key`/`send_keys` resolve a name
  case-insensitively against `_KEYCODES`, whose names follow the legend printed on a
  Mac keyboard — `command`, `option`, `pageup`, `quote`, `delete`. Everything else
  in this project names a key by its X11 keysym, and pyguitest-recorder's new
  `CGEventTap` backend derives its keycode table from that same `_KEYCODES` and
  renames each entry to the keysym of the key in that position, so a recording made
  on a Mac named keys this backend could not press: `Command+S` came out as
  `send_keys("{meta}s")` and died on `CapabilityUnsupported: 'Super_L' is not a key
  this backend knows`, and so did `'` (`apostrophe`), Page Up (`Page_Up`) and `[`
  (`bracketleft`). Found by the recorder's key-table test, which reads this table
  across the repository boundary. Fixed with an X11-keysym table consulted ahead of
  the fold — the eight modifiers, `BackSpace`, `Page_Up`/`Page_Down`,
  `bracketleft`/`bracketright`/`apostrophe` — case-insensitive for every entry that
  does not collide with a legend name.

- **A recorded `Super_L` posted the Command key but stamped no flag on what
  followed.** The keycode lookup and the held-modifier set are two lookups of the
  same name, and only the first knew the keysym spellings, so
  `press_key("Super_L")` then `press_key("s")` sent an unmodified `s` — a chord that
  reads as a shortcut and acts as a plain key. One canonicalisation step now serves
  both, which is also the only shape that keeps them from drifting apart again.

- **`Delete` pressed backspace.** X11's `Delete` is the forward-delete key (117) and
  its `BackSpace` is backspace (51); this backend names the backspace key `delete`
  after the legend, and 117 `forwarddelete`. Lowercased, `Delete` and `delete` are
  one string, so a recorded forward delete replayed as a backspace — silently, the
  failure mode ADR 004 §7 refuses. The keysym spelling now resolves
  case-sensitively *before* the fold, so `Delete` is 117 while `delete` and
  `{DEL}`'s `forwarddelete` keep meaning what they always meant.

- **A posted modifier press was recorded as a release by anything watching.** A
  modifier's own press event was built *before* the key was recorded as held, so it
  carried no flag — and a `kCGEventFlagsChanged` says press or release through its
  flag set and nothing else. Measured on the macOS 26.7 Mac with pyguitest-recorder's
  event tap on the same machine: `press_key("Super_L")` arrived at the tap as
  `key_release Super_L`, where the same event posted by hand with
  `kCGEventFlagMaskCommand` stamped on it arrived as `key_press Super_L` and the
  chord after it read perfectly. So a replayed `Command+S` captured as "release
  Command, press s" — a chord with no press left in it, which nothing downstream can
  recognise as a chord. The held set is now updated before the press event is built,
  which is what hardware does: its flags-changed event for a press carries the
  modifier's own bit.

- **`actions` read a constant PyObjC does not publish, so it raised on every
  element that had any.** `kAXActionNamesAttribute` is absent from PyObjC 12.2.2 and
  `AXUIElementCopyActionNames` is the call that exists; the first live run found it
  by raising `AttributeError` where a fake had been happy to answer. Every other
  `kAX`/`kCG` name in the new module was then checked against the real bindings — 41
  of them — and that was the only gap.

- **A window write left the join stale, so the write after a move failed.**
  `move_window` succeeded and the `resize_window` immediately after it raised "no AX
  window matches its handle": the cached CoreGraphics rectangle predated the move, so
  the frame match went looking for the window where it no longer was. Writing now
  drops both cached enumerations, and the frame match allows a point or two for the
  gap between an AX write landing and the window server reporting it.

- **`scripts/gen-api-docs.py` could not see a backend whose `capabilities` property
  composes module-level sets**, so `MacosBackend` appeared nowhere in `docs/api.md`
  — the capability table is generated from each property's source, and that one says
  `CapabilitySet(_UNGATED | _AX_ONLY)`. It now follows those names through the
  module, which is what the script's own docstring promised: a new backend appears
  without editing it.

- **macOS advice promised a PostEvent prompt that does not appear.** The note in
  `Environment.notes`, the PostEvent `Hint` row, `macquartz`'s module and class
  docstrings, `_macquartz_factory`'s docstring, ADR 004 §3 and the README table
  all said that naming `macquartz` raises the PostEvent dialog. Measured on
  macOS 26.7 (x86_64, launched from Terminal.app): `CGRequestPostEventAccess()`
  returned `False` and put nothing on screen, and
  `AXIsProcessTrustedWithOptions` was the only one of the four request forms
  that showed anything at all. The grant is therefore made by hand, in the
  **Accessibility** pane — and a later run on the same machine closed the rest
  of that question: granting Accessibility is what flips `post_event` and
  `listen_event` too, because tccd *composes* them from it rather than asking
  about each separately, which its own log states as `Evaluated composed
  authorization from kTCCServicePostEvent to parent service
  kTCCServiceAccessibility`. The name the row is filed under is not necessarily
  the one every message prints: TCC records it against the app that launched the
  process — Terminal, or the IDE that ran the test — or against the signed
  interpreter that app runs, while the virtualenv path in those messages is a
  symlink to it. Over SSH it is neither: the request is attributed to the
  session's `sshd-keygen-wrapper`, so a grant made for a terminal does not reach
  a process started that way. The call itself stays where it is, since it is
  still the closest thing to a request this package can make and a caller who
  has already granted it gets `True` back; what changes is that no message tells
  a reader to look for a dialog. `docs/validation.md` records both runs.

- **`type_text()` passed `len()` where CGEvent counts UTF-16 code units.**
  PyObjC declares `CGEventKeyboardSetUnicodeString`'s length as a `UniChar *`
  count, and UniChar is 16 bits: one Python character outside the BMP — an
  emoji, for instance — is *two* units. The old call told CGEvent to read half
  a surrogate pair, so the character arrived wrong rather than dropped, with
  nothing raised anywhere. Found by reading PyObjC's own declaration against
  the call site; `_utf16_units` is the fix and `tests/test_macos.py` pins both
  a one-unit and a two-unit character.

- **`Session.can_use_clipboard` claimed a clipboard macOS cannot reach.**
  It answered from `has_pyobjc_quartz`, on the grounds that the `macos` backend
  serves `NSPasteboard` — but that backend does not exist yet (ADR 004's element
  half is the next phase) and no macOS tool in `CLIPBOARD_TOOLS` ships a
  member, so the property reported a capability with nothing behind it. It
  answers `False` on Darwin now, which is the same read `can_capture` documents
  in the other direction: installed is not the same as able.
- **`screens()` raised `AttributeError` on every real Mac.** `MacosBackend.screens`
  asked `CGGetActiveDisplayCount()` for the number of displays before requesting the
  list — and there is no such function. CoreGraphics has no count-only call at all:
  `CGGetActiveDisplayList`/`CGGetOnlineDisplayList` are handed the size of an array to
  fill and answer the used count, which is what `_MAX_ACTIVE_DISPLAYS` exists for now.
  Found by pyguitest-recorder's first live macOS `Recorder` run, whose environment
  block carried `capability probe failed: CGGetActiveDisplayCount`; reproduced
  directly on the same granted macOS 26.7 Mac —
  `AttributeError: CGGetActiveDisplayCount` — and re-measured after the fix as
  `Screen(0, 1280x800, scale 0.75, 'main')` in 38 ms, which is the reading
  `docs/validation.md` had recorded from the revision where the count came from the
  list call itself. The fake in `tests/test_macos_backend.py` is what hid it: it
  provided the invented name, exactly the failure ADR 004 records one layer up for
  `kAXActionNamesAttribute`. That fake now mirrors the real signature, and
  `test_no_quartz_entry_point_is_invented` fails if the module ever calls a Quartz
  name it does not also declare in `_QUARTZ_NEEDED`.
- **A recorded click on a combo box had no route left to run on Windows.**
  `uia.Element.click` walked Invoke, Toggle and `LegacyIAccessible`'s default action, and a
  combo box is the one control with none of the three usable: it publishes
  `ExpandCollapsePattern`, and its MSAA shim *advertises* a default action and then raises
  .NET's `InvalidOperationException` (`-2146233079`, `0x80131509`) from it -- so the
  documented loud-failure policy turned every click on one into
  `CapabilityUnsupported: the do default action pattern failed on this element`. Found by
  pyguitest-recorder's Windows live check, which records a real session against a probe
  window and replays the script it generated: `gui.dropdown("clicked 4").click()` -- the
  recorder's own rendering of a real click on a real Win32 combo box -- failed at that same
  line in two runs. A combo box is now the one role whose click is routed through its own
  ExpandCollapse *before* the MSAA shim, toggling in the direction its state reads, which is
  what the native control does with a click; `expand()`/`collapse()` stay the explicit
  one-direction forms, and a combo box publishing no ExpandCollapse still reaches the shim.
  Deliberately narrow: a tree item publishes the same pattern and its click means *select*,
  so nothing else gained a route. Re-run live on Windows 11 the same day: the replay now
  gets past that line and on through the rest of the recorded sequence. The five tests that
  pin the ladder, including one asserting a tree item is *not* expanded by a click, are in
  `tests/test_uia_backend.py`.
- **A search could answer with an element that is not on the desktop at all.**
  `uia`'s element-array reader wrapped every slot in an `Element` without the
  NULL check `_parent` already had for the same platform answer: a provider that
  cannot fill a slot hands back a pointer to address zero, which is an ordinary
  Python object, so `find_elements()` could report a phantom -- name `""`, role
  `unknown`, `alive` False, no rectangle -- that a caller cannot tell from a real
  element gone quiet, and that a resolution path would then try to name. Found by
  writing the adversarial trees down as tests rather than finding them one live
  audit at a time; `tests/test_uia_backend.py::TestTreesThatLie` pins it, and the
  test fails against the old reader.
- **A name that is not text raised `TypeError` out of a search.**
  `CurrentName`/`CurrentHelpText` were passed to the filter as whatever the
  provider answered, and `_matches_text` hands a non-string to `re.Pattern.search`
  when a caller filters with a compiled regex -- so a provider reporting a number
  for a name turned `gui.find_element(name=re.compile(...))` into a crash instead
  of "no match". `_as_text` reads anything that is not a string as no name, which
  is also what makes `Element.name` the string its docstring promises. The macOS
  read path had the same hole from the other direction -- AX attributes are
  `CFTypeRef`s, so an application can publish a title as a number, and
  `_text_of` now refuses one the way `_text` already did for `text`.
- **On macOS, one element could come back as a dozen search matches.** A tree
  that reports an *ancestor* as its own child -- a broken application, or a stale
  reference -- was followed, so the same element was visited and reported once
  per depth level the loop carried it to: `find_elements` answered with twelve
  copies of one widget where a resolution path expects one candidate per widget.
  `MacosBackend.find_elements` now carries the lineage of the node it is looking
  at and does not follow a child back into it, which is a stronger claim than the
  `_MAX_DEPTH` bound could make; the depth limit and `_MAX_NODES` stay behind it
  for a tree that is merely enormous. Pinned by
  `tests/test_macos_backend.py::TestTreesThatLie`, whose cycle test fails against
  the old walk (measured: twelve matches).

Both platforms gained a systematic adversarial-tree class covering the
combinations the review named -- every child reported at `(0, 0)`, one name in
two windows of one process, a popup that closes between the capture and the read,
a condition a provider answers with more than was asked, a parent chain that
loops, and the node and depth budgets -- instead of one live finding at a time.

### Notes

- **What macOS still does not have, now that both halves are one release.** `macos`
  serves the element family, the window family and
  `SCREEN_INFO`, with the permission-dependent capability set ADR 004 §6 asked for;
  what is still absent is window events (`AXObserver`), input state queries and the
  clipboard, which `clipboard.py` already owns on a Mac through `pbpaste`/`pbcopy`.
  Everything in this section is fake-driven or measured on one Mac —
  `docs/validation.md` says which, and `tests/test_macos.py` is the reading of it.

## [0.12.0] — 2026-09-24


### Fixed

- **`window_events()` reported a window's own *controls* as windows.** The
  `SetWinEventHook` stream is narrowed by `_is_listable`, which answers style
  questions -- visible, not a tool window, not cloaked -- and a visible child
  control passes every one of them. So a button could arrive as `new` and be
  added to the `known` set `wait_for_window` and `wait_window_close` are built
  on, and a control taking focus could arrive as `focus` on the toplevel's
  behalf. Only the event path was ever affected: `EnumWindows`, which
  `windows()` is built on, never returns a child. Found while closing this
  exact hole in docs/validation.md's list, by driving a real probe window's
  controls under a live subscription -- seventeen events during the churn, of
  which `new: 'Click Me'` (the button), `new: 'clicked 1'` (the static label
  whose text the click changed) and seven `focus` events on handles carrying
  no title belonged to controls. A caller waiting for a window was being
  handed a button. The pump now requires the handle to be its own root
  (`GetAncestor(hwnd, GA_ROOT)`, the reduction `window_at` already made for
  screen points), so control events are dropped where `EnumWindows` never
  produced them in the first place. `EVENT_OBJECT_DESTROY` is answered
  *before* that check rather than after it, and the order is the other half of
  the fix: a destroy is delivered once the window is gone, so asking whether it
  is still a window dropped every `close` -- caught by re-running the same live
  check after the first version of this change, where the toplevel's close
  stopped being reported while the suite stayed green (a fake keeps the handle
  in its table until a test removes it). Confirmed after: the churn produced
  seven `focus` events for the window itself and nothing else, and a second
  window's `new` and `close` both arrived, matched by handle. A window already
  reported and then reparented into another (`SetParent`, a docked panel) now
  reports `close` at its next event and is forgotten, rather than staying in
  `known` with every later event dropped by the same toplevel check.

- **A large `scroll()` on Windows scrolled the other way.** Anything past
  273 detents -- one wheel event's ceiling, since every consumer reads the
  delta back through 16 signed bits -- is split into pieces, and the pieces
  went in one `SendInput` call. Measured live on Windows 11, with a real
  window procedure counting the deltas it received: `scroll(dy=300)` arrived
  as a *single* message of -29536, which is 36000 summed in 16 bits and
  wrapped, so the desktop scrolled backwards by 246 detents rather than
  forwards by 300. Splitting the calls is not the fix: two `SendInput` calls
  back to back merged identically, because the merge is about what is pending
  when the window reads its queue, not about the batch. Waiting between the
  pieces is, and 10ms is where it starts -- measured at 0, 1, 5, 10, 20 and
  50ms against a window draining its own queue, the first three merging and
  the last three delivering both pieces -- so the pieces of an oversized
  scroll are now sent separately, spaced by `_WHEEL_PIECE_GAP`. That gap is
  50ms, not the 10ms threshold: the threshold was measured on an idle window,
  and one that drains its queue later (busy, loaded, remote) would scroll
  backwards again rather than merely short. A scroll
  within the limit still goes in one call, where nothing can be added to
  anything: the two axes are different messages and cannot be summed with
  each other. The docstring had the mechanism wrong too, and now says what was
  measured: one oversized event is *clamped* to 32767 (273 detents, short of
  the ask) rather than wrapped, and it is the queue's summing of pending
  pieces that wraps. Found closing the one Windows item left in
  docs/validation.md's "Not run live" list, which is where the measurement is
  recorded.

- **`Element.click()` silently did nothing on a GTK checkbox or radio
  button.** It tried dogtail's own coordinate-based click first and fell
  back to AT-SPI's action interface only if that raised -- and on X11 it
  does not raise, it just fails quietly for these two widgets. GTK reports
  a checkbox or radio button's AT-SPI extents as its *whole row*, not the
  small toggle the row reacts to; dogtail clicks the row's centre, which
  sits past the label in dead space, and returns having changed nothing.
  Measured live on the probe window in pyguitest-recorder, found by
  recording a session and then recording a replay of the script it
  generated to compare the two: `element.click()` on `Enabled` and on the
  `Large` radio returned normally and left both unchecked, while
  `element.do_action("click")` on the identical elements toggled them every
  time -- confirmed the same way for a GTK3 combo box's popup item too,
  which was already routed around this exact failure for a different
  reason: a closed popup's item reports AT-SPI's INT_MIN "not showing"
  position, which dogtail refuses with `ValueError: Attempting to generate a
  mouse event at negative coordinates`. That refusal still becomes
  `ElementNotActionable`, now matched on dogtail's own "negative coordinates"
  wording rather than on any error that happens to mention coordinates.
  `click()` now tries the
  action interface first wherever the element publishes one, and only
  falls back to dogtail's coordinate click where none exists -- KDE's
  QML-based Kickoff menu category labels, still, which publish no Action
  interface at all.

- **`element_at` answered with the tab strip for every widget on a notebook
  page.** The hit test walks down from each frame, asking
  `getAccessibleAtPoint` and requiring every node it accepts to contain the
  point -- a guard that earns its place, since a toolkit reporting widgets in
  window coordinates otherwise claims points hundreds of pixels away. But it
  assumed the tree nests geometrically, and GtkNotebook does not: a notebook
  publishes its page *contents* as children of the `page tab`, whose own
  rectangle is just the little tab label at the top. So the page tab does not
  contain its own children, and the `page tab list` above it answers
  `getAccessibleAtPoint` with nothing at all for a point in the page body --
  the point is inside no tab's label. The walk stopped there and answered with
  the tab list, which is not a widget anyone clicked. Measured on a GTK3
  notebook: the tab reports (133, 141, 54, 30), its content filler
  (113, 175, 494, 312), and a `Save` button inside that (113, 217, 494, 34);
  asked about the button's own centre, the tab list answered `None` and the
  page tab answered the filler correctly, so one step through the tab was all
  that was missing. `_descend` now takes that step where the ordinary descent
  dead-ends, asking each child rather than searching the subtree, and the node
  it finally returns still has to contain the point -- so the window-coordinate
  case is refused exactly as before. A child that cannot be asked -- no
  Component interface, or gone mid-walk -- is skipped rather than raising out
  of the walk, which would otherwise have dropped the whole application and
  answered worse than before the step existed. Found recording a GTK notebook through
  pyguitest-recorder, where every control on a tab page came out as a bare
  coordinate instead of `gui.button("Save")`; see that repository's
  `docs/developers/status.md`.

### Changed

- **A UIA `Element` no longer asks the same question of the same pattern
  twice.** `expandable`/`expanded`, `checkable`/`checked` and
  `selectable`/`selected` each independently asked `GetCurrentPattern` for
  the same interface, and `actions` asks it seven times over on its own,
  once per pattern this backend knows -- so reading, say, `actions` and then
  `expanded` off one element was two identical cross-process COM round trips
  for "does this publish ExpandCollapse," not one. `Element` now memoizes
  the *lookup* (not any value read through the pattern, which still goes
  back to UIA on every read) for its own lifetime -- a pattern's presence
  cannot change between two reads a millisecond apart on the same element,
  so this is exact, not an approximation. Only a settled answer is kept --
  the pattern itself, or UIA's NULL for one the element does not publish; a
  lookup that *raised* is asked again next time, so one transient COM failure
  cannot stand in for "no such pattern" for the rest of the element's life.
  Found chasing a pyguitest-recorder
  bug: `windows/resolver.py` builds one `ElementRef` per click by reading
  `actions`, `expanded` and `selectable` (among others) off a single fresh
  `Element` in a row, and that total round-trip time is what a native
  double-click's own synchronous, same-process toggle of a tree row was
  racing and reliably winning, leaving the wrong `expand()`/`collapse()`
  recorded; see that repository's status.md for the fuller story and why a
  bigger fix (UI Automation's own `IUIAutomationCacheRequest`, batching
  every property of interest into the *original* round trip rather than
  saving the second one) was judged out of scope for a live-testing pass.

### Added

- **`Session.tree_items()`**, for every row of a tree including the ones
  only there once a branch has been opened. `elements(within=tree)` sees
  what is visible, and a collapsed row's children are not in the
  accessibility tree at all -- the same way they are not on screen -- so
  collecting the whole tree meant opening each branch by hand first. What
  an expansion reveals is not in the same place on both toolkits, and the
  first version of this method assumed one shape for both. Measured live on
  a GTK3 `GtkTreeView`: opening `Documents` left `Documents.children` empty
  (before *and* after the expansion) and put `Reports` and `Notes` into the
  *tree's* own child list, beside the row that revealed them; UI Automation
  nests the same rows under the branch instead, which is what a walk that
  recursed into `child.children` was built for. Found by reading the live
  tree directly after that walk reported nothing it had just opened -- the
  unit fixtures that came with it modelled the nesting only, so they agreed
  with the wrong assumption and stayed green. `tree_items()` now expands
  every branch it finds collapsed and re-reads a container after each
  expansion rather than walking the snapshot it started with: that picks up
  the GTK rows beside their branch and leaves the nested case to the
  recursion that already handled it. Confirmed live after the change, same
  window, `Documents` and `Reports` both collapsed: the walk heard from the
  tree container came back
  `['Documents', 'Reports', 'Q1', 'Q2', 'Notes', 'Trash']`, expanding two
  levels of branch it had never seen -- `Reports` and its `Q1`/`Q2` were
  only in the container's child list *after* `Documents` opened. A
  container is re-read once per *expansion*, never once per child, since a
  live read is a round trip on both backends, and `ELEMENT_ACTION` is asked
  for at the first expansion rather than on the way in, so a tree with
  nothing left collapsed walks on `ELEMENT_TREE` alone. The test double now
  models both shapes -- children that are a fresh list per read, as both
  backends' are, and an expansion that reveals rows beside its branch --
  and the old walk was re-run against those fixtures afterwards to check
  they catch it: it answers `['Documents', 'Trash']` for the flat one, the
  bug in one line.

- **`Session.row_values()`**, a list or tree row's column values as a
  tuple, read from the row's own children. Both backends put a cell's
  displayed text in its `name`, and a UIA `ListView` nests those one per
  column -- measured live on WinDirStat's extension-summary list, each
  `list item` holding one `text` child per column. The GTK half of the
  docstring was written from a claim rather than a measurement, and
  measuring it is what changed the text: a GTK `GtkTreeView` publishes no
  row element at all, at *any* column count, so there is nothing for this
  method to read there. Measured live on the recorder's probe window, its
  one-column `Gtk.TreeView`s (`First row`/`Second row`/`Third row`, and the
  `Folders` tree's `Documents`/`Reports`/`Q1`/`Q2`/`Notes`/`Trash`) publish
  those names as `table cell`s directly inside the table, `table row`
  matching nothing, and `row_values` on one of them answers `()`; on a
  three-column `Gtk.ListStore`, the three `table column header`s are
  followed by six flat cells in row-major order. Chunking
  `elements(role=Role.TABLE_CELL, within=table)` by the
  `TABLE_COLUMN_HEADER` count stays the caller's job there, which is what
  the docstring now says.

- **`Role.TABLE_COLUMN_HEADER`.** UIA's `HeaderItem` (control type 50035)
  already reported the string `"table column header"` -- it just had no
  constant beside `Role.TABLE_CELL`/`TABLE_ROW` to spell it with, so a
  caller had to hardcode the raw string. Found live: automating WinDirStat's
  real extension-summary list, `gui.element(role="table column header",
  name="Bytes")` was the only way to reach a column header at all. Four
  at-spi role names now have no `Role` constant, not five.

- **`Element.expand()`, `.collapse()`, `.expanded` and `.expandable`,** so a
  tree row, notebook or other disclosure control can be opened and closed by
  name rather than by a gesture that only works on one platform. Found
  through pyguitest-recorder: with nothing to name, the only way it could
  emit "open this tree row" was `gui.element(role=Role.TREE_ITEM,
  name=...).double_click()`, measured live to work on Win32 and do nothing
  at all on GTK, where a double-click on a tree row activates it rather than
  expanding it. Both platforms publish a way to ask, just not the same
  shape: UIA's ExpandCollapse pattern offers separate `Expand()`/`Collapse()`
  methods and a four-state `CurrentExpandCollapseState`, while GTK (measured
  on a GtkTreeView) publishes one action, `"expand or contract"`, that
  toggles, and reports open/closed through the AT-SPI EXPANDABLE/EXPANDED
  states rather than a pattern of its own -- dogtail wires `checked` and
  `selected` to real states through its own `AccessibleState`, but never got
  as far as this pair, so `expanded`/`expandable` read the node's state set
  directly, by each state's name rather than by importing
  `gi.repository.Atspi.StateType`, so that reading them costs nothing on a
  system with no PyGObject installed. `expand()` and `collapse()` both check
  `expanded` first and no-op where the control is already in the requested
  state, which matters more on GTK, where the published action is a toggle,
  than on Windows, where it is only a defensive match to the same
  idempotence -- some UIA providers raise calling `Expand()` on an
  already-expanded node instead of tolerating it.

## [0.11.0] — 2026-09-23

### Fixed

- **The accessibility-bus probe waved through the abort it exists to prevent,
  and the test suite created the condition.** `a11y_bus_probe` asked
  `org.a11y.Bus.GetAddress` and treated a reply as "the bus answers", but
  libatspi asks *and then connects*, and the connect is what calls `g_error()`
  and takes the process down. `at-spi-bus-launcher` outlives the bus it
  launched and keeps handing out that bus's address, so a machine whose
  accessibility bus has gone passes the first question and aborts on the
  second -- `import dogtail.tree` killing any pyguitest process with SIGABRT,
  which is precisely the catastrophe the probe was written for. It now
  connects to the address it is given, in-process over a plain socket, and
  keeps "could not ask" separate: an address naming no unix socket still reads
  as unknown rather than as no.

- **And the condition was self-inflicted, by this suite and this repository's
  own harness.** `at-spi-bus-launcher` derives its socket path from
  `XDG_RUNTIME_DIR`, not from the bus it was activated on, so
  `$XDG_RUNTIME_DIR/at-spi/bus` is shared by every bus on the machine.
  `tests/test_portal_dbusmock.py` swapped `DBUS_SESSION_BUS_ADDRESS` for a
  private dbus-daemon while leaving the runtime directory alone, and
  `scripts/headless-session.sh` started a private accessibility bus with the
  developer's runtime directory inherited -- each of them rebinding that
  shared path and **evicting the real session's accessibility bus, silently,
  for every GTK3 and Qt application on the desktop, until the next login**.
  Found with four dead sockets in that directory, one per session those
  harnesses had run, and a stray `at-spi2-registryd` still holding a `/tmp`
  bus address. Both now take a private `XDG_RUNTIME_DIR` and remove it
  afterwards; the headless harness takes one always rather than only where it
  inherited none, since reusing the developer's is the whole of the bug. A
  session advertised as private has no business writing into the directory the
  real session keeps its sockets in.

- **And the probe was asking the wrong source on the session a recording runs
  in.** It knew to *connect* to what it was told, but it only ever asked
  `org.a11y.Bus` -- and libatspi does not. `atspi_get_a11y_bus` reads
  `$AT_SPI_BUS_ADDRESS`, then the `AT_SPI_BUS` property on the X11 root window
  whenever `DISPLAY` is set and `WAYLAND_DISPLAY` is not, and only then the
  session bus. A recording is exactly that session, because
  `scoped_environment` strips `WAYLAND_DISPLAY`; nothing clears the root-window
  property when the bus it names goes away, so on this developer's desktop it
  held `$XDG_RUNTIME_DIR/at-spi/bus` while the session bus answered a live
  `bus_0` — connecting to the property's address was refused, the probe said
  yes, and the recorder died of SIGABRT in its own pre-commit doctor test.
  Measured socket by socket: `bus` refused, `bus_0` connected, `bus_2`,
  `bus_3`, `bus_99` refused. The probe now walks libatspi's three sources in
  libatspi's order — with `xprop` beside `gdbus` — checks the address that same
  source would have connected to, and stops where libatspi stops. A caller who
  names `atspi` gets a refusal that names all three sources, rather than one
  that blamed the session bus while it was answering happily.

### Changed

- **`pyguitest debug` answers in Windows terms, like `doctor` already did.**
  The report is Linux-shaped, and on a healthy Windows 11 box it said so about
  the machine rather than about itself: fifteen CLI tools reported `not found`,
  eight X11/Wayland variables reported `unset`, and the three accessibility
  lines rendered their "could not ask" case -- one of them reading "not asked
  (no gdbus) -- AT-SPI is attempted anyway", which is untrue there, since
  nothing on Windows attempts AT-SPI at all. A machine with nothing wrong with
  it read as one missing two dozen things, in the output a bug report is made
  of. On a Windows session the report now lists the `image` tools alone (the
  ImageMagick `compare` that `IMAGE_LOCATE` shells out to everywhere, and the
  one thing on that platform pip cannot supply) and names the other four
  groups as Linux and BSD only; prints the X11/Wayland variables only when
  something actually set one, since a Windows host can run an X server while
  `_classify` still answers `win32`; and replaces the three accessibility
  lines with one about the element tree it does have -- UI Automation, and
  whether `comtypes` can open it. Only the rendering branches: `_debug_data`
  still asks every question on every platform, so `--json` carries the same
  fields everywhere and a consumer needs no platform branch of its own.

- **The Windows CI job is a gate rather than advice.** It was
  `continue-on-error: true`, and left out of `publish`'s `needs`, while the
  Linux-only tests still needed their guards -- a red run being a finding to
  collect rather than a broken build. Both reasons have been paid off: the
  guards landed, the suite has since run green on real Windows 11 hardware,
  and the job is green on `main`. An advisory job that nothing can fail is
  indistinguishable from no job at all once the thing it watches for works, so
  Windows breakage can now fail a build and block a release. That a release
  needs this gate is not hypothetical: 0.10.1 shipped with a module-scope
  `import grp`, so it could not be imported on Windows at all, and nothing said
  so at publish time.

- **`Capability.ELEMENT_GEOMETRY`'s own description said it was X11 and
  XWayland only.** That sentence was written when AT-SPI was the only backend
  offering it, and it ended "exactly like WINDOW_GEOMETRY on this backend" --
  a per-backend caveat sitting in the text that describes the capability
  itself. `UiaBackend` offers it too, on every Windows session, where
  `extents()` has driven real pointer clicks and `element_at()` has returned
  real tree nodes. The description now says where it is withheld is a
  per-backend answer: AT-SPI withholds it on a pure Wayland session because a
  Wayland client is never told where it sits, and UI Automation answers it
  anywhere. `docs/api.md` is generated from this text, so it carried the same
  claim.

- **The install documentation treated Windows as a platform still to arrive,
  and no longer has to.** `docs/install.md` opened that section with a
  blockquote naming 0.10.1, its module-scope `import grp` and the git URL to
  install instead, and `docs/troubleshooting.md` carried the same failure as a
  symptom to search for. This is that release, so both are gone rather than
  restated. The install page is pip-first on both platforms now — it keeps the
  Linux distribution table it always had, and puts the Windows part beside it:
  the `windows` extra, ImageMagick through `winget`, and the two silent input
  failures worth knowing before writing a test. What was specific to
  developing *on* Windows rather than installing for it moved to
  [CONTRIBUTING.md](CONTRIBUTING.md#developing-on-windows), and the recorder's
  floor moves with it, so a Windows install of either package is a plain
  `pip install`.

- **The README said Windows had never driven a real desktop.** Written when
  that was true, and left behind by the three interactive runs that followed:
  it still claimed, in four places, that everything touching a desktop was
  unrun and that every structure layout was transcribed rather than measured,
  while `docs/install.md` and `docs/validation.md` had been updated for those
  runs. It now says what has run and on how narrow a machine, and points at
  validation.md for which is which.

- **`activate_window`'s retry has run against the real foreground lock, 3/3,
  and the Windows list has no repair left in the awkward state.** The fix --
  one retry after a zero-distance `SendInput` move -- had its cause reproduced
  live on 2026-09-20 and its repair verified only against the fake `user32`
  that models the lock. It has now been driven on the box: a third process
  clicks a blocker window to the front, a plain `SetForegroundWindow` on the
  target from the probe's own process returns 0 with the foreground unmoved,
  and one second later `gui.activate_window(target)` takes it, read back
  through `GetWindowTextW(GetForegroundWindow())` rather than through
  pyguitest's own answer. Three attempts were inconclusive first, and
  `docs/validation.md` records why each was: creating two visible windows does
  not arm the lock, and clicking the blocker from the *probe's* process makes
  the plain call succeed, because `SendInput` confers exactly the entitlement
  the retry manufactures. Driven from Linux over SSH through Task Scheduler's
  `/it`, since an SSH login is not on the interactive window station and has no
  foreground to be refused.

- **`pyguitest debug`'s Windows rendering has run on Windows.** The branch
  above was written and tested against a constructed `Environment`; it has now
  printed on the real box, listing the `image` tools alone, collapsing the
  eight unset X11/Wayland variables to one line, and naming UI Automation in
  place of the three accessibility lines.

- **The `eiinput` extra's floor moves to `python-libei>=0.5.2`.** 0.5.1 is the
  version `InputCaptureSession.wait_for_activation()` subscribed to
  `Activated` with the session handle as the D-Bus object path, while the
  portal emits on its own object -- so the subscription matched nothing and
  every wait ran to its timeout. `inputcapture.py` is the only caller, and its
  timeout path returns `None`: on 0.5.1 `Capability.INPUT_CAPTURE` cannot work
  at all, and it fails as "nobody crossed an edge in time" rather than as an
  error, which is the silently-wrong answer a floor exists to prevent. The
  evidence is in this repository: `docs/validation.md` records
  `wait_for_pointer_activation()` returning on a real edge crossing on
  2026-09-12, which is 0.5.2's release date -- the capability's only live
  validation was obtained on a version the floor did not require. 0.5.2 also
  carries the `_request` double-remove fix, and `_request` backs
  `CreateSession`, `SelectDevices`, `Start`, `GetZones` and
  `SetPointerBarriers`. Not 0.6.0: that release is documentation, badges and
  the addition of `LibraryNotFoundError` to three modules' `__all__`, which
  affects `import *` and tooling rather than anything this package imports.

- **The fourth live Windows run is in `docs/validation.md`, where the other
  three already were.** The slow-desktop probe of 2026-09-22 -- a confirmation
  dialog that opens a beat after the click asking for it -- found
  `wait_for_window` unable to match a dialog `FindWindowW` answered for
  immediately, which is what produced the owned-window fix below it. That run
  reached the CHANGELOG and the backend's own docstring but never the file
  whose rule is that a claim moves only when a run is recorded there, so the
  record said three runs where four had happened. The section now records it,
  repair included: the rewritten `_is_listable` was run against that same
  dialog on that same desktop, where `wait_for_window("Slow Dialog")` matched
  the window it had timed out on, with no fallback to `FindWindowW` needed --
  so a live machine confirmed the cause *and* the fix, which is the pair this
  file exists to distinguish. `activate_window`'s retry was the one left in the
  other state -- its cause reproduced live on 2026-09-20, its fix only ever run
  against the fake `user32` -- which is why it was moved to a bullet under "Not
  run live" rather than left as a remark inside the section that produced it.
  It has since been driven against the real foreground lock, 3/3, and that
  bullet above is the current status; this paragraph records only where it
  stood when the fourth run was written up.

- **sway has run live, so the wlroots IPC backends are no longer all
  unvalidated.** `docs/validation.md`'s "Not run live" had carried sway,
  Hyprland and niri since that section was written -- their tests replay
  recorded output and stand-ins against no compositor at all. sway left the
  list on 2026-09-22, 7/7 through `examples/_sway_validate.py` on a headless
  sway 1.12 -- three runs on three separate compositor instances, since one
  green run is a coincidence and three is a result. The seven are the seven
  the script asserts: `move_window`/`resize_window` each read back at exactly
  the value asked for, `activate_window` making it the active window,
  `minimize_window` hiding it and restoring it again through the scratchpad
  that stands in for the minimize state wlroots does not have, `window_at()`
  answering with the same window, and the `close` event arriving over a real
  `window_events()` subscription. Connecting, listing and the `new` event are
  how the run finds its window rather than part of the seven. The backend was
  forced rather than composited, so
  every answer is sway's own IPC. Hyprland and niri remain, and neither is
  installed on the machine that closed sway. Documentation only -- no
  behaviour changed, which is the point: the code was already written, and
  what was missing was evidence that a real compositor answers it.

- **The element-geometry caveat now has both halves measured.** That guard
  withholds AT-SPI coordinates only for `SessionType.WAYLAND`, and GNOME and
  KDE both run XWayland, so nothing had ever exercised the branch where it
  fires. The headless sway session has no XWayland and is the first genuinely
  pure Wayland session this has run on: `_screen_coords_trustworthy` is
  `False` there, `ELEMENT_GEOMETRY` is not offered while `ELEMENT_TREE` still
  is, and `extents()` refuses with a typed `CapabilityUnsupported` naming the
  reason. The caveat is therefore about *when* the guard fires, not about what
  it does -- which is a smaller and more precise claim than it could make
  before.

### Added

- **`doctor` reports `NO_AT_BRIDGE`.** Set to anything but empty or `0`, it
  stops GTK3 and Qt applications registering with the accessibility bus at
  startup, so they publish no elements at all -- while `libatspi`, the bus and
  `dogtail` stay perfectly healthy and `windows()` goes on listing the windows
  from the compositor. GTK4 ignores it, which makes the gap look selective
  rather than total and much harder to recognise. Shells, containers, CI images
  and tool runners all export it to quiet GTK's "couldn't connect to
  accessibility bus" warning, so it is usually set by something other than the
  person debugging it: found exactly that way on a session where `doctor`
  reported `Nothing missing` while no GTK3 application could be reached at all.

- **`scripts/headless-session.sh --x11-display` finds the session's own
  XWayland and points the command at it**, so the XWayland half of a Wayland
  desktop can be exercised from this harness -- which it could not be at all
  before, DISPLAY being unset on the way in and the inner display number being
  published only to a systemd user session the script does not have. Finding it
  is not a lookup: Mutter starts Xwayland lazily, so there is no process to
  read the number off until something connects, and it binds two socket files
  per display, so counting new sockets gives two answers. The script connects
  to the lowest new socket to force the spawn, then reads the number out of the
  Xwayland process's own argv. Opt-in, because exporting `DISPLAY` reclassifies
  the session from `wayland` to `xwayland` and so changes which backends
  compose -- callers wanting the pure-Wayland answer must keep getting it.
  `--a11y` starts a private accessibility bus in the same session, which a
  private session bus otherwise has no systemd to activate; without it nothing
  publishes an element and the failure reads as "no elements" rather than as an
  error. The header also now records the trap the script *cannot* close: uinput
  injected from inside a headless session goes to the seat, which is the real
  desktop, not the headless compositor.


- **Two exceptions a caller could catch but never import are now part of the
  public surface: `ElementNotActionable` and `PortalTimeout`.** Both were raised
  from real paths and named in the docstrings around them --
  `Element.click()` raises the first through `atspi`, `uia` and the coordinate
  fallback, and the portal request path raises the second -- while the package
  root imported their ten sibling exceptions and left these two out. The cost
  was not only an import: `docs/api.md` builds its Exceptions table from
  `__all__`, so on a page headed "every public name in `pyguitest`" the two were
  simply absent, and a script wanting to tell "this element exists and cannot be
  pressed" from "this element is not there" -- the distinction
  `ElementNotActionable` exists for, as `ElementNotFound`'s counterpart -- had
  to reach into `pyguitest.errors` for it. Same regression as `ElementNotFound`
  itself, which `TestPublicExports` has guarded since it was found the same way;
  the guard now covers these two as well.

- **`TIERS` is described in the reference instead of showing an empty cell.**
  The generator renders a name's description from its own docstring, and a value
  like `TIERS` has none to give -- it borrows `dict`'s, which `first_line`
  refuses on purpose, since that text differs between interpreters and the file
  is byte-compared on every version CI runs. A name in `__all__` therefore read
  as a blank row, with the six meanings it holds unreadable anywhere in the
  docs. `TIERS` now carries an attribute docstring — PEP 257's string literal
  after the assignment, which `tests/test_style.py` asks for in place of a
  Sphinx-style `#:` comment — and the generator reads it, so the sentence sits
  next to the value it describes and the next value needing one has somewhere
  to put it.

- **The Windows key vocabulary is public in both directions**, because the half
  of a recorder that *captures* input needs it rather than this backend does: a
  Windows input hook reports a **virtual-key code**, and a script replayed by
  `press_key` has to say a **keysym name**. `win32.virtual_key_code("Return")`
  answers the forward direction — the lookup `press_key` itself uses, now with
  one implementation instead of two — and
  `win32.key_name_for_virtual_key(0x0D)` the reverse, with
  `key_names_for_virtual_key` for the five codes whose translation is not
  one-to-one: Windows gives the main Enter and the keypad's the same virtual key
  (`("return", "kp_enter")`), the two Meta spellings are one key on each side
  (`("meta_l", "super_l")`, `("meta_r", "super_r")`), Ctrl+Break has two X11
  names, and AltGr *is* the right Alt key there. A code this package
  cannot name answers `()` and `None` rather than inventing something, since a
  name that would not replay is worse than an honest gap. All three are pure
  table lookups — no DLL, no COM, no backend behind them — so they answer before
  anything is connected, and the reverse table is built from `_KEYSYM_VK` so the
  two directions cannot drift apart. Everything else in those tables stays
  private; these three names are the boundary.

- **Windows elements: `uia`, the UI Automation backend, registered at 90 — so
  `find_element`, element actions, element geometry and hit-testing exist on
  Windows behind the `windows` extra.** `win32` gave Windows screens, input,
  windows, capture and the clipboard, and its refusal for elements named what
  was missing: those are UI Automation's, and UI Automation needs COM.
  `UiaBackend` is that half — `GetRootElement`/`FindAll` for search, the control
  patterns for actions (`Invoke`, `Toggle`, `SelectionItem`, `ExpandCollapse`,
  `Value`, `Text`, `RangeValue`, `ScrollItem`, with `LegacyIAccessible` as the
  MSAA fallback no provider is obliged to avoid), `CurrentBoundingRectangle` for
  geometry and `ElementFromPoint` for hit-testing. The search is deliberately two
  layers: every filter that UIA can express becomes a property condition, folded
  two at a time onto one `CreateAndCondition` together with UIA's own
  control-view condition, and everything that comes back is then checked against
  the *same* predicate the AT-SPI backend applies — so a condition this module
  got subtly wrong can only make the narrowing coarse, never turn into a
  silently missing match, and a Windows `find_element` means what a Linux one
  means. `push button` and `panel` map to two control types each, so a role
  filter is sometimes an `or`, folded the same way; the three-or-more condition
  forms want an array of interface pointers, which a Python caller has no
  natural way to pass through comtypes and does not need. **None of it has run
  on a Windows machine**: the type library, the property and pattern ids and
  every call shape are transcribed from Microsoft's documentation, the tests
  drive a fake COM client that evaluates conditions the way a provider would, and
  two hedges exist because no document settles them — each `Current*` property is
  read both as an attribute and as `get_Current*()`, and the point handed to
  `ElementFromPoint` comes from the typelib's own `POINT` where it has one and
  from `_winapi`'s identical declaration where it does not. The per-thread DPI
  context `win32` was already setting moved into
  `_winapi.set_thread_dpi_awareness`, which both backends now call at the same
  point in construction: UIA's rectangles are physical pixels, so a thread that
  had not said which it is would read a virtualised desktop on one half of a
  session and the real one on the other. `ElementNotActionable` grew an optional
  reason — "found it, cannot press it" is one typed answer on both platforms, and
  the sentence explaining it is the platform's — and docs/validation.md carries
  the list the first real run has to confirm.

- **Windows is now a session this package detects, describes and advises on —
  described before it was drivable, deliberately.** `SessionType.WIN32` and
  `Compositor.DWM` exist; `detect()` tells a Windows session from a Linux one by
  `sys.platform` *before* it looks at `DISPLAY` and `WAYLAND_DISPLAY`, because
  both are settable there by an X server, by WSLg or by a Cygwin shell and
  neither means what it means on Linux; and `Environment` carries what actually
  describes such a session — the window station, this process's integrity level,
  the integrity level of the process that owns the window in front (the pair
  UIPI needs), the DPI awareness mode, the build and edition, the low-level hook
  timeout, and whether `comtypes` is importable, which is the one thing deciding
  whether an element tree can exist at all. Three properties had to be corrected
  at the same time, and they are why this half went first: `can_inject_input`
  and `input_transport` looked only at Linux mechanisms, so a Windows session
  injected input perfectly well while reporting that it could not — and every
  hint gated on that sent the reader off to install ydotool — and
  `can_use_atspi` now answers False there by definition rather than by absence,
  since AT-SPI is not missing on Windows, it does not exist. `pyguitest debug`
  prints all of it, `pyguitest doctor` answers in Windows terms, and `connect()`
  reports the tier-1 capabilities with a reason naming what is missing, which
  was the honest answer until `win32` landed below it.
- **The install advice is written for Windows too.** `detect_distro()` returns
  the edition and build there — and for Cygwin and MSYS2, whose `/etc/os-release`
  describes the emulation layer rather than the machine — so a Windows reader is
  no longer offered `sudo apt install python3-gi` for a box that has never had
  apt. `hints_for()` has Windows rows of its own: the `windows` extra for the
  element tree, a session that is not on an interactive desktop, a target window
  running at higher integrity than this process (UIPI drops that input silently,
  which is the one Windows failure a test cannot see), a build below the capture
  floor, and ImageMagick, the one dependency pip cannot supply there. None of
  their component names matches a Linux one, because `advice()` decides what to
  append by matching on those names — the udev walkthrough on "membership of the
  'input' group" and the extra line on "AT-SPI" — so a shared name would print a
  page of Linux instructions underneath a Windows hint. A test holds the two
  sets apart rather than a comment asking nicely.
- **`pip install 'pyguitest[windows]'`**, which installs `comtypes` for UI
  Automation and nothing else: every other Windows mechanism this package will
  use is a `ctypes` call against DLLs the process already has loaded, so a bare
  install is enough for everything but elements. The requirement carries a
  `sys_platform == 'win32'` marker, so the command succeeds and does nothing on
  Linux or macOS, and the classifiers and keywords now name Windows. The README
  edit and the packaging edit landed together on purpose:
  `tests/test_docs.py` parses the extras named in one against the extras
  declared in the other, and either half on its own fails it.
- **A `windows-latest` CI job**, running the fake-driven suite where nothing
  Windows-specific has been written yet — which is the point: an import-time
  failure in a Linux-only module is the likeliest first surprise and it is
  invisible on every other runner. It asserts that the suite collected, that a
  floor of tests actually ran, and that the X11, AT-SPI, D-Bus and portal tests
  *skipped* rather than quietly passing, since a run with no skips reads as
  support for a platform nothing has been tested on. It reports rather than
  gates for now (`continue-on-error`), because its first red run is where the
  remaining Linux-only tests that need guards will be found.
- **`docs/developers/adr-003-windows.md`**, recording the split — `ctypes` for
  everything in-process, one `comtypes` extra for UI Automation, two registered
  backends (`win32` at 70, `uia` at 90), no `pywin32`/`pywinauto`/`pyautogui`
  wrapper — with the alternatives rejected and the reasons kept, and the two
  places it deliberately disagrees with the macOS plan: neither backend is
  `opt_in`, because there is no consent dialog on Windows to avoid, and "there
  is no command-line tool to adapt" is a finding about the platform rather than
  a gap in the plan.
- **`Win32Backend`, registered at 70: a Windows session is now drivable, not
  just describable.** It answers screens and their scaling (per-monitor DPI,
  and its own thread set per-monitor-v2-aware because `SendInput` takes physical
  pixels while an unaware thread gets a virtualised desktop), input (mouse and
  keyboard through `SendInput`, so a chord or a double-click is one call and
  cannot be split by anything else's input), windows (`EnumWindows` filtered
  down to the ones a caller means, geometry, placement, activation,
  minimize/restore, `window_at`, the title), the tier-6 reads (pointer
  position, button and key state, cursor shape), screen and window-region
  capture through GDI, and the clipboard through `CF_UNICODETEXT`. It refuses
  what it cannot honestly serve: no element tree (that is `uia`, a later
  phase), no `WINDOW_CAPTURE` — a blitted window rectangle includes whatever is
  on top of it — and `sync()` raises naming the reason rather than sleeping
  under the name of a guarantee, since `SendInput` reports how many events it
  queued and nothing about what consumed them.
- **`WINDOW_EVENTS` on Windows, through `SetWinEventHook`.** `window_events()`
  installs three hooks — `EVENT_OBJECT_CREATE`..`_DESTROY`,
  `EVENT_OBJECT_NAMECHANGE`, `EVENT_SYSTEM_FOREGROUND` — and a pump thread of
  its own for the life of one call, the same per-call lifecycle
  `GnomeShellBackend.window_events` gives its D-Bus subscription rather than a
  hook this backend keeps running. A raw WinEvent hook is far noisier than the
  "new"/"title"/"close"/"focus" stream this yields — it fires for every
  window-class object on the desktop, controls included, not only the
  toplevels `windows()` reports — so a `known`-handles set, seeded from
  `windows()` before the first event is read, is what narrows it down and what
  lets an `EVENT_OBJECT_DESTROY` answer "close" even for a window this call
  never saw created, which is the ordinary case for `wait_window_close`. This
  closes the one capability gap that made a Windows session materially less
  capable than a Linux one with a compositor IPC backend or GNOME Shell's
  extension: `wait_for_window`/`wait_window_close` now block on real
  notification there too, instead of polling.
- **`Session.wait_for_idle` on Windows, through `GetProcessTimes`.** CPU time
  comes from the Win32 API instead of `/proc` or `ps`, at a hundred-nanosecond
  resolution neither of those can match, and the exited-versus-unreadable
  distinction that method's own docstring insists on is read from
  `OpenProcess`'s `GetLastError`: access denied is a live, merely protected
  process, which must not be reported as idle, and anything else failing the
  open reads as gone.
- **`Session.wait_for_process` on Windows, through
  `CreateToolhelp32Snapshot`** — with the capability cut written down rather
  than hidden. It raised `PyGUITestError` there, because the `/proc`-or-`ps`
  process table it is built on exists on neither Windows nor any route to it.
  Toolhelp's snapshot replaces that table: no process handle is opened, so
  services and other users' sessions are listed as readily as this user's own.
  What it reports is `szExeFile` — **the executable's filename, not the command
  line** — so the pattern matches `"notepad.exe"` here where it matches the
  whole argument vector everywhere else. The alternative was WMI's
  `Win32_Process.CommandLine`, and the reason it lost is that reaching it means
  a `wmic` or PowerShell subprocess of roughly a second, paid on *every poll* of
  a loop whose default interval is 0.5s. So `wait_for_process("notepad")` works
  where it previously could not run at all, and a pattern depending on an
  argument — a script behind its interpreter, most often — matches nothing and
  times out instead of raising. That last part is the honest cost of the trade,
  and pids are the way around it: nothing else about them is narrower on
  Windows, `start_app(...).pid` covers a program this session launched and
  `Window.pid` covers one it did not, both feeding `wait_for_idle` directly.
  See docs/troubleshooting.md and docs/developers/adr-003-windows.md.
- **One `_winapi` module holding every prototype, structure and constant.** The
  seam exists for two reasons: a wrong `argtypes` truncates a pointer or a
  64-bit handle and the symptom shows up somewhere else, so every declaration
  sits in one file where it can be checked against Microsoft's documentation in
  a single pass; and it is what the tests drive, the same shape as
  `tests/test_x11.py` faking the `Xlib` modules. Nothing is loaded at import —
  `import pyguitest` still works where `ctypes` has no `WinDLL` — and every
  non-pointer field is a fixed-width type, because `ctypes.wintypes` is only
  right *on Windows*: on Linux its `DWORD` is eight bytes, which laid `INPUT`
  out at 56 bytes against Windows' 40 before it was measured. One documented
  layout, asserted on every platform in the test suite.
- **A fake-driven suite for both, 128 tests over two files.** `user32`,
  `gdi32`, `shcore`, `dwmapi` and `kernel32` are replaced with small fakes that
  record their calls, so the message layout, the flag pairs, the filter and the
  refusal messages are checked on a Linux machine with no Windows in sight. Four
  real bugs came out of it, all of them the kind a run on hardware would have
  blamed on the platform: the two side buttons sent `XBUTTON1`/`XBUTTON2` in
  neither `mouseData` nor anywhere else, so Windows would have seen an
  `XDOWN`/`XUP` pair with no idea which button it was; the side-agnostic state
  table was keyed by `VK_*` *name* where the query holds the resolved value, so
  asking whether Shift was held answered False while it was; the window filter
  dropped a window that said `WS_EX_APPWINDOW` before it noticed it also said
  `WS_EX_TOOLWINDOW`, making a taskbar-listed window no test could reach; and
  `KEY_ALIASES` merged SendKeys' long names the wrong way round, so `{ENTER}`
  resolved to a short alias instead of the key it names.

### Fixed

- **`docs/api.md` said three key-injecting calls needed no capability at all.**
  `send_keys` is `KeySender(self).send(keys)` -- it names no `Capability` and
  makes no `self.<name>()` call -- and the generator derives the table by
  following exactly those two things, so it found nothing, and neither did
  `press_tab`, which is sugar over it, nor `assert_tab_order`, which presses
  Tab through both. Two rows showed an empty "Needs" column and the third
  omitted `KEY_EVENT`, on a page headed "every public name in `pyguitest`".
  The generator now also follows the helpers a method hands its work to,
  matched on the constructor rather than on `.send(`, which is too common a
  name to key a table on. Runtime behaviour was never affected; only the
  documentation derived from it.

- **`focused()` could still be taken down by a raw backend error while
  scoping.** The guard caught `PyGUITestError`, but neither call it wraps is
  confined to this package's exceptions: `AtspiBackend.active_window` reads
  `window.handle.getState()` and `Element.children` reads `self.node.children`,
  both straight through to AT-SPI, so a node whose process has gone raises a
  dogtail or D-Bus error instead. That broke the contract the method is built
  on -- failing to scope is meant to cost correctness nothing, because the
  whole desktop is searched instead.

- **`headless-session.sh --x11-display` exported a display it had never
  connected to.** The probe's exit status was discarded, so a run with no
  python-xlib (which cannot start Mutter's lazily-spawned Xwayland at all, let
  alone find it) fell through to a guess from the socket name and exported it
  anyway. The chosen display is now verified with the session's own cookie
  before it is exported, and the script says what it could not find otherwise.

- **`--a11y` reported success with no accessibility registry.** Without
  `at-spi2-registryd` the bus comes up and answers nothing, and
  `Atspi.get_desktop(0)` succeeds against that -- so the run did not fail, it
  quietly tested nothing, which is the exact shape the option exists to
  prevent. A missing daemon is now named and the run refused, since `--a11y`
  was asked for explicitly.

- **`extents()` handed back AT-SPI's "no position" marker as if it were a
  rectangle.** A component that is not currently showing reports `INT_MIN` for
  x and y rather than failing, usually with a 1x1 size -- which slipped past
  the existing zero-size check. Nothing a caller can use comes of that: a click
  point derived from it is nowhere, a containment test against it is always
  false, and `_area` scores it 1, the smallest possible, which is exactly what
  `element_at` reads as *most specific*. Not an edge case either: **177 of the
  207 nodes in an ordinary gedit window report it**, every one of them inside a
  popover or menu that has not been opened (GNOME Shell 51.rc). `None` is
  already what this method promises "where it has no useful one", so that is
  what it now answers. The threshold sits far below any real coordinate, so a
  window dragged off the edge of a multi-monitor desktop keeps its negative
  position.

- **`focused()` could be taken down by an application closing while it
  looked.** Scoping to the active window's application reads a pid off each
  application node, and a node whose process has exited raises on that read --
  ordinary on a live desktop, and previously fatal to a call that has nothing
  to do with the application that vanished. It now skips such an application,
  which is the rule `element_at` has always applied to the same hazard.

- **`focused()` answered with the shell's own window on GNOME, and cost 4.5s
  to do it.** Two elements carry AT-SPI's `FOCUSED` state on that desktop --
  GNOME Shell's `Main stage` toplevel *and* the focused widget inside the
  active application -- and a walk from the tree root reaches the shell's
  first, so `found[0]` was the shell's. `focus_tracking_works()` therefore
  answered `False` on a desktop that demonstrably publishes per-widget focus,
  and `docs/validation.md` recorded that as a property of GNOME rather than as
  our own bug. It now searches the active window's application before
  broadening to the desktop, and prefers a widget over a toplevel claiming the
  same state. Measured on GNOME Shell 51.rc: **4.49s to 0.33s**, and the right
  element -- confirmed in both toolkits and both protocols, GTK3 through
  XWayland and GTK4 as a native Wayland client. `WINDOW_STATE` is used where
  present and never required; the whole-desktop walk remains the fallback, and
  a desktop where only a toplevel claims focus still reports `False`, which is
  what the probe is for.

- **`doctor` no longer tells an XWayland session that input cannot reach its
  native Wayland clients when it can.** The note fired on the session type,
  while the limitation belongs to XTest and the tools built on it: uinput and
  libei inject below the compositor and reach every client on the seat. It
  printed `XWayland: synthetic input reaches X11 clients only` three lines
  under `input uinput (in-process)`, in the same eight-line report. Now asked
  of the transport that will actually carry the events, and it names the tool
  it means. Confirmed live on GNOME Shell 51.rc by typing a unique marker into
  a native Wayland client and reading it back out through AT-SPI.


- **Windows `find_windows` no longer drops every owned window, so a dialog is
  reachable by title at last.** The filter behind `windows()` copied Alt-Tab's
  rule, which hides a window that has an owner because such a window travels
  with its owner -- close the owner and it goes too. That is a claim about what
  a user switching tasks wants to see, and it is the wrong question for a test.
  A dialog created with an owner (`CreateWindowExW`'s `hWndParent`, which is
  what nearly every Find/Replace, About and confirmation dialog is) is visible,
  clickable, and exactly what a caller means by "the window I am waiting for".
  Dropping it made those dialogs structurally unreachable: not merely missed by
  `find_windows`, but `wait_for_window("Slow Dialog")` returning None forever,
  with not even a `.*` search containing it, while `FindWindowW` answered with
  the handle immediately. Found live on a real Windows 11 desktop, driving a
  deliberately slow probe window that opens a confirmation dialog a beat after
  the click that asked for it -- the dialog appeared, the driver's own
  `wait_for_window` timed out, and the probe had to fall back to `FindWindowW`
  by handle. `_is_listable` now keeps an owned window and drops only what it has
  a real reason to: invisible, `WS_EX_TOOLWINDOW` without `WS_EX_APPWINDOW`,
  DWM-cloaked. `WS_EX_APPWINDOW` still overrides the tool-window rule, so a
  utility window with a taskbar entry stays reachable. Three tests that pinned
  the old rule were rewritten rather than deleted, and two others that had used
  an owned window merely as a convenient unlistable example now use a tool
  window, so the owned/tool-window distinction is asserted directly.

- **`CapabilitySet` dropped its own two methods through nine more ways than
  it was fixed for.** The class exists so a negotiated set can be reported and
  diffed against what is missing (`.report()`, `.missing`), and since the four
  set *operators* were re-wrapped the fix had looked complete — `frozenset`'s
  methods return a plain `frozenset` even on a subclass instance, so `|`, `&`,
  `-` and `^` were pinned by a test while the four *named* methods beside them
  were not: `caps.union({...})`, `intersection()`, `difference()` and
  `symmetric_difference()` all came back a `frozenset`, and so did
  `caps.copy()`, which is the call a caller makes before handing a merge on.
  The four reflected operators were missing too, and that one is not
  symmetrical: `frozenset({...}) | caps` asks the *subclass* side first, so
  without `__ror__` — and `__rand__`, `__rxor__`, `__rsub__` — it was answered
  by `frozenset.__or__`, and a caller combining capabilities from the other
  side of the documented `gui.capabilities | {...}` shape got a type with no
  `.report()` on it. All nine are re-wrapped now, one test per family -- and
  the four reflected ones compute through a plain frozenset
  (`frozenset(other).union(self)`) rather than `super().__ror__(other)`, since
  typeshed's frozenset stub leaves all four out even though the type has them
  at runtime, so the `super()` form does not type-check. A plain `set` on the
  left still comes back a `set`: set and frozenset are siblings, so no
  reflected method of this class is consulted for it. That is documented in
  the source rather than worked around, since the alternative is a wrapper
  that has to lie about being a set.

- **`mypy` could not pass on Windows, so `scripts/pre-commit-test.sh` could
  not go green there.** Five errors, all the same shape and all present before
  this change: mypy checks against the platform it runs on, and typeshed
  leaves out the Unix-only names -- `socket.AF_UNIX` (three sites in `ipc.py`),
  `grp.getgrnam` and `os.sysconf` -- when that platform is Windows. Linux CI
  never saw them. The socket family is now looked up once
  (`getattr(socket, "AF_UNIX", -1)`, since CPython does not define it on
  Windows either), which makes a compositor connection fail with the `OSError`
  it already handled instead of an `AttributeError`; the other two carry a
  targeted `type: ignore`, because their runtime behaviour is right. Checked
  clean under `--platform` win32, linux, freebsd and darwin.
- **`activate_window` on Windows raised whenever another process held the
  foreground, which is the ordinary state of a two-window test.** Found live,
  with a second window brought to the front by a click and this process idle
  for a few seconds: `SetForegroundWindow` is refused unless the caller has
  just had input of its own, and the backend -- which reads the result back
  rather than trusting the call, correctly -- raised `did not become the
  foreground window`, every time. Four remedies were tried from that exact
  state. Plain `SetForegroundWindow` and `AttachThreadInput` to the foreground
  thread were refused; a synthetic Alt tap and a `SendInput` mouse move of zero
  distance both worked. The backend now retries once after the zero move, which
  displaces nothing and opens no menu (the Alt tap would), and reads the answer
  back exactly as before, so a window that still will not take the foreground
  still raises, and a minimized one is not retried. Tested against a fake
  `user32` that models the lock, and not yet re-run on the real one.
- **A `Window` passed as `within=` failed with `AttributeError: 'Window' object
  has no attribute 'node'`.** `find_window` returns a `Window`, `within=` wants
  the `Element` that `window_element` returns, and the mix-up surfaced from
  inside whichever backend was in use, naming an attribute and not the
  mistake. `elements()` (and so `element()` and every widget finder) now raises
  a `TypeError` that says to use `gui.window_element(title)`.
- **`docs/validation.md`'s Windows scope entry contradicted the sections
  above it.** The first item under "Not run live" still claimed that
  everything on a Windows interactive desktop was unrun as of 2026-09-18,
  directly below a section recording that run on 2026-09-19 -- two answers to
  one question, and a list that read as untouched when most of it had been
  settled. The entry now says what the list is: what neither the SSH session
  nor the interactive desktop reached. The `INPUT`/`cbSize` item leaves with
  it, since the live `SendInput` click and typing recorded above are that
  structure being accepted -- `win32` raises when any event fails to queue.

- **`can_capture` and `can_use_clipboard` contradicted the Windows backend.**
  Both answer the same question a capability answers, and both were still
  Linux-shaped: `can_capture` counted a screenshot tool, python-xlib or the
  portal, and `can_use_clipboard` counted a clipboard tool. `Win32Backend`
  needs none of those -- it blits through GDI and encodes the PNG itself, and
  opens the clipboard through user32/kernel32 -- so on Windows both reported
  False beside a backend declaring SCREEN_CAPTURE and CLIPBOARD. Measured on
  Windows 11. The Windows work gave `can_inject_input` its branch for
  SendInput and missed these two; they now answer from the platform as well.

- **`Element.parent` answered with a null-pointer element at the tree root
  instead of None.** COM returns a **NULL interface pointer** where there is
  no object, and a NULL pointer is an ordinary Python object -- not `None` --
  so the `is None` guard in `UiaBackend._parent` never fired. A caller walking
  upwards got `Element('unknown', '')`, wrapping address zero, whose `alive`
  is False and whose every property answers its empty default, in place of the
  documented None. `_null_to_none` now converts it, and the same conversion is
  applied to the other three COM returns that were relying on `is None` --
  `GetCurrentPattern`, `ElementFromPoint` and `DocumentRange` -- which were
  correct only by accident, via a raise-and-catch on a null dereference.
  (`GetCurrentPattern` took that path for every pattern an element does not
  publish: seven raised-and-caught exceptions per element in `actions` alone.)

  Found on Windows 11 build 26200, and not findable any other way: every fake
  COM client in the suite returned Python's `None`, because that is what
  Python returns. The fakes now answer with a falsy non-None stand-in, and
  three tests fail without the fix.

- **`find_window` picked the bottommost window on Windows, not the topmost.**
  `Session.find_window`/`wait_for_window` take the last of `windows()` as "the
  topmost match", which holds because every other backend reports windows
  bottom-to-top -- X11 from `_NET_CLIENT_LIST_STACKING`, the compositor-IPC
  backends by their own documented convention. `Win32Backend.windows()`
  returned `EnumWindows`' order instead, which runs top *down*, so a title two
  windows shared resolved to the one at the bottom of the stack -- the same
  bug fixed for X11 in the window-title-collision work, arriving again on a
  second platform and invisible until two windows share a title. `windows()`
  now reverses, and `Win32Backend.wait_for_window` takes the last match so the
  two agree about which window one title means.

- **`doctor` and `report --json` disagreed about the Windows version.** The
  registry still writes `ProductName` as "Windows 10 Pro" on a Windows 11
  machine; `hints.detect_distro()` corrected for that and
  `Environment.summary()` did not, so one run on one machine printed both
  "Windows 11 Pro (build 26200)" and "build 26200, Windows 10 Pro". The
  correction now lives in `session._windows_edition_name()` and is applied
  where the field is populated, so every reader gets the same answer.
  Measured on a real build 26200 box.

- **The UIPI note fired on every ordinary Windows session.** It was gated on
  this process not being elevated, which is the state of every normal login,
  so it appeared in every Windows report ever printed -- which is how a reader
  learns to skip the notes. UIPI only drops input where the *target* window is
  the more privileged of the two, so the note now requires that as well,
  matching the gate its corresponding hint already used.

- **A window opening while `window_events()` seeded itself was reported as a
  title change rather than a new window.** The hook is installed before
  `known` is seeded from `windows()`, deliberately, so nothing opening during
  the seed is missed -- but such a window lands in the snapshot *and* has a
  create event queued behind it, and a rule keyed only on `known` read that
  second one as "title". A caller filtering the stream for `change == "new"`
  would never see it open. `EVENT_OBJECT_CREATE` is now "new" whenever the
  handle is listable; the known/unknown split stays on `EVENT_OBJECT_NAMECHANGE`,
  where it earns its keep.

- **`GetLastError` was read through a second `ctypes` call**, which Python's
  own documentation calls unreliable because ctypes may make Windows calls of
  its own in between. That read is what tells a live-but-protected process
  from an exited one in `wait_for_idle`, and a stale value fails in the
  dishonest direction -- reporting a busy process as gone. The Windows
  libraries are now loaded with `use_last_error=True` and the value read via
  `session._last_error()`.

- **`move_mouse_naturally`'s `pause` silently did nothing on a short enough
  move — most notably `start == target`, reachable with every shaping term
  left at its default.** The shaped path collapses to one or two points
  after `_dedupe`, and the split that inserts the hesitation required more
  than two to fire at all, so the call returned having simply skipped the
  pause it was asked for — no error, no warning. The split now runs
  whenever `pause` is given: down to a single point it still lands correctly,
  since the formula's second half comes out empty and `_walk` treats an
  empty path as the no-op it is.
- **`import pyguitest` raised `ModuleNotFoundError: No module named 'grp'` on
  Windows.** `session.py` imported `grp` at module scope to ask whether an
  `input` group exists — a question that only has an answer on a Linux or BSD
  machine — and the module does not exist on Windows, so nothing could import
  the package there at all: the failure came before any probe ran, which is why
  the new `windows-latest` job exists to catch its relatives. The import moved
  into `_has_input_group()`, where the question is asked.

## [0.10.1] — 2026-09-13

### Added

- **`Session.move_mouse_naturally(x, y, via=…, …)`**, a pointer move whose
  path is shaped rather than straight — and the reason it sits beside
  `glide()` rather than inside it. `glide()`'s own docstring is deliberate
  about this: its route is straight unless `via` names waypoints, and it
  calls the natural-looking alternative "the randomised, natural-looking
  wobble that bot-detection evasion goes in for. That would only buy
  flakiness here". That reasoning still holds for what `glide()` is for, so
  `glide()` is unchanged and now points at this instead. What changed is
  that a case turned up where the path *is* the thing under test rather than
  noise in it: a window region that reacts to the pointer being over it —
  reveal-on-hover, tooltips, enter/leave crossings and hot corners all fire
  on the way there rather than on arrival. Four published behaviours do the
  shaping: a minimum-jerk speed ramp, an arch bowing each leg perpendicular
  to itself, a few pixels of seeded drift, and an overshoot that runs past
  the target before correcting onto it. `via` takes waypoints exactly as
  `glide()` does, but lands on them where `glide()` passes through them,
  because an arch needs both of its ends known. The target itself is exact,
  since everything clicked afterwards depends on it. `duration`, `rate` and
  the trailing `event_delay` follow the conventions already here; `latency`
  is a new pause before the pointer starts, defaulting to the session's
  `event_delay` so one knob still paces a script. Every path is seeded —
  derived from the move itself unless `seed` is given — because unseeded
  randomness here would buy back exactly the flakiness `glide()` refuses,
  and would make a second run of the same move impossible to match.

### Fixed

- **The README's usage example introduced window lookups as "Windows by title
  regex."** That was the whole story when it was written; `find_window`,
  `find_windows`, `wait_for_window` and `expect_window` have taken an `app_id`
  since 0.7.0, which is the thing a reader reaches for when a title drifts with
  its document — and the reason a recording replays as
  `expect_window(app_id=...)` rather than on a title. The example now shows
  both forms. Found while checking the recorder's claim that pyguitest could
  only match a window by title, which the shipped API had outgrown.

## [0.10.0] — 2026-09-13

### Added

- **`Element.double_click()`**, so an element can be double-clicked without
  going back to the session for it. An element could be clicked but not
  double-clicked, and the reason was structural rather than an oversight:
  AT-SPI publishes no double-click action to name, and two `click()` calls
  are two accessibility-bus round trips — slower than any toolkit's
  double-click interval — so the pair arrives as two single clicks and a
  double-clicked folder icon simply never opens. The gesture therefore has
  to come from the pointer, and the pointer belongs to the `Session`, never
  to an element or a backend. So a session now binds itself into every
  element it hands out, and elements made while walking the tree inherit it,
  which is what keeps `gui.root_element().child(...)` — the locator shape a
  recording emits — able to answer the call. `root_element()` and
  `element_at()` needed binding explicitly, since both bypass `elements()`,
  the single place the other eleven element factories funnel through. An
  element taken straight from a backend still has no session to reach the
  pointer through, and now raises `PyGUITestError` naming
  `Session.double_click_element` rather than failing obscurely.
  `docs/api.md` gains the row, since the `Element` protocol is rendered
  there.

- **`find_window`, `find_windows`, `wait_for_window` and `expect_window`
  take more than one `app_id`.** A window's application id is not the same
  string on both protocols: it is the `xdg_toplevel` id on Wayland and the
  class half of `WM_CLASS` on X11, and neither is derivable from the other —
  `org.gnome.TextEditor` against `gnome-text-editor` — so a script replaying
  a recording made on the other one could only name one spelling and fail, or
  hand-roll a lookup per spelling. A sequence now matches a window whose app
  id is any of the ids named (`app_id=("org.gnome.TextEditor",
  "gnome-text-editor")`). Each entry stays an exact match — no substring or
  case-folding cleverness, since the two spellings share nothing to fold — a
  plain string behaves exactly as it did, and an empty sequence matches
  nothing rather than everything, the reading `app_id=""` already had.

### Fixed

- **`wait_for_process` reported nothing for a process that was running,
  wherever the lookup went through `ps` rather than `/proc`, as soon as its
  command line outran the width `ps` believed it had.** FreeBSD's `ps`
  truncates `args` to that width, which follows the terminal window or
  `COLUMNS` rather than the call — the same command came back 76 columns
  wide in one session and 22 in another — so `ps axo pid= -o args=` hands
  back command lines cut mid-word — and a long one is the ordinary case, not the
  exotic one, because an interpreter carries its own path and the whole
  script name ahead of whatever a caller is searching for. Measured live: a
  `python -c "..."` process with its token at the end of a command line far
  longer than that width was reported as not running, which is the one
  answer this method must not give by accident. The call is now
  `ps axo pid= -o args= -ww`, the BSD spelling for "as many columns as it
  takes", which procps honours as well; Linux reads `/proc` and never
  reaches it. The test that found this keeps its token at the end of a long
  command line on purpose, so it now covers the truncation; a second one
  pins `COLUMNS` and runs the real `ps`, so a dropped `-ww` fails there
  rather than depending on the width of whatever window the suite runs in.

- **`docs/getting-started.md` promised "four ways" to act on a control and then
  listed five.** The count is gone rather than corrected: the table is the
  count, and a number in the sentence introducing it is one more thing to
  update whenever a row is added. `tests/test_docs.py` gains a
  `TestLinksAndAnchorsResolve` alongside it, which checks that every relative
  link and every entry in a page's own table of contents in the user
  documentation still resolves — the same quiet class of drift, and the reason
  a renamed heading is worth failing a gate over.

- **`docs/validation.md` closed its own `inputcapture` question as "still
  open", and `docs/input.md` called the backend "never live-validated" — both
  were wrong by 2026-09-12.** The four earlier live attempts all pushed the
  pointer across the screen edges, which on a VirtualBox guest is the one pair
  *Mouse Integration* makes uncrossable: the guest's pointer is the host's
  mouse, and once the host's own cursor leaves the VM window there is nothing
  left to report, so the guest never sees an attempt to leave the screen and a
  barrier there never fires. Nothing was wrong with the client on that pair —
  it was not a reachable trigger — which is why the "Mutter never emits
  `Activated`" reading those runs produced is now withdrawn for two independent
  reasons rather than one. With Integration off (Host+I), the `inputcapture`
  live-validation script reached `done` with an activation, and an independent
  C client recorded `activation_id=1`, `barrier_id=3` and a `cursor_position`
  lying on that armed line — so `Activated` names *which* line was crossed, not
  only that one was. The C client also had two of its four barriers refused for
  sitting inside the zone rather than along its outside boundary, at
  `SetPointerBarriers` time rather than at the crossing — the spec requires a
  barrier to sit at a zone's outside boundary and be fully contained within one,
  and those two failed the first half. That matters for a multi-monitor session,
  where a bounding box puts lines at no single zone's outside boundary; what
  softens it is that a partial refusal never raises, because
  `wait_for_pointer_activation()` only raises when *every* barrier was refused.
  `docs/input.md`'s Mouse Integration note gains the second
  consequence of that setting, and `docs/validation.md`'s "Not run live" list
  is one entry shorter. Every other place that repeated the old reading is
  corrected with it: `backends/inputcapture.py`'s module docstring now says
  what was validated and when, `examples/_inputcapture_validate.py` no longer
  opens by calling itself the first live check and no longer ends a timeout by
  blaming the compositor for not triggering crossings at all — it points at
  the uncrossable edge first — `examples/README.md` stops calling that script
  unverified, and `tests/test_inputcapture.py`'s docstring records where the
  live evidence lives.

## [0.9.0] — 2026-09-12

### Added

- **`Session.wait_window_focus(window, timeout=None, interval=0.1)`**, a new
  primitive for blocking until a window actually holds keyboard focus.
  Found live on a KDE Plasma 6 replay: a freshly-opened window can exist —
  `wait_for_window` has already returned it — before the window manager has
  actually given it focus, and `activate_window()` asks for focus once and
  returns immediately, with no way for a caller to know whether the request
  was honored yet. Typed text landed in the terminal a replay script was
  itself running in because the window it had just clicked into did not
  hold focus yet at that instant. Returns whether `window` held focus by
  the deadline — `False` is a real answer to check, not something to guess
  from a `None`.

- **`Session.focus_window(window, attempts=5)`**, the activation
  `expect_window` deliberately does not do. Waits for the window's geometry
  to stop changing, then asks for focus more than once — a window manager
  can drop a single `activate_window()` outright — and confirms the request
  was honored rather than assuming, returning whether it ended up focused.
  Never raises: a backend without `WINDOW_GEOMETRY`, `WINDOW_ACTIVATE` or
  `WINDOW_STATE` reports `False`, since not being able to ask is not a
  different answer from "it did not take".

- **`Session.expect_window(title=None, timeout=None, *, app_id=None)`**,
  **`expect_element(role=None, name=None, within=None, timeout=None)`**,
  **`expect_text(role=None, name=None, *, equals, timeout=5.0, within=None)`**,
  **`expect_checked(role=None, name=None, *, checked, timeout=5.0,
  within=None)`**, **`expect_showing(role=None, name=None, timeout=5.0,
  within=None)`**, and **`double_click_element(element)`**. Moved here from
  pyguitest-recorder's generator, which used to write a private copy of
  each into every generated script it produced -- one reimplemented a real
  double-click on an element pyguitest itself had no primitive for
  (`double_click_element`), and the `expect_` family are the raising
  siblings `wait_for_window`/`wait_for_element` deliberately lack, for
  exactly the reason `find_window` raises where `wait_for_window` returns
  `None`: a script written against a specific recorded window or element
  treats its absence as the failure, not a branch to handle. Generated
  scripts now call these directly instead of carrying a private
  implementation of each.

### Fixed

- **`KdotoolBackend` never set `Window.app_id`**, unlike `X11Backend`,
  `SwayBackend`, `HyprlandBackend`, and `NiriBackend`, which all populate it.
  Found live on a KDE Plasma 6 replay: pyguitest-recorder generates an
  `app_id`-based wait when a recorded window is invisible to X11 hit-testing
  (native-Wayland popups like KDE's Kickoff menu), but that wait can never
  succeed on this backend, since every window's `app_id` was always `""`.
  `windows()` and `active_window()` now read it from `kdotool
  getwindowclassname`, mirroring `X11Backend._app_id`'s WM_CLASS-class
  convention. Note this does not make `app_id` a unique identifier on KDE:
  a shell's desktop, panels, and popups can all share one class (confirmed
  live: KWin's own `plasmashell` reports the same class for its desktop,
  panel, and Kickoff popup) — callers still need another way to tell those
  apart.

## [0.8.0] — 2026-09-10

### Fixed

- **`UinputBackend.press_key`/`tap_key` rejected `Return`, `Escape`,
  `Control_L` and thirteen more of this package's own documented key names,
  and silently pressed the wrong physical key for two others.** Key names
  here are X11 keysyms — what `GUIBackend.KEY_ALIASES` resolves its
  abbreviations to, what `X11Backend` expects, and what the xdotool/wdotool/
  wtype adapters all share — but this backend derived an evdev name from one
  as `KEY_<NAME>`, which is only right where the two spellings happen to
  agree. Found live: a recorded script replayed on a uinput session died on
  `gui.tap_key("Return")` with `ValueError: unknown key name`. Worse, two
  keysyms resolved to a real evdev code for the *wrong* key rather than
  raising: X11's `Next`/`Prior` are Page Down/Up, but `KEY_NEXT`/
  `KEY_PREVIOUS` are media track-skip controls, and X11's `Print` is Print
  Screen while `KEY_PRINT` is a printer key — both ran cleanly and pressed
  something else. A keysym-to-evdev table is now consulted before the
  `KEY_<NAME>` fallback; evdev's own spellings (`ENTER`, `ESC`, …) still
  work unchanged, since this backend's own `KEY_ALIASES` emit exactly those.

- **`Element.click()` raised dogtail's raw, GNOME-specific ponytail error on
  an element AT-SPI offered no action for at all.** The existing fallback —
  added when dogtail's own coordinate click was found to need GNOME's
  `gnome-ponytail-daemon`, absent on every other Wayland compositor — only
  works when the element exposes a `click` or `press` AT-SPI action to
  invoke instead. Some toolkits publish elements with neither: KDE's
  QML-based Kickoff menu (`Applications > Office`, `Development`, and
  friends) exposes its category labels with an empty Action interface,
  confirmed live (`node.actions == {}`) on a real KDE Plasma 6 session,
  during a recorded script's crash. With nothing to fall back to, the code
  re-raised the original exception via a bare `raise` — which reuses
  Python's original traceback unchanged, so the printed error looked
  identical to "never caught" and gave no hint the fallback had even run,
  let alone why it gave up. `Element.click()` now raises a new
  `ElementNotActionable`, naming the element's role and name and pointing at
  coordinate-based clicking (`gui.extents(element)` then `gui.click()`) as
  the way forward, instead of a message about a daemon this compositor was
  never going to have.

- **`find_window`/`wait_for_window` could resolve a title to the wrong
  window when more than one shared it.** Both took `found[0]`, the *first*
  match — which `windows()` returns bottom-to-top by stacking order, so this
  was reliably the *bottom* of the stack, not the *top* `window_at()` already
  treats as "the" window for hit-testing. Found live on Xfce/xfwm4: three
  real toplevels all share the literal title `xfce4-panel` (the visible bar,
  a second real panel, and an unexplained off-screen decoy at
  `(-9999,-9999)`), and title lookup reliably grabbed the invisible decoy —
  every relative-offset click a recorded script made against "the panel"
  landed off-screen. Now takes `found[-1]`, the topmost match, matching
  `window_at()`'s own documented convention; verified this is the right call
  live, across several minutes of real desktop activity, before changing it.
  Companion fix, needed regardless of the above: the xdotool `mousemove`
  command builder now inserts `--` before the positional x/y arguments, so a
  legitimate negative coordinate (a multi-monitor layout with a
  negative-origin screen) is not misparsed by xdotool's own CLI parser as an
  unrecognized flag.

- **Window control was unusable on a desktop with no compositor-specific
  window backend — Xfce, and any other plain X11 window manager.** A `Window`
  is backend-private, so whichever member answers `windows()` also has to be
  able to answer `move_window`/`resize_window`/`minimize_window` for that same
  `Window`. Registration priority alone did not express that: AT-SPI lists
  windows and outranks `X11Backend`, but cannot place one, so on a session
  where no compositor IPC backend or Shell extension exists to outrank both,
  `windows()` returned AT-SPI handles that only `X11Backend` could be asked to
  move — and it crashed inside python-xlib's own struct packing, below the
  level anything here could catch or report. The composite now prefers a
  member that can place windows for the four capabilities both kinds offer
  (`WINDOW_LIST`, `WINDOW_STATE`, `WINDOW_GEOMETRY`, `WINDOW_ACTIVATE`),
  falling back to plain priority when no member can place windows at all.
  GNOME, KDE and sway are unaffected: their own window backends already
  outrank AT-SPI *and* offer placement, so the invariant held there by
  construction — which is why this went unnoticed until a live Xfce run.
  Found and fixed on Ubuntu 24.04 / Xfce (xfwm4).

- **`doctor` recommended nothing on a real X11 session that had only
  `ydotool` installed.** The input-injection hint fired only when *no* input
  tool was present at all, so a keymap-unsafe `ydotool` that could not even
  open `/dev/uinput` counted as "something is installed, nothing to suggest" —
  while `xdotool`, which needs neither uinput nor any permission setup on
  X11, went unmentioned. It now asks whether the tool that actually suits
  this session is present, rather than whether any tool at all is. The
  fallback branch (no better packaged option than `ydotool` exists) keeps its
  original behaviour. Found on Ubuntu 24.04 / Xfce.

- **`GnomeShellBackend` could hang `connect()` forever on a slow-starting
  compositor.** Its D-Bus calls to the `pyguitest-window-control` extension
  used `call_sync(..., -1, ...)` — "wait forever". Found live on an
  underpowered Ubuntu 24.04 VM (software-rendered `vmwgfx`): the extension's
  D-Bus name and object can become reachable while Mutter's own
  display/compositor state is still settling, and a call landing in that
  window then blocks indefinitely — reproduced with a bare `gdbus call`, so
  it is not specific to PyGObject or to this backend's own code. Fixed with a
  bounded 5-second timeout; every caller already turns a raised error into a
  normal `BackendUnavailable`/"cannot capture" result, so this trades an
  unrecoverable hang for a fast, catchable one.

- **A portal call against an interface the running portal backend does not
  implement raised a raw D-Bus exception instead of a typed error.**
  `Environment.can_capture`'s `has_portal` heuristic only means a portal
  *service* answers the session bus, not that a given interface is
  implemented behind it — confirmed on a real box where the
  running backend, `xdg-desktop-portal-gtk`, implements neither `Screenshot`
  nor `RemoteDesktop`. `eiinput`'s own negotiation already degraded cleanly
  when this heuristic turned out to be wrong; `backends/portalrequest.py`'s
  shared `call()`, used by both `PortalBackend` and `PortalCaptureBackend`,
  did not — an unimplemented interface let Gio's `GLib.Error` escape
  unwrapped. It now raises `BackendUnavailable`, so following a `doctor`
  recommendation that turns out wrong fails the same way every other
  unsupported backend does — on the first real portal call
  (`PortalCaptureBackend` negotiates nothing at construction, so
  `connect(backend="portalcapture")` still succeeds either way; the clean
  failure lands on the first `capture()`). Found while investigating
  `can_capture`'s portal fallback; not yet reproduced against a live portal
  missing `Screenshot`, only against a fake connection modelling the same
  D-Bus failure. `PortalBackend._call_for_fd` (the Clipboard fd-returning
  calls) talks to D-Bus directly rather than through the shared `call()`,
  so it needed the same fix separately — caught by review, not live, and
  harmless until now since both existing callers already wrapped it in
  their own broad `except Exception`.

- **`GnomeShellBackend` could leak a raw `GLib.Error` from any call after
  construction, not just at construction time.** `__init__`'s own probe
  call was wrapped as `BackendUnavailable`, but `_call()` itself was not —
  so the extension being disabled, or GNOME Shell restarting, mid-session
  raised unwrapped out of `windows()`, `geometry()`, `move_window()`, and
  every other method that goes through it. The exact bug class just fixed
  for the portal backends above, not extended here until a repo-wide sweep
  caught it. Fixed at the same choke point (`_call()` itself), so every
  caller gets the typed failure without repeating the try/except.

- **`AtspiBackend.windows()` crashed the whole window list if any one
  application had exited.** `_hits_in()` (used by `element_at()`) already
  guards the identical per-application walk for exactly this reason — an
  app closing mid-walk is ordinary — but `windows()` read `app.children`
  with no guard, so it took every other application's windows down with
  it. Backs `find_windows`/`wait_for_window`/`is_window_open`/
  `wait_window_close`, so this could fire on any automated run where an
  application happens to close at the wrong moment. Fixed with the same
  guard `_hits_in()` already uses.

- **`X11Backend.window_at()` crashed the whole hit test if any one window
  closed between being listed and having its geometry read.** `geometry()`
  already raises the typed `WindowNotFound` for exactly this case, but
  `window_at()` didn't catch it, so one window closing mid-hit-test failed
  the lookup for every other window still open, including the one actually
  under the point asked about. Fixed by skipping a window that raises
  `WindowNotFound` rather than propagating it.

## [0.7.0] — 2026-09-09

### Added

- **Lookup windows by `app_id`, not just title.** `find_windows`/`find_window`/
  `wait_for_window` all gained an `app_id` keyword; `title` is now optional on
  each, guarded against neither being given. `title` matches as described
  below, `app_id` is an exact match — a window's app_id should not drift the
  way a title can (see `Window`'s docstring), so it gets the stricter
  comparison. Given both, a window must satisfy each. `app_id=""` matches
  nothing on purpose, since an empty `app_id` means a backend never filled it
  in, not a real identifier to search for. `wait_for_window` still delegates
  to a backend's own event-driven implementation (`Capability.WINDOW_EVENTS`)
  when only `title` is given; naming `app_id` always polls, since none of
  those backends learned to match on it. Closes the last piece of the app_id
  work — `X11Backend` and `GnomeShellBackend` already fill the field; this is
  what reads it back.

### Changed

- **Raised the `eiinput` extra's `python-libei` floor to 0.5.1.** Some
  compositors (GNOME 50) report `org.freedesktop.portal.InputCapture` at
  version 0 despite implementing the interface completely, which made
  `InputCaptureSession.negotiate()` refuse to run at all. 0.5.1 negotiates a
  v1 `CreateSession` fallback in that case instead — v1 covers every method
  this backend needs except `Start`, at the cost of session persistence
  (`persist_mode`/`restore_token` are v2-only and now raise
  `PortalVersionError` on a v1 session rather than being silently ignored).

- **A plain-string `title` on `find_windows`/`find_window`/`wait_for_window`/
  `window_element` now matches literally, as a substring, instead of always
  being compiled as a regex.** Found live, validating against a real KDE
  Plasma 6 / KWin session: `window_element(window.title)` — the most natural
  way to scope an element search to a `Window` already in hand — raised
  `WindowNotFound` for GNOME Text Editor's own default title, "New Document
  (Draft) - Text Editor", because `(Draft)` reads as a regex capture group
  and the literal parentheses never match themselves. Pass a compiled
  `re.compile(...)` for real regex power (alternation, anchors, flags); a
  plain string is escaped first, the same convention `elements()`/`element()`
  already use for `name`/`description`. `examples/02_find_windows.py` (whose
  whole point is FindWindowLike.pl-style regex matching) and
  `examples/_eiinput_validate.py` (a `(?i)a|b` alternation) both updated to
  pass a compiled pattern explicitly.

### Fixed

- **`Element.click()` crashed with a `gnome-ponytail-daemon` `RuntimeError`
  on any Wayland compositor other than GNOME.** dogtail's own `Node.click()`
  is coordinate-based, and under Wayland it always synthesizes that click
  through GNOME's ponytail daemon — absent on KDE/KWin, sway, Hyprland, and
  niri, where it raised before ever reaching AT-SPI. Found and fixed live
  against a real Qt6/KF6 application (KCalc) on KDE Plasma 6 / KWin, the
  first live AT-SPI run against a Qt application: `click()` now falls back to
  AT-SPI's own action interface (`doActionNamed("Press")`/`"click"`) when
  dogtail's click raises that specific error and the element offers one of
  those actions, which needs no coordinates or daemon at all. An unrelated
  `RuntimeError` is still raised as-is.

## [0.6.0] — 2026-09-08

### Added

- **`pyguitest record` hands off to pyguitest-recorder**, if it is installed.
  The recorder is where a session is captured and a script written for it;
  it was reachable only under its own name, which is one more thing to know
  about before it can be found. It is now a subcommand of the tool people
  already have.

  An alias, not an integration. The recorder depends on pyguitest, so nothing
  on this side may depend on it back: it is imported when the subcommand runs
  and not before, and the rest of the command line is passed through unread
  rather than mirrored by a parser here. The whole contract is that
  `pyguitest_recorder.cli.main(argv)` exists and returns an exit status, so a
  recorder flag added later works through the alias with no change here and no
  version floor to keep in step. `pyguitest record --help` is the recorder's
  own help for the same reason — the handoff happens before this parser is
  built, so `--help` and `--version` belong to the recorder too.

  `record` is listed in `pyguitest --help` whether or not the recorder is
  installed. Help output that varies by machine is harder to document, and the
  reader who most needs to learn the recorder exists is the one who does not
  have it.

  Where it is absent, the subcommand reports how to install it rather than
  raising, the way every other gap in that file is reported, and points at
  `pyguitest-recorder --doctor` for whether this desktop can be recorded at
  all. That question has a real answer — the recorder captures through
  XRecord, which a pure Wayland session cannot offer — but it is the
  recorder's answer to give, and repeating it here would be a claim to keep in
  step with a package this one does not depend on.

  An ImportError does not on its own mean the recorder is absent: it imports
  pyguitest, and on 3.10 tomli. Only a missing module in the recorder's own
  namespace is reported as "not installed", because telling someone to install
  a package they already have sends them the wrong way; anything else is
  printed as the error it was.

- **`Element.alive`**, so a caller holding one across time can check whether
  the underlying widget still exists before touching it — the same question
  `Session.is_window_open` already answers for a stale `Window`. Every other
  `Element` property raises from wherever it is touched once the widget is
  gone (an application redraw, a closed dialog), with nothing to check first
  until now. Reads dogtail's own `Node.dead` rather than a raw AT-SPI state
  flag, and folds a node fully reaped from the bus — where even asking
  raises — into the same `False` rather than propagating the exception a
  read-only query should not produce.

- **The library now logs.** `backends/__init__.py` gets a `logging.getLogger(
  __name__)` at debug level for every backend a plain `connect()` tries
  during automatic composition — built, declined with its reason, or simply
  not applicable — and at info/warning for the final composed set or the
  fallback to `NullBackend`. Backend selection was the one place a backend
  could drop out of a session silently: no exception reaches `connect()`,
  nothing about it shows up in the final capability set, and "why doesn't
  this desktop have window listing" had no answer without turning on
  logging. Never configures handlers or levels itself — an application wires
  those up, as always with a library logger — and, deliberately, nothing
  here ever logs keystrokes or clipboard contents.

- **Six operations only X11 serves — `pointer_position`, `is_button_pressed`,
  `is_key_pressed`, `set_window_title`, `lower_window`, `is_window_cursor` —
  were documented public API reachable only through `Session.__getattr__`'s
  dynamic forward.** They worked (an X11 session composes by default), but a
  typo in any of them type-checked clean: `__getattr__` returns `Any`, so
  mypy accepts any attribute on `Session`. Each now has a real, written-out
  method with a real signature.

  Writing them out surfaced a separate inconsistency: `GUIBackend` declared
  no default for any of the six, so a caller on any backend but X11 —
  `NullBackend`, `AtspiBackend`, anything composed without X11 — got a bare
  `AttributeError` from the failed forward, not the `CapabilityUnsupported`
  every other operation raises for something the session cannot do.
  `GUIBackend` now carries the same `self.require(capability)`-gated stub
  these six share with the rest of the interface, so that inconsistency is
  gone too.

- **`Window.app_id` is now populated on GNOME too**, closing the gap left
  when X11 got the same fix in 0.5.0. The Shell extension's `ListWindows`
  gained a tenth field, `wm_class` — appended, not inserted, so an older
  extension and a newer Python still agree on the first nine — and
  `GnomeShellBackend._window` reads it when present, leaving `app_id` empty
  against an extension installed before this landed rather than breaking.
  Needs the extension reinstalled (`scripts/validate-gnome-extension.sh
  --install`); see `gnome-shell-extension/README.md`. Live-validated inside
  `scripts/headless-session.sh` on GNOME Shell 51.rc — see
  `docs/validation.md` — which is also what caught a real bug the extension
  change would otherwise have introduced: `GnomeShellBackend.geometry()`
  unpacked the D-Bus tuple at an exact width, which the new tenth field
  would have broken for every caller, not only ones asking for `app_id`.

- **`Session.wait_for_pointer_activation()`**, the read half of pointer
  access on Wayland — new `Capability.INPUT_CAPTURE` and the opt-in
  `inputcapture` backend (`connect(backend="inputcapture")`), over
  `org.freedesktop.portal.InputCapture` via python-libei's new
  `InputCaptureSession`. Deliberately not named `pointer_position()` and not
  folded into `Capability.POINTER_QUERY`: unlike X11's synchronous read, this
  can only ever answer at the moment the compositor decides to divert input
  here — which happens when the user's actual pointer physically crosses a
  screen edge the caller set up, and which **exclusively diverts every
  physical or logical device the compositor chose** away from the desktop
  until the answer is read and released. Folding that into the existing
  synchronous-query method under the same capability would have let a caller
  reasonably expecting X11's immediate answer hang indefinitely instead — the
  same "silently does something different than the name promises" failure
  this project's whole capability model exists to prevent. Returns `None` on
  timeout, matching every other `wait_for_*` method, rather than raising: a
  user simply not moving the pointer there in time is the ordinary outcome,
  not an error.

  The barrier placement is the one piece of business logic pyguitest owns
  rather than python-libei: barriers ring the bounding box of every zone
  the portal reports, exact for one zone or a simple rectangular layout,
  an approximation (not the true polygon boundary) for an L-shaped or
  otherwise non-rectangular multi-monitor arrangement — flagged in the
  backend's own docstring rather than assumed away.

  **First live run (2026-09-08) found a real bug within the first two
  attempts.** `set_pointer_barriers()` reports which barrier ids the
  compositor refused, via `failed_barriers` — and `wait_for_pointer_
  activation()` discarded that return value outright, so a caller left with
  no barrier actually standing would `Enable()` anyway and then wait out
  the full timeout for an activation that could never come, indistinguishable
  from "nobody moved the pointer there yet." Two live runs against a real
  GNOME session both timed out with nothing to say why. Now checked before
  `Enable()` is ever called: if every barrier was refused, this raises
  `PyGUITestError` immediately naming which ids failed, rather than waiting
  blind. A *partial* refusal still proceeds — some edges standing is still a
  real chance of activation, and only a total refusal means nothing could
  ever trigger. It was not the cause of the original timeouts, as it turned
  out — a third run raised nothing, confirming every barrier was genuinely
  accepted, not silently refused — but it is a real fix regardless, and
  worth keeping.

  **The actual cause, confirmed live in a fourth run:** the compositor
  itself never emits `Activated`. `gdbus monitor` on the session bus
  throughout a real attempt captured no signal traffic at all, ruling out
  both a delivery failure and a subscription bug on this side. Every piece
  this package owns checks out — geometry, sequencing, barrier acceptance,
  clean timeout handling — and the gap is Mutter's own crossing-detection
  logic on GNOME Shell 51.rc (a release candidate) not deciding a real
  barrier crossing occurred. Not fixable here; see `docs/validation.md`
  for the full run-by-run record, kept in case it recurs on a stable
  release or is worth reporting upstream.

### Changed

- **The documentation is now organised around using pyguitest rather than
  around how it was built.** Four independent external reviews landed on the
  same finding: the technical depth was there (they rated accuracy 9-9.5 out
  of 10) but a new reader met the rationale before the instructions, and had
  no task-shaped path at all. Nothing was deleted; what changed is what a
  reader meets first.

  New: `docs/getting-started.md` (five minutes to a working script, plus a
  "which API should I use?" table, the locator hierarchy, and what X11,
  Wayland and XWayland each change), `docs/recipes.md` (task-shaped answers,
  including waiting-instead-of-sleeping and an X11::GUITest cheat sheet), and
  `docs/troubleshooting.md` (symptom first, with the two live-measured
  XWayland caveats promoted out of `validation.md`'s tail where nobody
  debugging would have found them).

  Also new: `docs/ai-assistants.md`, a rules list for a coding assistant
  generating pyguitest code — written because the failure mode there is
  specific and repeatable (sleeps instead of waits, coordinates instead of
  elements, and invented method names, which `Session.__getattr__` means a
  type checker cannot catch).

  Moved: `design.md`, `structure.md`, `wayland-audit.md`, `upstream.md` and
  both ADRs now live under `docs/developers/`, with the references in the
  source docstrings and `pyproject.toml` updated to match. `api.md`,
  `install.md`, `input.md` and `validation.md` stay where they were — they
  are reference material, and two of them are linked from other repositories.

### Fixed

- **The screen size uinput sizes its device for no longer silently guesses
  1920x1080 on GNOME or KDE Wayland.** `_screen_size()` branched only on
  xrandr (X11/XWayland) and swaymsg/hyprctl (wlroots), so a default GNOME or
  KDE Wayland session matched nothing and took the historical fallback
  constant without saying so — every `move_mouse()` on any other resolution
  landed somewhere else on screen. GNOME is now asked through Mutter's own
  `DisplayConfig` (the same source `GnomeShellBackend.screens()` already
  used, now shared via a new `backends.displayconfig` module — no shell
  extension needed, since Mutter answers `GetCurrentState` to any session-bus
  client unprompted), and KDE through `kscreen-doctor -o`. A compositor's own
  answer is preferred over xrandr where both exist, since under fractional
  scaling XWayland's X root and the compositor's logical layout can round
  differently, and the compositor's own answer is the one already agreeing
  with `geometry()` and `screens()`.

- **X11 `type_text()` typed the wrong character for anything in keyboard
  group 2** — an AltGr-only symbol, on any layout that has one. It held
  Shift for any non-zero shift level, but level 2/3 is a different physical
  key (AltGr on most layouts), so a group-2 character came out as its
  group-1 neighbour instead, silently. It now holds whichever key the
  server assigns that role — `ISO_Level3_Shift` under XKB, falling back to
  the older `Mode_switch` — and raises `CapabilityUnsupported` for a
  character in a group this server has no switch key for at all, rather
  than typing the wrong one.

  Underneath that, a more foundational bug: **python-xlib's `Xlib.XK`
  module never actually resolved `"ISO_Level3_Shift"` by name**, on any
  server, because it auto-loads only the `miscellany` and `latin1` keysym
  groups at import time and that name lives in a separate `xkb` group
  nothing here ever loaded. Confirmed live (python-xlib 0.33):
  `press_key("ISO_Level3_Shift")` raised `ValueError: unknown key name`
  before this fix — which means `send_keys("&e")`-style explicit AltGr
  modifiers, documented as already working, had never actually reached a
  real server either. The `xkb` keysym group is now loaded once when
  python-xlib is imported, fixing both call paths from the same root.

- **Six operations only X11 serves — `pointer_position`,
  `is_button_pressed`, `is_key_pressed`, `set_window_title`, `lower_window`,
  `is_window_cursor` — were documented public API reachable only through
  `Session.__getattr__`'s dynamic forward.** They worked (an X11 session
  composes by default), but a typo in any of them, `gui.pointer_postion()`
  say, type-checked clean: `__getattr__` returns `Any`, so mypy accepts
  *any* attribute on `Session`. Each now has a real, written-out method with
  a real signature, closing the one part of that gap this package could
  close without hiding `__getattr__` from mypy entirely — the option that
  remains, and was deliberately not taken, since it would also break static
  checking on genuinely backend-specific extras like
  `PortalBackend.restore_token`, which have no uniform Session-level
  signature to give.

  Writing them out surfaced a real, separate inconsistency: `GUIBackend`
  declared no default for any of the six, so a caller on any backend but
  X11 — `NullBackend`, `AtspiBackend`, anything composed without X11 — got
  a bare `AttributeError` from the failed forward, not the
  `CapabilityUnsupported` every other operation raises for something the
  session cannot do. `GUIBackend` now carries the same
  `self.require(capability)`-gated stub these six methods share with the
  rest of the interface, so that inconsistency is gone too.

## [0.5.0] — 2026-09-06

### Added

- **`Window.app_id` is populated on X11**, from `WM_CLASS`. It was documented
  and empty there, so the one identity that does *not* drift was unavailable
  on the one backend where titles drift most — and `Window`'s own docstring
  points at `app_id` as what to match on when a title cannot be trusted.

  WM_CLASS is a pair, the instance name then the class, and the class is what
  this reports, because that is already what sway and Hyprland call an X11
  client's `app_id`. The same application is then named the same however it
  was listed. A window that sets no WM_CLASS at all — the property is optional
  in ICCCM — still reports `""`.

  `active_window()` now carries `app_id` and `pid` too. It returned a Window
  with only a title, so whether those fields were populated depended on which
  call the Window came from, with nothing saying so.

### Fixed

- **`button()` found nothing on a modern desktop**, and every other role
  lookup was one at-spi2 rename away from the same fate. at-spi2 renamed
  `ATSPI_ROLE_PUSH_BUTTON` to `ATSPI_ROLE_BUTTON`, keeping the integer (43)
  and the old symbol as an alias; `atspi_role_get_name` follows the new nick,
  so the *number* never moved and the *string* did. `Session.button` asks for
  `Role.PUSH_BUTTON` — `"push button"` — which at-spi2-core 2.61.1 does not
  emit for anything, and in fact no longer knows as a role name at all.

  Measured live against gnome-calculator on a private X server: thirty
  buttons in the tree, all publishing enum 43, and `gui.button("C")` raised
  `ElementNotFound` for every one of them while
  `gui.element(role="button", name="C")` found them. This is not a toolkit or
  application quirk — the string is produced by at-spi2 from the enum, so
  every application on a given version reports the same spelling whatever it
  was written in, and the breakage arrived with an at-spi2 upgrade rather
  than with any change here.

  Role lookups now match every spelling of a role rather than the one asked
  for (`roles.spellings`), symmetrically: a script asking for `"button"` has
  to match a desktop that says `"push button"` just as much as the reverse,
  since a test written on one machine is run on another. dogtail met this
  first and its own `button()` accepts both, noting they are "represented by
  the same integer". `Role`'s values are unchanged, so nothing written
  against them needs touching.

  Audited against every role name at-spi2 2.61.1 emits: `PUSH_BUTTON` was the
  only one of `Role`'s constants with no live counterpart.

## [0.4.0] — 2026-09-05

### Added

- **`double_click()`**, alongside `click()`. Whether a pair of clicks *is* a
  double-click is the toolkit's judgement -- GTK and Qt each measure the gap
  between the two presses against a threshold defaulting to 400ms -- so the
  four events go out back-to-back, skipping the `event_delay` pause that
  calling `click()` twice would take between them. At an `event_delay` of
  0.2s that pause alone puts exactly 400ms between the presses and delivers
  two single clicks: a test passing against a widget that never saw a
  double-click. A double-click is one user action and takes one
  `event_delay`, at the end, like every other action.

- **`element_at(x, y)` and `extents(element)`**, plus **`Element.pid`** — the
  coordinate half of the element API, under the new `ELEMENT_GEOMETRY`
  capability. `element_at` hit-tests a screen point against the accessible
  tree and descends to the deepest element that claims it; `extents` reads
  an element's screen rectangle, answering None where it has none rather
  than pretending to a rectangle. One capability covers both, unlike
  `WINDOW_GEOMETRY` and `WINDOW_AT_POINT`, because both are the same
  Component call and no toolkit answers one without the other.

  This is the question a *recorder* has to ask -- input arrives as a
  coordinate, and turning it into `gui.button("Save").click()` means asking
  what is under that point -- and until now the only way to ask it was
  `gi.repository.Atspi` directly, past this package. Both go to the
  Component interface rather than dogtail's `Node.extents`, which silently
  retries in *window* coordinates whenever the screen ones come back at the
  origin: a rescue for a Wayland client that hands any other caller a
  rectangle in a different coordinate space with nothing to say so.
  `ELEMENT_GEOMETRY` is withheld in a pure Wayland session for the same
  reason `WINDOW_GEOMETRY` already is.

  `Element.pid` completes it: an accessibility bus is scoped to the login
  session rather than to a display, so the tree on a machine running two of
  them carries both, and a pid is what tells an element of the application
  under the pointer from an identically-placed one somewhere else.

  Two rules in `element_at` were written by running it on a real desktop
  rather than reasoned. **Every answer must contain the point it was looked
  up at**: a toolkit reporting widgets in *window* coordinates -- which a
  native Wayland GTK4 client cannot avoid, never being told where it sits --
  otherwise answers points hundreds of pixels away with a real, named
  widget, and a terminal's "New Terminal" button at (0, 0, 34, 34) came
  back for a point at (49, 83). **The smallest surviving answer wins, not
  the first**: the accessible tree carries no stacking order and
  application order is arbitrary, and GNOME Shell publishes a full-screen
  `panel`, so first-wins returned that same panel for every point on the
  desktop whatever window was actually there.

- **FreeBSD and GhostBSD in the distribution table**, so `doctor` names `pkg`
  packages instead of falling back to bare component names. GhostBSD needs
  its own `_FAMILIES` entry rather than riding `ID_LIKE`: it sets
  `ID=ghostbsd` and carries no `ID_LIKE` line at all. Names were read off a
  live FreeBSD 15 catalogue, not guessed -- note that the `py312-` prefix
  tracks the ports tree's default Python, not the interpreter you run, and
  [docs/install.md](docs/install.md) says so.

### Fixed

- **`geometry()` returned the negation of a window's position on X11**, and
  with it `window_at()` was blind to every window not at the origin.
  `w.translate_coords(src, x, y)` sends `src_wid=src, dst_wid=w`, so calling
  it on the *handle* with the root as source asks where the root's origin
  sits in the window's coordinates -- `(-x, -y)`. It has to be called on the
  root with the handle as source.

  This survived because the test fake shared the backend's misreading, so a
  negated answer matched a negated expectation all the way to a green suite,
  and because a negation is invisible at `(0, 0)`, where the windows under
  test sat. It is also, in all likelihood, the real cause of what this
  backend recorded as a Mutter/XWayland placement quirk -- "geometry() can
  return a position wildly off from where the window is rendered, while
  move_window still moves it correctly". Negated coordinates are wildly off,
  only the read-back is affected, and it reproduces on a bare Xvfb with no
  compositor in sight: a second window at `(600, 400)` read back as
  `(-600, -400)`. That comment is gone.

- **`wait_for_process()` matched nothing on FreeBSD.** The `ps` fallback
  asked for `ps axo pid=,args=`, and FreeBSD's `ps` takes everything after
  `=` as the header for the *last* keyword in that argument -- so it
  returned a single pid column headed `,args=` and empty command lines.
  procps is the lenient one here; FreeBSD follows the documented BSD rule.
  Now two separate `-o` flags, which both implementations read alike.
  Confirmed on FreeBSD 15: 114 of 114 command lines were empty before, none
  after.

- **`wait_for_idle()` raised for a process that had already exited**,
  wherever `/proc` cannot be read -- FreeBSD without linprocfs, or a
  container with `hidepid=2`. `ps -p <gone>` exits *1* with no rows on
  procps and FreeBSD alike, and `_ps` folded that into the same `None` it
  used for "ps is unusable", so the "already exited counts as idle" contract
  in the method's own docstring never held on that path. An empty result is
  now disambiguated with `os.kill(pid, 0)`: genuinely gone reads as idle,
  while a live process whose CPU time could not be read still raises --
  deliberately not keyed on the exit status alone, since `ps` also prints no
  rows for arguments it rejects, and calling that "gone" would report a busy
  process as idle.

- **The `input` group advice named a group that need not exist.** `doctor`
  told any user with an unwritable `/dev/uinput` to join the `input` group
  and follow it with a udev rule. FreeBSD has `/dev/uinput` through cuse,
  owned `root:wheel` 0600, no `input` group, and no udev. The group step now
  appears only where the group does, and the environment note says what is
  actually true otherwise. Read off the machine rather than switched on the
  platform -- a minimal container has the same gap.

- **`connect(backend="x11", backend_options={"display_name": ":99"})` raised
  `TypeError`.** `X11Backend` has always accepted `display_name`, but the
  factory that builds it took no options, leaving `$DISPLAY` as the only way
  to choose a display -- which matters to anything driving a nested or
  virtual X server rather than the ambient one.

- **`mypy` crashed rather than degraded on a Python built without
  `sqlite3`.** Its incremental cache defaults to the sqlite backend and
  imports the module unconditionally to honour that, so type-checking the
  package was impossible on FreeBSD 15, whose `python3.11` port ships no
  `_sqlite3`. `sqlite_cache = false` in `pyproject.toml` costs nothing
  where the module is present -- the cache becomes one file per module
  instead of one database -- and is the difference between a contributor
  being able to run the gate there and not.

## [0.3.0] — 2026-09-05

### Changed

- **`scroll()` now means the same thing on every backend**, which took a
  change to two of them. It counts whole wheel detents and `dy > 0`
  scrolls up.

  Neither half was true before. `LibeiBackend` called `scroll_delta`,
  which takes logical *pixels*, so `gui.scroll(0, 3)` was three wheel
  notches on X11, xdotool, uinput and the portal, and three pixels on
  `eiinput`. And the direction split four/two: X11 clicks buttons 4/5 and
  uinput emits `REL_WHEEL`, both taking positive as up, while the portal
  and libei follow `wl_pointer`, where positive is down. A caller could
  not write one scroll that behaved the same way twice.

  The X11 reading won -- on numbers, and because this package is the
  successor to an X11 module. `eiinput` sends `scroll_discrete` (120
  units to the detent) and both it and `portal` negate `dy`. Horizontal
  is untouched: positive is right in both conventions, and flipping both
  axes would have introduced a second bug while fixing the first. The
  convention is now stated in `GUIBackend.scroll`, `Session.scroll` and
  [docs/input.md](docs/input.md).

  **This changes behaviour for existing callers of those two backends**:
  a `portal` or `eiinput` scroll now goes the other way, and an `eiinput`
  scroll moves 120x further per unit. Both were previously inconsistent
  with the majority rather than documented, so there is no correct code
  to migrate -- but code written against the old `eiinput` behaviour will
  need its magnitudes rescaled.

- The `eiinput` extra now requires `python-libei>=0.4.0`, up from `0.3.0`.
  Two things in that release matter here and neither can be worked around
  from this side: a negotiation that failed part-way used to leave the
  portal session `CreateSession` had made open — `negotiate()` raises
  rather than returning the object whose `close()` would end it, so a
  declined consent dialog stranded one session per attempt — and the
  `timeout` this backend passes now bounds every leg of a round trip
  rather than only the wait for the portal's reply, which is what
  `_PORTAL_TIMEOUT`'s docstring has claimed all along.

- A backend factory can now raise `BackendUnavailable` from construction,
  with the real reason, instead of swallowing it into a bare `None`. Six
  factories (atspi, gnomeshell, x11, portal, eiinput, portalcapture) used to
  catch their own construction failure and return `None`, which is right
  for automatic composition -- one member declining is not an error -- but
  wrong for `connect(backend=name)`: naming a backend is a request, and the
  caller got `select()`'s own generic "backend 'x' cannot drive this
  session" instead of whatever the backend actually said, e.g. why
  `eiinput` couldn't negotiate. The catch is now centralized in one place
  (`_auto_build`) that only automatic composition goes through; naming a
  backend lets its own exception propagate verbatim. A factory that simply
  cannot apply here at all -- wrong compositor, a library not importable --
  still returns `None` either way.
- `send_keys`'s grammar moved to a new `sendkeys.py` as `KeySender`, with
  no change to what the grammar does. It was one method holding three
  closures over four pieces of shared mutable state, scoring 26 on
  cyclomatic complexity -- the worst in the package, and the reason the
  new `C901` ceiling exists. `Session.send_keys` keeps the documentation,
  since that is where a caller looks for it; the 31 grammar tests pass
  unchanged, which is what makes the move safe to claim as behaviour-
  preserving. `examples/09_gui_spy.py` and
  `examples/_xtest_input_validate.py` were split the same way, each mode
  and each validated capability becoming its own function.

### Added

- `scripts/headless-session.sh` runs a command inside a private
  `gnome-shell --headless --virtual-monitor WxH` on its own session bus.
  Nothing appears on screen and a shell already running is untouched, so
  it works on a developer's desktop as well as on a bare CI runner -- and
  it makes the COMPOSITOR tier testable without a user for the first
  time. `./scripts/headless-session.sh ./scripts/validate-gnome-extension.sh`
  is green end to end: window move/resize composing over six rounds, a
  capture matching the window exactly, the `new`/`title`/`close` window
  events, and `window_at()` hit-testing, all unattended.

  Three things had to be closed to get there, each of which made a
  "headless" run quietly wrong rather than obviously broken. `DISPLAY` is
  unset for the command, because headless mode starts its own XWayland but
  exports its display to nothing -- leaving the outer value in place points
  every X11 tool at the developer's real X server. The Wayland socket and
  its `.lock` are removed on the way out, since a signalled shell leaves
  both behind and the next run cannot bind. And the script waits for the
  shell's *extensions* to load, not just for its bus name: those are about
  4.4 seconds apart here, and a connect in between fails with the same
  error an uninstalled extension gives.

- A `compositor` job in CI, running that validation inside the headless
  session so the COMPOSITOR tier stays working rather than having worked
  once. On `workflow_dispatch` and a nightly schedule, not on pushes:
  whether a GitHub runner can host `gnome-shell --headless` is untested,
  and an unproven job has no business failing someone's pull request. It
  fails loudly if the backend battery never ran, the same way the portal
  and ImageMagick jobs fail on a silent skip.

  Its first run settled the question it was built to answer: **a GitHub
  runner can host `gnome-shell --headless`**, with no GPU, software
  rendering and no logind session. The compositor came up, the extension
  loaded and exported its D-Bus object, `GnomeShellBackend` constructed
  with every window capability, and move, resize, restore and hit-testing
  all passed there.

- **Window capture on GNOME Shell <=50 was never cropped**, so it
  returned the window plus its invisible shadow margin: a 628x429 image
  for a 600x400 window, measured. The suspicion had been in
  `_captureLegacy`'s comments for months, unconfirmed and untestable --
  that path does not exist on Shell >=51, which is the only version this
  extension had ever run on. A CI runner on **Shell 46** finally executed
  it, and the margin turned out to match what Shell 51 reports for the
  same GTK4 window to the pixel: 28x29.

  Both paths crop now. `_captureModern` (Shell >=51) works from the
  texture; `_captureLegacy` does the same arithmetic in Cairo, painting
  the surface into a frame-sized one at a negative offset.

  `_captureModern`'s crop also moved off `buffer_rect` and onto the
  **actor**, which is what `paint_to_content()` painted and therefore what
  the texture's size derives from -- self-consistent by construction,
  where `buffer_rect` is an independent claim. On the machine the original
  was validated against the two are identical
  (`actor=628x429+646+344 buffer=628x429+646+344 texture=628x429`), so the
  result is unchanged: `crop=600x400+14+12`, exactly the frame.

  Both paths log those numbers now, through `printerr` -- `console.log`
  goes to the journal and never reached the log the CI job keeps, which is
  why the first attempt at this diagnostic printed nothing at all.

- `scripts/clipboard-reader.py` and a `--wayland-witness` flag on
  `_portal_clipboard_validate.py`: a **native Wayland client** that reads
  the clipboard, which is the witness that script never had. On GNOME its
  only outside reader is `xclip` through XWayland, so every clipboard
  result recorded so far is really "as seen from X11" -- and whether a
  Wayland app sees what the portal wrote was left unanswered.

  Opt-in, because it has to open a window: a Wayland client is offered the
  selection through `wl_data_device` only while it holds keyboard focus,
  so a windowless reader is handed nothing and would report an empty
  clipboard whether or not the write worked. It also retries rather than
  reading once, which is not defensive padding -- GNOME denies focus to a
  window whose process was spawned from a script, and measured, an
  unfocused reader hangs indefinitely where an empty clipboard errors
  immediately. Retrying means clicking the window part-way through works.

- `examples/_sync_under_load_validate.py`: what `sync()` is worth on a
  busy machine. The existing 2.2ms measurement was taken idle, which shows
  only the pleasant half -- that sync() is cheaper than the 0.3s sleep it
  replaced. The direction that justifies the feature is a sleep being too
  *short* under load, which is flakiness rather than waste, and nothing
  had measured it. This compares round-trip latency idle against every
  core saturated and reports how often the round trip beat that sleep.
  It measures a bare ping/pong, and says so: real use is inject-then-sync,
  where the PONG also waits for the queue, so every number is a lower
  bound.

  Its first run corrected the 2.2ms figure this package has been quoting.
  One sample is not a latency: over 50, the idle round trip runs a median
  of 11.6ms with a p95 of 43.8ms, so 2.2ms was the lucky end of the
  spread and the honest margin against the 0.3s sleep is ~26x rather than
  ~130x. It also failed to reproduce the case it was built for -- with
  every core saturated the round trip did not degrade at all (median
  6.8ms, nothing over 0.3s, nothing returning False), because the round
  trip is IPC latency rather than userspace CPU work and Mutter outranks
  the load. Loading the *compositor* is the lever that would test it. All
  recorded in docs/validation.md rather than left as a green tick.

- `scripts/probe-window.py`: one plain GTK4 window, held open until killed,
  for the window-control checks to point at.
  `validate-gnome-extension.sh` spawns it when nothing is open -- which is
  always the case in a headless session -- instead of exiting early with
  "open a window and re-run". It waits for a window with a real size, not
  merely a listed one: Mutter publishes a toplevel to `ListWindows` before
  the client's first configure round trip, so an unlucky first look gets a
  real window whose `frame_rect` is still 0x0, and the geometry battery
  then measures move and resize against a size that never existed.

- `Environment.input_transport`: what will actually inject input here,
  which is a different question from `preferred_input` and now the one
  `summary()` answers. See Fixed below.

- `examples/_portal_clipboard_validate.py`, the live check the portal
  clipboard shipped without. Its write half hands the portal no bytes --
  `SetSelection` declares ownership and a GLib loop on a daemon thread
  answers each `SelectionTransfer` -- so a fake connection cannot tell
  whether it works, and a failure reads as an *empty* clipboard to the
  whole desktop rather than as an error. The script settles it the only way
  it can be settled: a separate process pastes what was written. It also
  counts the transfers the portal actually asked for, runs the read
  direction first as a control so a failure can be attributed, and checks
  that the selection dies with the session as documented.

- `docs/upstream.md`: the two Wayland protocol gaps worth filing upstream,
  written as issue text rather than as notes --
  `ext-image-copy-capture-v1` in Mutter, and a foreign-toplevel geometry
  protocol that nobody implements. The second is the one number standing
  between an accessible tree and clicking what it finds.

- Clipboard on GNOME, at last: `PortalBackend` takes `clipboard=True` and
  then serves `Capability.CLIPBOARD` through
  `org.freedesktop.portal.Clipboard`. Mutter implements no
  wlr-data-control, so wl-clipboard cannot work there and GNOME has had no
  clipboard path at all -- `connect(backend="portal", backend_options={
  "clipboard": True})` is now one.

  `RequestClipboard` is issued between `SelectDevices` and `Start`, and
  that ordering is the whole constraint: the portal binds clipboard access
  to the session at `Start`, so requesting it afterwards is ignored and the
  session comes up without access, silently. It rides the RemoteDesktop
  session this backend already negotiates, so it costs no second consent
  dialog and no new dependency -- `portal.py` owns its own D-Bus
  negotiation and needed nothing from python-libei.

  Reading is a `SelectionRead` and a pipe. Writing has a *lifetime*, which
  is the part worth knowing before relying on it: `SetSelection` declares
  ownership and carries no content, and the portal then asks for the bytes
  once per paste via a `SelectionTransfer` signal. Something must be
  listening for as long as the selection is owned -- the same problem
  `wl-copy` and `xclip` solve by forking a daemon. This cannot fork, since
  the session belongs to this process, so it runs a GLib loop on a daemon
  thread with its own `MainContext` (not the default one, which a caller's
  own loop may own). The consequence: **the clipboard holds only while the
  Session does**, where the CLI backends leave a daemon behind that
  outlives them.

  `primary=True` raises rather than being served from the clipboard: the
  portal interface has no PRIMARY selection at all, and the two are
  independent by design, so answering one with the other would answer a
  different question than was asked.
- `Capability.INPUT_SYNC` and `Session.sync()`, the honest replacement for
  the `time.sleep()` every GUI script grows after injection. `eiinput` is
  the one backend that can offer it: libei has a real round trip
  (`ei_new_ping()`, answered by a `PONG`), and the reply cannot be sent
  before EIS has read past everything queued ahead of the ping -- so
  receiving it proves the compositor *consumed* the events rather than
  merely that the socket accepted them.

  Scoped deliberately. It proves delivery to the compositor and says
  nothing about whether the application processed or repainted them;
  `wait_until` on the state you care about is what answers that, and
  nothing in this stack reports a repaint at all. Returns True on
  confirmation and False on timeout like the rest of the wait family, and
  raises where no backend can round trip rather than returning a
  meaningless False. Needs libei 1.4+, probed by building a Ping rather
  than by reading a version, since the binding resolves the symbol lazily
  and an older library raises rather than reporting anything -- the
  capability is withheld there instead of faked.
- `Capability.SCREEN_INFO` on GNOME, via `GnomeShellBackend.screens()` --
  the last failing tier-2 line, and the only capability gap that was ever
  just a matter of not asking. Mutter's own
  `org.gnome.Mutter.DisplayConfig.GetCurrentState` answers any session-bus
  client with the full monitor, mode and scale list and raises no prompt;
  nothing needed to be installed or negotiated. It is also the only source
  in this package that reports a real *scale* -- X11 has no notion of one,
  so an XWayland session's outputs come back at 1.0 however the desktop is
  actually configured.

  Logical monitors, not physical ones, and the size is derived rather than
  read: `GetCurrentState` reports the panel's pixel mode and the logical
  monitor's scale and transform separately, so the logical size is the mode
  divided by the scale (under logical layout mode) with the axes swapped on
  a 90/270-degree rotation. That is what keeps `screens()` in the same
  coordinate space as `geometry()` and `window_at()` -- verified live, where
  a maximized window sat at `(0, 32, 1920, 1048)` against a 1920x1080
  screen. Reporting the raw mode instead would have put the two in
  different coordinate systems on exactly the fractional-scale desktops
  where nobody would notice by eye. A mirrored pair is one `Screen`; a
  disabled output is none, matching `NiriBackend.screens()`.

  One limitation worth knowing: this rides on `GnomeShellBackend`, which
  will not construct without the `pyguitest-window-control` extension, so a
  GNOME session without it gets no `screens()` either -- an artifact of
  where the method lives rather than of what Mutter allows.
- `primary=True` on `get_clipboard()`/`set_clipboard()`, reaching the
  X11/Wayland PRIMARY selection -- what a middle-click paste reads --
  independently of the clipboard proper. `Session.assert_clipboard(expected,
  primary=False)` checks either one for an exact match, raising the new
  `ClipboardMismatch`. Every existing `CLIPBOARD_TOOLS` member (wl-copy,
  xclip, xsel) already speaks PRIMARY as a second named selection rather
  than a separate command, so this is one argument on the existing backend
  rather than a new one.
- `Session.assert_accessible()`, `assert_no_missing_accessible_names()` and
  `assert_no_duplicate_accessible_names()`, raising the new
  `AccessibilityViolation`. The same defect shows up twice over: a control
  with no accessible name is read out by a screen reader as just "button",
  and cannot be found by `gui.button("Save")` either -- so it is worth
  asserting in an ordinary GUI test rather than only in an audit. Duplicates
  matter for the same reason: two buttons both called "Delete" mean whichever
  the locator returns first is a coin toss, and a test written against it
  fails the day the order changes.

  Which roles are *required* to carry a name is the whole design, and it is
  one visible constant, `NAMED_ROLES`, overridable per call with `roles=`.
  The line is drawn at "act on it by name": pressable controls, text entries,
  choices, tabs and sliders. Content roles (label, heading, paragraph, table
  cell, list item) carry their text as content rather than as a name;
  structural ones (panel, viewport, separator, toolbar) are furniture; images
  and icons are frequently decorative. Only visible elements are considered.
  All of that errs toward quiet on purpose -- an assertion nobody can switch
  on catches nothing, and a hidden dialog's worth of unnamed widgets would
  bury the findings that matter.
- `Session.refresh_window(window)` and `Session.is_window_open(window)`, plus
  equality and hashing on `Window`. A `Window` is a snapshot: its title was
  true when it was taken and the handle beneath it may since have gone, and
  both bite in practice — a live run had `geometry()` fail with "no window
  with id 106" for a window the list had just returned, and an editor that
  renamed itself the moment it had content left a captured `Window`
  describing nothing. `refresh_window` exchanges a stale one for the current
  one, or `None` if it has closed. Equality is by handle *and* backend
  identity, never by title (two windows can share a title, and a title can
  change while the window stays put) and never across backends (two members
  of one composite can both hand out small integer handles, and `106 == 106`
  across them would be a confident false match). `wait_window_close` now
  uses `is_window_open` rather than its own private copy of the same idiom.
  What none of this addresses is `windows()` and the accessibility tree
  disagreeing about *membership* — that needs a way to relate the two
  sources, not a way to compare windows within one, and is left alone.
- `doctor` warns when KDE's GTK applications cannot publish elements, and
  `debug` reports the setting behind it on every desktop
  (`toolkit_accessibility()` in `session.py`). GTK loads its AT-SPI bridge
  only when `org.gnome.desktop.interface toolkit-accessibility` is true;
  with it off on KDE, element queries come back empty and *nothing* else
  reports a problem — packages present, `can_use_atspi` true, dogtail
  connecting happily. Scoped to KWin on purpose: measured the same day, a
  GNOME session had the setting off with AT-SPI working perfectly, so "off"
  alone is not evidence of a fault and a hint that fired on it would be
  wrong on GNOME. The probe is a function rather than an `Environment`
  field because reading the value means importing PyGObject, and `detect()`
  deliberately imports nothing — it uses `find_spec` throughout, so a plain
  `connect()` still pulls in no GNOME stack it was not already using.
- `Capability.WINDOW_EVENTS` on KDE, via a new `KWinEventsBackend`. Closes
  the one real capability gap KDE had left: `kdotool` has no
  event-subscription mechanism of its own (checked against `kdotool
  --help` directly — purely query/action, unlike `xdotool behave`), so
  `wait_for_window`/`window_events` had no path there at all. An ad hoc
  KWin script (`_kwin_window_events.js`, shipped as package data, loaded
  via `org.kde.kwin.Scripting.loadScript()`/`Script.run()` at
  construction — no install-and-enable step, unlike the GNOME Shell
  extension this complements) calls back into a small D-Bus service this
  backend hosts itself, inverting the GNOME extension's architecture: KWin
  scripting has no documented way to register a new D-Bus interface or
  emit its own signal, only to call an existing one (`callDBus`), so the
  script is the client here rather than the server. Composed alongside
  `KdotoolBackend` rather than merged into it, the same way
  capture/clipboard/imagesearch already sit next to it. Live-validated end
  to end on KDE Plasma 6/KWin — mechanism-level
  (`scripts/validate-kwin-events.sh`) and through the real backend
  (`examples/_kwin_events_validate.py`) — see `docs/validation.md`.

### Fixed

- **A clipboard read could fail with an `AttributeError`** from inside a
  D-Bus helper. Found the first time the new validation script ran
  against a real desktop (2026-09-04): `SelectionRead` answered with an
  ordinary `(h)` reply and **no file descriptor list**, so the code read
  `.get` off `None`. It now raises a typed error saying what happened,
  and saying that the condition is usually transient -- a selection
  changing hands answers this way while the hand-over is in flight, so
  the right response is to retry, not to conclude the clipboard is empty.

  Reading also tries several MIME spellings in turn now
  (`text/plain;charset=utf-8`, `text/plain`, `UTF8_STRING`, `STRING`).
  That went in on the theory that the failure was a type mismatch, since
  `xclip` advertises only `TARGETS` and `UTF8_STRING` -- and a later run
  disproved it by reporting that `text/plain;charset=utf-8` answers on
  the first try. Mutter maps X11 atoms onto MIME types, as it should. The
  list is kept as a defensive measure for other portal implementations,
  costing nothing when the first type answers, and its docstring says
  plainly that no spelling below the first is known to be needed.

  The same run proved the half that was actually in doubt: a separate
  process pasted back exactly what `set_clipboard()` wrote, with
  `SelectionTransfer` firing five times to produce it.

- **The same read could also return `None` instead of text**, which
  reached the caller as `'NoneType' object has no attribute 'decode'`.
  Found on the next run, once the fix above stopped hiding it: the
  descriptor the portal hands back can be **non-blocking**, and
  `BufferedReader.read()` answers None rather than bytes when a
  non-blocking read has nothing ready yet -- so `os.fdopen(fd).read()`
  only ever worked because the owner had usually already written. Reading
  now waits on the descriptor and drains it to EOF, bounded at five
  seconds: the writer is another application reached through the portal,
  and a clipboard read that blocks forever inside a test run is the worst
  of the available failures.

- **`PortalBackend.set_clipboard`'s documented lifetime was wrong.** It
  said a script that sets the clipboard and exits "leaves nothing
  behind". Measured: after `close()` the content was still pasteable, and
  no transfer fired to produce it -- something downstream had cached the
  bytes, which on GNOME is Mutter's XWayland selection bridge. What the
  session can honestly promise is that it stops *serving*; what a given
  application sees afterwards is not ours to claim. Corrected there, in
  `backends/clipboard.py`, and in the `doctor` hint.

- **Root-caused: why a Chromium or Electron window has no elements.** VS
  Code, Chrome, Slack and the rest publish *nothing* to AT-SPI -- no
  application node, so not an empty tree but no tree -- while
  `org.a11y.Status.IsEnabled` is false, which is the normal state of a
  desktop with no screen reader. `windows()` lists the window regardless,
  because that comes from the compositor.

  This had been recorded since 2026-08-31 as "the two AT-SPI traversal
  paths disagree for Chromium/Electron clients", which was wrong: a
  read-only probe of a session with Chrome and VS Code both open found
  neither application in the tree at all, so there were no frames to
  disagree about. Corrected in docs/validation.md.

  `session.assistive_technology_enabled()` reports the property and
  `pyguitest debug` prints it on a `chromium a11y` line -- an empty
  element tree for an application that is plainly running is otherwise
  indistinguishable from a bug in this package. Deliberately not a
  `doctor` hint: false is the ordinary answer nearly everywhere, so it
  would fire on almost every machine. docs/install.md carries the two
  ways round it, of which `--force-renderer-accessibility` on the
  application's own command line is the better one for a test that
  launches it.

- **`connect()` could abort the process** -- SIGABRT, core dumped, no
  exception -- on any session with no reachable accessibility bus.
  libatspi answers an unreachable bus with `g_error()`, which is
  `abort()`, and `import dogtail.tree` reaches that path on the way in:
  the module builds its `root` from `pyatspi.Registry.getDesktop(0)` at
  import time. No `try`/`except` around the import can help. `atspi.py`
  now asks `gdbus` whether `org.a11y.Bus` answers *before* importing
  anything, and declines the backend with a typed `BackendUnavailable`
  naming the bus if it does not. A subprocess rather than Gio in-process
  for the same reason `session.toolkit_accessibility` shells out:
  importing Gio caches the session bus for the life of the process. Found
  in a headless GNOME session, but reachable in any container or CI
  runner.

  `pyguitest debug` now reports the same answer on an `a11y bus` line --
  the one AT-SPI fact that could not previously appear in a bug report,
  because asking for it ended the process. `has_atspi` beside it says the
  *library* is installed, which is a different claim.

- `ExternalTool.version()` printed a failed run's stderr as the tool's
  version. Seen in a real `pyguitest debug` on a Wayland session, where
  xclip's version column read `xclip: Error: Can't open display: (null)`.
  stderr is still read when stdout is empty -- several of these tools
  report their version there -- but only when the command actually
  succeeded.

- `Environment.summary()` reported `input none available` on a machine
  injecting input perfectly well, while the `mechanisms` line two rows
  below it said `uinput`. `preferred_input` ranks *tools*, and answers
  None on a session served by in-process uinput; the summary line was
  asking it the wrong question. The new `input_transport` answers the
  right one, mirroring `backends._input_factory`'s own order -- keymap-safe
  tools, then in-process uinput, then keymap-unsafe tools, with libei last
  and marked opt-in, since automatic composition never selects it.

- `pyguitest debug` never reported the clipboard tools. `_debug_data`
  asked about four of the five groups in `tools.py`, so a pasted bug
  report about the clipboard said nothing about wl-copy, xclip or xsel --
  while `environment.clipboard_tools`, a few lines above in the same
  output, listed them.

- `pyguitest doctor` was silent on a session with no clipboard path at
  all. `Environment.can_use_clipboard` existed and nothing consulted it.
  It now yields a hint, and the advice differs by desktop, because on
  GNOME there is nothing to install: Mutter implements no
  wlr-data-control, so the hint points at
  `connect(backend="portal", backend_options={"clipboard": True})`
  instead of naming a package that would run, exit 0, and copy nothing.

- Session classification now trusts `WAYLAND_DISPLAY`/`DISPLAY` over a
  possibly-stale `XDG_SESSION_TYPE`, not the other way around. Found live
  on a machine offering several session types at login (Plasma X11,
  Plasma Wayland, GNOME): logind reported `XDG_SESSION_TYPE=wayland` for
  a session the user had explicitly chosen as `plasmax11`
  (`DESKTOP_SESSION=plasmax11`), with `DISPLAY=:0` set and
  `WAYLAND_DISPLAY` entirely absent -- no Wayland socket to connect to at
  all. `_classify()` checked the declared type before ever looking at
  `DISPLAY`, so this reported `SessionType.WAYLAND` on a real X11
  session, `X11Backend` never joined the composite, and the eight
  tier-3/tier-6 capabilities only it serves
  (`SCREEN_INFO`, `WINDOW_CAPTURE`, `WINDOW_PID`, `INPUT_STATE_QUERY`,
  `POINTER_QUERY`, `WINDOW_CURSOR_QUERY`, `WINDOW_LOWER`,
  `WINDOW_TITLE_SET`) all read `[ no]` on `01_what_can_i_do.py`, not
  because anything was missing but because a backend that would have
  connected fine was never tried. The declared type is now only a
  fallback for when neither environment variable is set at all.
- `Window` identity is scoped to the composite rather than to one member,
  so a window watched through `WINDOW_EVENTS` compares equal to the same
  window listed through `WINDOW_LIST` when the two come from different
  members. KDE is the first desktop where they do -- `kdotool` lists and
  the new `KWinEventsBackend` watches, both speaking the same KWin UUIDs
  -- and `Window.__eq__` compared backend *identity*, so the two were
  unequal. `Session.is_window_open()` answered False about an open window,
  `refresh_window()` answered None, and `wait_window_close()` returned
  True in 0.00s having consumed no events at all, because it
  short-circuits on `is_window_open` before ever reaching the event loop:
  a test waiting for a dialog to close sailed straight past it. In the
  other direction -- a window from `windows()` -- the close event never
  matched, so the call waited out its whole timeout and got the right
  answer only from the fallback, or hung indefinitely with `timeout=None`.

  `CompositeBackend.__init__` now gives every member one shared identity
  scope, and `Window.__eq__`/`__hash__` compare within it. The tradeoff is
  the case the strict rule was aimed at, and it is worth stating: two
  members of one composite handing out unrelated handles from overlapping
  value spaces can now false-match on `106 == 106`. That is confined to
  members the caller composed deliberately; between unrelated backends,
  and for a backend used on its own, the strict rule is unchanged.

- `PortalBackend` never ended its portal session. There was no `close()` at
  all, so the base class's no-op hook ran and the session stayed live in
  xdg-desktop-portal as a standing input grant -- a session outlives the
  object that negotiated it, living on until `Session.Close()` or until the
  D-Bus connection drops, and that connection is GLib's *shared*
  session-bus singleton, which does not drop when a backend is discarded.
  A process that builds backends repeatedly accumulated one live grant per
  backend. `close()` now ends it (and so does `Session.close()` and the
  context-manager form, which already called through to the backend), a
  session that was *injected* rather than negotiated is left alone since it
  belongs to whoever passed it in, and injecting through a closed session
  raises instead of being sent at a session the portal has dropped.
  Verified over a real bus in `tests/test_portal_dbusmock.py`, not only
  against the stand-in connection: a cleanup path that swallows everything
  is exactly the kind that can look right in Python and put nothing on the
  wire.

- A `PortalBackend` whose negotiation failed after `CreateSession` -- a
  declined `SelectDevices` or `Start`, a request the portal never answered,
  or a Ctrl-C while the consent dialog was up -- left that session behind
  too, and this time nothing could ever close it: `__init__` raises rather
  than returning the object whose `close()` would. `_negotiate_session` now
  closes it on the way out, `KeyboardInterrupt` included, since `Start`
  blocks on a user and Ctrl-C during that wait strands an approved session
  exactly as a decline does. `libei.portal` (used by the `eiinput` backend)
  had the same gap, fixed upstream in python-libei.

- Tier-6 operations are reachable through a composite again -- which is to
  say, reachable at all on a real desktop. `CompositeBackend` routes each
  call to the member that declares the capability, and the five capabilities
  only `X11Backend` serves (`POINTER_QUERY`, `INPUT_STATE_QUERY`,
  `WINDOW_TITLE_SET`, `WINDOW_LOWER`, `WINDOW_CURSOR_QUERY`) were missing
  from that table, with no `__getattr__` to fall through to. So
  `gui.supports(Capability.POINTER_QUERY)` answered `True` -- a member
  really does provide it -- and `gui.pointer_position()` then raised
  `AttributeError`. Since `connect()` composes on every real session, a
  bare `X11Backend` was the only place these ever worked; `examples/
  07_keys_and_pointer.py` and `examples/09_gui_spy.py` both check
  `supports()` and then call straight into the gap. `Session.glide()` and
  `drag()` hit it too, by way of `_origin`, and reported "POINTER_QUERY is
  unavailable" on a session whose own `supports()` had just said otherwise.
- `type_text()` on the `portal` and `eiinput` backends sends Enter for a
  newline, as X11 and uinput already did. Both resolved `"\n"` as an
  ordinary character and both got a real, wrong answer rather than an
  error: `portal.py` produced `0x01000000 | 10`, the Unicode keysym form
  of U+000A, which names no key on any keymap; and `xkb.py`'s
  `keysym_for_char` inherited `xkb_utf32_to_keysym`'s answer of
  `XKB_KEY_Linefeed`, which *is* on the US keymap (evdev 101,
  `KEY_LINEFEED`) and so resolved happily to a key no physical keyboard
  has. `type_text("name\n")` -- filling a field and submitting it, about
  as ordinary as this API gets -- therefore typed the name and then did
  nothing. The other control characters were already right in both places
  and are now asserted so they stay that way.
- `resize_window()` works on niri's `niri msg` fallback transport. niri's
  `SizeChange` is an externally tagged enum over the socket
  (`{"SetFixed": 800}`) and `NiriCLI.action` stringified every argument
  into a long option, emitting `--change "{'SetFixed': 800}"` -- an
  argument no CLI parses. The CLI takes the change positionally in its own
  spelling (`set-window-width --id 7 800`), which is what is sent now; an
  enum variant this does not know is refused rather than stringified. Like
  the rest of that transport, still unexercised against a live niri.
- A wlroots-only input tool is no longer offered to a session that merely
  has an X display. `allow_wlroots_only` was `compositor is WLROOTS or
  x11`, so `wtype` survived discovery on a plain X11 session with no
  Wayland compositor at all, and on GNOME/KDE XWayland -- and being
  keymap-safe it outranked `xdotool`, so a session `xdotool` would have
  driven correctly got a backend that fails on every call. wtype needs
  `zwp_virtual_keyboard_manager_v1`; an X server is not a substitute. A
  wlroots session with XWayland is unaffected, its compositor being
  `WLROOTS` either way. Fixed in both places that make the call:
  `_input_factory`, which picks the backend, and `detect()`, whose
  `input_tools` feeds `preferred_input` and `doctor`.
- `KWinEventsBackend.window_events()` would have hung on every call that
  found nothing queued, ignoring `timeout` entirely -- caught before it
  ever ran against a live KWin, by the unit tests written alongside it. An
  early draft pumped `GLib.MainContext.default().iteration(True)` in a
  plain loop; with nothing else scheduled on the context (which is exactly
  the state a `connect=False` test backend is in, deliberately, so those
  tests could exercise the event queue with no real KWin at all),
  `iteration(True)` blocks for a source that will never fire. Fixed by
  mirroring `GnomeShellBackend.window_events()`'s proven `GLib.MainLoop` +
  `timeout_add` + wake-on-event shape instead.
- The GNOME Shell extension's window capture no longer breaks on Mutter 51,
  which removed `Meta.WindowActor.get_image` with no drop-in replacement --
  the id-0 capability probe correctly reported `WINDOW_CAPTURE` unsupported
  rather than failing silently, but that meant no capture at all on Shell
  >=51. `pyguitest-window-control` now uses `paint_to_content()` +
  `Shell.Screenshot.composite_to_stream()` on those shells, a version fork
  alongside the unchanged `get_image` path for Shell <=50. The first live
  run against the new path found a second bug: the composited image was
  the actor's whole allocation, shadow margin included (+50px on both
  axes versus the window's real size), not just the visible frame -- fixed
  by cropping against `get_frame_rect()`. Both the API pair and the crop
  are now live-validated on a GNOME Shell 51.beta session with
  `scripts/validate-gnome-extension.sh`'s new capture check (a captured
  921x1035 window now comes back as an exact 921x1035 PNG).

## [0.2.0] — 2026-09-01

### Added

- `Session.glide()` and `Session.drag()`: pointer motion emitted as a
  stream of events on a wall-clock schedule, rather than the single-event
  teleport `move_mouse()` has always been. A teleport is enough to click
  with and wrong for everything that watches the pointer on its way —
  drag-and-drop arms on the press in both GTK and Qt and only begins once
  later motion crosses a threshold, so press-teleport-release is a click at
  the destination and not a drag; hover reveals and tooltips need
  enter/leave crossings, which a teleport *through* a widget never
  generates; kinetic scrolling and gesture recognisers derive velocity from
  event timestamps; hot corners fire on approach. `duration` and `rate`
  (default 120 Hz) give the event count between them, `via` routes the path
  through waypoints, and `ease` reshapes progress but is off by default
  because constant velocity is what a flick test wants. Randomised
  natural-looking jitter is deliberately not offered: it is a bot-detection
  evasion technique, nothing this side of the compositor looks for it, and
  a path that varies run to run buys a test suite only flakiness. Since
  `POINTER_QUERY` is tier NO_PATH everywhere but X11, `Session` now
  remembers where it last sent the pointer to interpolate from, falling
  back to a live read where one exists and raising — rather than assuming
  `(0, 0)` — where neither is available. See `docs/input.md`.
- `examples/09_gui_spy.py` gained three ways to inspect a point beyond a
  bare `X Y`: `--find IMG.png` locates a control by picture (reusing
  example 08's `IMAGE_LOCATE`) and inspects its centre, so a script can be
  written against `role=`/`name=` even where AT-SPI cannot see a control's
  location on its own; `--tree` lists every accessible element containing
  the point instead of collapsing to the single smallest-area match,
  for when two controls overlap and that heuristic picks the wrong one;
  and `--json` gives one line of machine-readable output instead of the
  formatted report, with `--watch --json` streaming one JSON object per
  click as valid JSONL. The formatted report also gained an `ancestors`
  breadcrumb — the element's containing chain up to the window — for
  when the matched element itself has no name to match on but a parent
  does.
- `examples/_eiinput_validate.py`: a live-validation script for
  `LibeiBackend` (`eiinput`), forced rather than composited, pairing it
  with a separately forced `windows` session for window discovery since
  `eiinput` is input-only. Live-validated on KDE/KWin — see
  `docs/validation.md`. `eiinput` had previously only been run against
  GNOME Shell; this confirms KDE's `xdg-desktop-portal-kde` negotiates the
  same `RemoteDesktop`+libei path.
- `Capability.CLIPBOARD`: read and write the clipboard's text content,
  via `Session.get_clipboard()`/`set_clipboard()`. New `ToolClipboardBackend`
  adapts whichever clipboard tool is installed — `wl-copy`/`wl-paste` on
  wlroots compositors and, confirmed live, KWin too (not a wlroots
  compositor, but implements the same `wlr-data-control-unstable-v1`
  protocol); `xclip`/`xsel` on X11. No member yet on GNOME/Mutter, which
  implements neither that protocol nor a portal path this package can
  reach without a `RemoteDesktop` session — closing that gap needs the
  Shell extension this package already carries for other Mutter-shaped
  gaps, not a new CLI adapter, and is left for later rather than shipped
  half-working. `tools.ExternalTool` gained two fields for this:
  `also_needs` (wl-clipboard is two binaries, not one) and
  `mutter_incompatible` (distinct from `wlroots_only` — KWin needs the
  former, not the latter). `examples/_clipboard_validate.py`: a
  live-validation script, live-validated on KDE/KWin — see
  `docs/validation.md`.
- `examples/_cursor_validate.py`: a live-validation script for
  `X11Backend.is_window_cursor()` (`WINDOW_CURSOR_QUERY`, the fifth
  tier-6 capability, previously only exercised against a fake Xlib).
  Live-validated on KDE/KWin (forced under XWayland) — see
  `docs/validation.md`. The protocol call itself works cleanly, but the
  run surfaced a real practical limitation rather than a bug: on a themed
  (Xcursor) desktop — the default on essentially every modern one —
  `is_window_cursor()` reads `False` regardless of shape queried or what
  is actually on screen, because it compares against the classic X core
  cursor font rather than the theme in use. Documented rather than
  "fixed": matching X11::GUITest's original `IsWindowCursor` contract is
  the point of this backend, so this is an inherent limitation of that
  contract on a modern desktop, not a regression to correct.
- `examples/01_what_can_i_do.py` now follows its capability table with
  install advice for whatever is missing, via `hints.advice()` — the same
  call `pyguitest doctor` already made, now demonstrated in the example
  that says "start here" rather than left for the reader to discover on
  their own. `hints.hints_for()`/`hints.advice()` gained an optional
  `capabilities=` parameter, which enables one new hint: on GNOME/Mutter, a
  missing `WINDOW_PLACEMENT` — never provided by AT-SPI there, since Mutter
  implements no foreign-toplevel protocol for it to read placement from —
  means the `pyguitest-window-control` Shell extension isn't installed or
  enabled, and `doctor`/the example now say so, pointing at
  `gnome-shell-extension/README.md` and `gnome-extensions enable`.
  Detecting this needs a real D-Bus call, which `session.py`'s `detect()`
  deliberately never makes (see its module docstring), so the signal
  instead comes from the capability set a live `connect()` already
  assembled — passed through by `pyguitest.__main__` and the example,
  rather than adding a second, redundant probe.
- A `doctor` hint for the `x11` extra: on an X11 or XWayland session with
  no python-xlib installed, `X11Backend` — the only backend serving the
  tier-6 query capabilities at all — never joins the composite, and
  nothing said so. XWayland counts here, so a mostly-native Wayland
  session still gets the advice; a pure Wayland session with no X11
  connection does not, since those capabilities stay unreachable there no
  matter what is installed.
- `docs/validation.md` records a live run of the tier-6 query capabilities
  under XWayland on GNOME Shell 51.beta. `POINTER_QUERY` and
  `INPUT_STATE_QUERY` both work, but only for X's world — accurate over an
  X surface or while an X client holds focus, and silently stale (the last
  position, an idle modifier) elsewhere, with no error either way. The same
  run drove `UinputBackend` live on GNOME and read the commanded move back
  off a real X client 1px out from rounding, so it is no longer listed as
  never run live. The two places that consume a pointer readback now say so:
  `glide()`'s origin falls back to one, and starts from the wrong place
  rather than raising if it is stale, so prefer an explicit `start` under
  XWayland; and `examples/09_gui_spy.py`'s `--here` is exact over an X11
  client and quietly wrong elsewhere, which had been documented there as an
  unvalidated suspicion and is now measured.
- `docs/validation.md` records the first live run of XTest input injection
  (`X11Backend`'s input half), the last major path in the X11::GUITest
  lineage with no live evidence. A purpose-built probe scored 2 of 21
  checks; the cause was the probe, not XTest -- it set X-level input focus,
  and Mutter delivers injected XTest events by *compositor*-level focus
  instead, which no plain X11 client (this probe, `wmctrl`, `xdotool
  windowactivate`) can set. The run still landed real evidence by accident:
  every event sent arrived, in order, in the terminal that already held
  focus -- a native Wayland client, confirming XTest injection is not
  filtered by client type at delivery on Mutter, only that `X11Backend` has
  no way to aim it at a chosen Wayland window. The existing "XWayland:
  reaches X11 clients only" documentation is unchanged, since it states
  the correct practical limit (X11Backend cannot target such a window)
  rather than the delivery mechanism this run actually measured.
  `examples/_xtest_input_validate.py` -- the probe -- is kept and its
  docstring now says why it fails on Mutter rather than what it was
  written to expect.
- `pyguitest inspect` (plus `--json` and `--window TITLE_REGEX`): the
  accessible tree of every open window, grouped by application, as an
  indented tree or machine-readable data. The tool for seeing what
  `gui.button(...)` or `gui.element(role=..., name=...)` actually has to
  match against without writing a script first — `doctor` answers "what
  can this desktop do" and `debug` answers "what does this machine look
  like", and neither could answer "what is actually in front of me".
  `src/pyguitest/inspect.py` holds `tree_data`/`format_tree` as a pair,
  the same single-source-of-truth split `debug` already uses so the two
  output formats cannot disagree; it is a module rather than CLI-local
  code so the failure bundle below can call `tree_data` directly. It
  reaches windows the way the AT-SPI backend's own `windows()` does —
  `elements(role=...)` for each of `Role.WINDOW_ROLES`, then each match's
  parent is the owning application — rather than through `Window.handle`,
  which is documented backend-private.
- A real locator language on `Session.elements()`/`element()`, which
  previously filtered on `role`/`name` alone: `enabled`, `visible` and
  `description` filters, `name`/`description` accepting a compiled regex
  as well as an exact string (the same `.search()` convention
  `find_window` already used for titles), and `predicate`, an arbitrary
  `Element -> bool`. `predicate` is the escape hatch that makes a
  dedicated relation syntax unnecessary for now: `Element.parent`,
  `.children` and `.is_ancestor_of` already exist, so an
  ancestor/descendant query is `elements(predicate=lambda e:
  label.is_ancestor_of(e))` today. Implemented as a single closure passed
  to dogtail's `findChildren`, which already accepts a plain function as
  readily as its own `GenericPredicate` — so this replaced the old
  predicate construction rather than adding a second code path. Also
  `Session.window_element(title)`, returning the `Element` for a window
  rather than the `Window` handle `find_window` gives, so a search can be
  scoped to one window through the existing `within=`.
- `capture_on_failure` now captures a failure bundle rather than a lone
  screenshot: the accessibility tree, the active window and the focused
  element land beside it, each attached to the exception under its own
  name (`accessibility_tree`, `active_window`, `focused_element`) as a
  file path, or `None` plus `<name>_error` when it could not be taken.
  Each artifact is attempted independently, so one unsupported mechanism
  no longer costs the others — confirmed live on a GNOME Wayland session
  with no capture backend, which produced a full tree/window/focus bundle
  while the screenshot alone failed. The files share the screenshot's
  stem, timestamp and pid rather than moving into a subdirectory, so the
  existing `.screenshot` path contract is unchanged.
- `Session.wait_for_file()`, `wait_for_process()` and `wait_for_idle()`,
  completing the "synchronise against observable state, not against
  time" family that `wait_until`/`wait_for_window`/`wait_for_element`
  already formed. `wait_for_process` matches a regex against a process's
  full `/proc/<pid>/cmdline`, not `comm`, which Linux truncates at 15
  characters and which would therefore silently fail to match most real
  application names. `wait_for_idle` means *CPU*-idle — sampled from
  `/proc/<pid>/stat`'s utime+stime across consecutive polls — and its
  docstring says so plainly, because the "wait until the UI stops
  changing" reading it invites cannot be honoured: no backend here has an
  AT-SPI event stream to watch for that, and inventing one is a
  subsystem, not a convenience method.
- Focus as a first-class concept: `Session.focused()`, `assert_focused()`
  (taking the same filter set as `elements()`), `press_tab()` and
  `assert_tab_order()`, plus a new `FocusMismatch` error for the case the
  existing `*NotFound` errors do not cover — the element exists, it
  simply is not the focused one. `assert_tab_order` focuses the first
  name directly (no injection needed for that step), presses Tab for the
  rest, and waits for focus to settle after each step rather than reading
  it the instant the key is sent, since a focus change is not guaranteed
  to be synchronous with the event causing it.
- `Session.focus_tracking_works()`: a live probe for whether this desktop
  publishes per-widget keyboard focus at all, reported by `pyguitest
  debug` too. It exists because of a negative result recorded in
  `docs/validation.md` — on GNOME Shell 50.4 (Wayland), AT-SPI's FOCUSED
  state was carried by exactly one element on the whole desktop, the
  shell's own toplevel, and by no widget in any application, across
  Ptyxis/VTE, gnome-text-editor/GTK4 and zenity/GTK3, whichever window
  was active and whether or not it had been activated first. The three
  focus methods above are therefore correct and unit-tested but cannot
  match a real widget there, and a caller who does not know that reads
  `FocusMismatch` as a test failure rather than as the
  unsupported-desktop answer it is. Deliberately a method and not a
  `Capability`: capabilities are static, per-backend facts, and this one
  can only be answered by looking at the tree at that moment.
  `active_window()` is unaffected throughout — it reads STATE_ACTIVE on
  frames, a different mechanism, and stayed correct while no widget
  anywhere reported focus.

### Changed

- The `eiinput` backend no longer negotiates the RemoteDesktop portal
  itself. The whole `CreateSession` → `SelectDevices` → `Start` →
  `ConnectToEIS` sequence — about 190 lines of Gio Request/Response
  plumbing, including the fd-returning `ConnectToEIS` call that needs
  `call_with_unix_fd_list_sync` — now lives in python-libei as
  `libei.portal`, released there as 0.3.0 and live-validated end to end on
  both GNOME/Mutter and KDE/KWin before this landed, and `eiinput.py` calls
  `RemoteDesktopSession.negotiate()` and translates that library's
  failures into pyguitest's own (`PortalDeniedError` → `PermissionRequired`,
  a too-old portal or any other portal-side failure → `BackendUnavailable`,
  `PortalTimeoutError` → `PortalTimeout`). No behaviour changes for
  callers: `persist_mode`/`restore_token` worked before this and work now.
  What changes is who owns the code — the two hard-won fixes in it (the
  subscribe-before-call race, and the `session_handle_token` workaround for
  the xdg-desktop-portal 1.22.1 SIGABRT) are now available to anything
  using python-libei rather than being pyguitest's private copy, and this
  package's `eiinput` extra can declare the PyGObject dependency it always
  had (see Fixed). `portalrequest.py` stays exactly where it is: the
  `portal` and `screenshot` backends talk to xdg-desktop-portal with no
  libei involvement at all, so routing them through a libei dependency to
  share one request helper would be backwards. One consequence worth
  knowing before upgrading: an existing install pinned to python-libei
  0.1/0.2 has no `libei.portal`, so `eiinput` now reports itself
  unavailable there — accurately, since there is no longer any negotiation
  code in this package for it to fall back on — until python-libei is
  upgraded to 0.3.0.
- `Application`, returned by `start_app()` in place of a bare
  `subprocess.Popen`: `with gui.start_app([EDITOR]) as app:` terminates the
  program on the way out and kills it if that does not take, plus
  `is_running()` and `restart()`. Stopping a GUI program properly is four
  steps — terminate, bounded wait, kill, wait again — and the fourth is not
  decorative: an editor holding unsaved text answers SIGTERM by opening a
  "Save changes?" dialog instead of exiting, so a bare `terminate()` leaves
  it running. That dance was copied by hand into five example scripts here,
  two of which never got past `terminate()`; all five now delegate. Nothing
  breaks — `Application` forwards the members callers actually used (`pid`,
  `wait`, `terminate`, `kill`, `poll`, `returncode`, the pipes), so existing
  scripts and every documented snippet keep working, and `app.process` is
  the `Popen` itself. Only `isinstance(x, subprocess.Popen)` would notice.
- `connect(backend=[...])`: a sequence of backend names composes exactly
  those, in the caller's order. Forcing a backend by name used to give you
  only that one, so anything wanting an opt-in input backend *and* element
  or window access had to open two sessions and remember which answered
  what — `connect(backend=["eiinput", "atspi"])` is one session that
  injects through the first and finds elements through the second. Three
  things follow from a name being a request rather than a survey of what
  happens to be installed: the caller's order is the precedence (automatic
  composition still orders by registry priority, because nobody expressed a
  preference), a named backend that cannot build raises `BackendUnavailable`
  instead of being quietly skipped, and `backend_options` is keyed by
  backend name — `{"eiinput": {"persist_mode": 2}}` — since a flat dict
  cannot say which backend an option was for. A single name keeps every one
  of its old behaviours, flat options included.
- `examples/_eiinput_validate.py` now uses that form —
  `connect(backend=["eiinput", "windows"])` in place of the two separate
  sessions it opened to pair an input backend with window discovery.
  `_eiinput_portal_validate.py` deliberately keeps two: what it wants is
  "whatever this desktop composes automatically, plus `eiinput`", and a
  fixed list would pin it to one desktop, since `gnomeshell` declines off
  Mutter and a named backend that cannot build raises.
- `CompositeBackend.member(name)`: reach one member's own extras through a
  composite — `gui.backend.member("eiinput").restore_token`, the composed
  spelling of the `gui.backend.restore_token` that `connect()` documents for
  a single named backend. It takes the registry name even for the four
  backends that report the tool they found (`imagesearch:compare`,
  `input:wtype`, `capture:grim`, `clipboard:wl-paste`), so reaching one does
  not mean knowing which tool the machine had. Deliberately explicit rather
  than a `__getattr__` forwarding unknown attributes to whichever member
  happens to have one, which would answer `restore_token` from whichever
  backend came first in the list.
- `examples/_eiinput_portal_validate.py`: the live re-validation for the
  change above — a fresh negotiation, typed text read back through AT-SPI
  (proof the characters reached a native Wayland client, not just that no
  exception was raised), and a second negotiation presenting the
  `restore_token`, which must raise no dialog. `--preflight` verifies the
  cutover with no D-Bus traffic at all, and `--rehearse` runs the
  window/typing half through the default session, so a consent dialog is
  only spent once everything around it is known to work.
- `LibeiBackend.close()` now closes the portal session it negotiated.
  Nothing did before: a portal session lives in xdg-desktop-portal until
  `Session.Close()` or until the D-Bus connection that created it drops,
  and that connection is GLib's shared session-bus singleton, which
  outlives any one session. A long-running process that connected
  repeatedly accumulated live portal sessions until it exited. A
  construction that fails *after* negotiating — the reachable case being
  `_wait_for_devices()` giving up when no device resumes within
  `_DEVICE_TIMEOUT` — now closes that session too, rather than stranding an
  approved session, and the standing input grant it carries, for the life
  of the process: `close()` is never reached on an object a constructor
  never returned.

### Fixed

- `pip install pyguitest[eiinput]` produced a backend that could not
  construct. The extra pulled in python-libei but never declared
  PyGObject, which `eiinput` needed directly to negotiate the portal — it
  worked only where the unrelated `atspi` extra happened to have installed
  it. The extra is now `python-libei[portal]>=0.3.0`, and that library
  declares PyGObject for the module that actually uses it.
- Every portal request could hang the calling thread forever. The wait for
  a `Response` signal ran an unbounded `GLib.MainLoop`, so a portal that
  accepted the call and then stopped answering — a crash mid-request, or a
  `Response` delivered to a path nobody was listening on — left the caller
  blocked with no fd to poll and nothing to interrupt it. Both copies of
  that wait are now bounded and raise the new `PortalTimeout` (60s default,
  overridable; `timeout=None` restores the old unbounded behaviour for a
  caller who wants it). This affected `portalrequest.py`, and so the
  RemoteDesktop *and* Screenshot backends that share it, as well as
  `eiinput.py`'s own copy — where `_PORTAL_TIMEOUT = 60` had been defined
  with a docstring explaining the cap, and then never actually referenced,
  so the constant read as protection that was not there.
- `eiinput.py` ran its main loop unconditionally after issuing a portal
  call, where `portalrequest.py` guards with `if not result`. A response
  that arrives synchronously — during `call_sync`, before `run()` is
  reached — calls `quit()` on a loop that is not running yet, which does
  not stop the subsequent `run()`; the loop then blocked with the reply
  already delivered and nothing left to wake it. Now guarded the same way.
- `hints.advice()` emitted each hint as one unbroken line, running to
  several hundred characters for the longer ones — a wall of text in any
  terminal, and `doctor` output is routinely pasted into bug reports. Now
  wrapped to a fixed width, with the command set off on its own line.
  Commands are never reflowed apart: long words and hyphens are left
  alone so a `pip install 'pyguitest[x11]'` stays copyable.
- The screenshot hint recommended `gnome-screenshot` on KDE, which cannot
  capture there — it reads the X root window (`tools.py`'s `x_root_only`),
  so on a KDE Wayland session it installs a tool that captures nothing.
  This was the same bug already fixed for wlroots/grim, left unfixed on
  the other side; the per-distro package table cannot express it, holding
  one capture name per distribution where the right answer is per desktop.
  KWin now gets `spectacle`.
- Hints on an unrecognised distribution said only "install it through your
  distribution", naming nothing to go looking for, even though the tool or
  project name was already known — the compositor decides `grim` vs.
  `spectacle` before the distro lookup runs, and ImageMagick and the
  AT-SPI stack have upstream names regardless of packaging. Every hint now
  names either a command or something to search for, which a test pins.
- `Session.start_app`/`run_app` documented neither that a string `command`
  runs through the shell (a list does not) nor that `env=` *replaces* the
  environment rather than extending it — the latter silently drops
  `DISPLAY`/`WAYLAND_DISPLAY` on a GUI session, so the launched app never
  appears. Both are now in the docstrings, with the merged-copy form.
- Documentation corrections found by auditing prose against the code:
  the README claimed the package was unpublished because `pyproject.toml`
  carries a `Private :: Do Not Upload` classifier — it carries no such
  classifier, and `CONTRIBUTING.md` says the package is on PyPI, so every
  reader was sent to a checkout install for no reason; `docs/validation.md`
  listed KWin under "not run live" in the same file that documents running
  `KdotoolBackend` live against KDE Plasma 6; `docs/structure.md` repeated
  that and also called `is_window_cursor` untested after it had been
  validated; and `docs/install.md` said `doctor` cannot report the GNOME
  Shell extension, which it now does.
- CI linted `src` and `tests` only, which is how `scripts/` drifted out of
  format unnoticed. `examples/` and `scripts/` — the code readers copy
  from — are now checked too.
- Removed hardcoded counts that had already gone stale (a test count in the
  CI header and another in `test_portal_dbusmock.py`, both roughly half the
  current figure) and the "four of the five tier-6 capabilities" phrasing in
  two documents. The audit distribution table in the README keeps its
  numbers: `tests/test_compat.py` pins those against `LEGACY`, so unlike
  the others they cannot drift silently.

- `hints.advice()`'s screen-capture hint said `(install it through your
  distribution)` even in the one case where nothing can be installed at
  all: a Wayland/Mutter session with no screenshot tool that can reach the
  compositor, where the actual fix is `connect(backend="portalcapture")`,
  not a package — the line directly contradicted the hint's own "no
  screenshot tool can work on this session" text. `Hint` gained an
  `installable` flag so the fallback line is skipped when there is
  genuinely nothing to install.
- The same fallback also named no tool at all when a distro's
  install-command prefix was unknown (an unrecognised `/etc/os-release`),
  even though which tool a given backend needs — `grim` on wlroots,
  `xdotool` on X11, `wtype` on wlroots for input — was already decided
  before the distro lookup ran. `Hint` gained a `packages` field so the
  fallback now names the actual tool even without a runnable install
  command.
- `ToolClipboardBackend.set_clipboard()` hung for the full 15-second
  subprocess timeout on every call. The write tools all fork into the
  background to keep serving the clipboard after the caller returns —
  necessary, and confirmed live independently by hand first — but
  `subprocess.run(..., capture_output=True)` pipes stdout/stderr, and a
  forked child inherits those pipes, so the daemonized grandchild held
  them open long after the tracked process had already exited 0.
  `communicate()` waits for the pipes to reach EOF as well as the process
  exiting, so it hung on a fork that had already succeeded. Fixed by
  giving the write call `DEVNULL` instead of `PIPE` for stdout/stderr
  (the read call, which never forks, is unaffected); confirmed live —
  0.07s instead of a 15s timeout. Caught before this ever shipped, by the
  same live-validation pass that added the capability.
- `Element.checked`/`.selected` were documented as returning `None` where
  the state does not apply, and callers filtering on that got nothing
  filtered: AT-SPI reports both as real booleans on *every* element, unset
  (`False`) on a plain panel exactly as on an unchecked check box, so the
  `None` the docstrings promised never arrives in practice. Caught by the
  first live run of `pyguitest inspect`, which rendered `[unchecked,
  unselected]` against every panel in the tree and buried the annotations
  that meant something. `Element.checkable`/`.selectable` were added —
  AT-SPI's separate CHECKABLE/SELECTABLE states, which is what "does this
  apply here" actually asks — and the docstrings now say to read those
  first. Note this reflects what the accessibility bus reports rather
  than papering over it: GNOME Shell's own toggle buttons do not set
  CHECKABLE, so `inspect` prints no checked/unchecked annotation for
  them, which is accurate rather than a gap to fill with a heuristic.
- `backends/base.py`'s `Element` protocol — the typed contract the
  concrete AT-SPI `Element` is statically checked against — was missing
  `checkable`/`selectable` after those were added to the class, so the
  protocol and its one implementation had silently diverged. Both are
  declared now, along with the new `focused`.
- `docs/validation.md` records a second negative result found while
  investigating the focus one: `window_element()` cannot see an
  Electron/VS Code window that `windows()` lists. The two AT-SPI
  traversal paths disagree for Chromium clients — `windows()` walks
  `root.applications()` and each application's own children, while a
  recursive descendant search from the tree root does not return that
  window at all — so `window_element("Visual Studio Code")` raised
  `WindowNotFound` for a window that was open, active and listed. Not yet
  root-caused, and recorded as such rather than left for the next person
  to rediscover.

## [0.1.1] — 2026-08-30

### Added

- `pyguitest debug` command (plus `--json`): a pasteable diagnostic dump
  for bug reports — package and Python versions, every environment probe
  (not only the ones that came back true), each detected tool's own
  `--version`, and whether the process is running inside a Flatpak,
  toolbox, or other container.
- `Capability.WINDOW_EVENTS` on the `gnomeshell` backend: window
  create/close/title-change, pushed by the Shell extension over a
  `WindowEvent` D-Bus signal rather than polled. `wait_for_window` and
  `wait_window_close` now work the same way on GNOME as they already did
  on sway and niri. Live-validated on GNOME Shell 50.4 — `new`, `title`
  and `close` all confirmed over a real D-Bus connection.
- `examples/09_gui_spy.py`: an element inspector — point at a screen
  coordinate and get back the `role=`/`name=` to script against, plus a
  ready-to-paste snippet. Works on any desktop by passing a coordinate
  directly; `--here` and `--watch` (report on every click, until Ctrl+C)
  are X11-only conveniences, since reading the pointer position or button
  state is a capability no Wayland compositor exposes.
- `examples/_kdotool_validate.py`: a live-validation script for
  `KdotoolBackend` on real KWin, forced rather than composited.

### Fixed

- `KdotoolBackend.geometry()` raised `ValueError` on a window reported
  mid-animation, because KWin can give `getwindowgeometry` a fractional
  position (confirmed live: `545,274.5403238932292`) and the parser assumed
  a plain integer pair. Since a hit-test reads every open window's
  geometry, this could crash `window_at()` over a window unrelated to the
  one under test. Now parsed as `float` and rounded. Live-validated on KDE
  Plasma 6 / KWin (XWayland) — see `docs/validation.md`.
- `CompositeBackend` never overrode `MODIFIER_KEYS`/`KEY_ALIASES`/
  `resolve_char_key`, so `send_keys()` built key names in the base class's
  inherited X11-keysym vocabulary regardless of which member actually
  presses them — e.g. `"Control_L"` for `^`, even when the composite's
  `KEY_EVENT` provider is `UinputBackend`, which only knows evdev names
  like `"LEFTCTRL"`. `send_keys("^(a)")` raised `ValueError: unknown key
  name 'Control_L'` the moment this ran through the default composite
  rather than a single forced backend — confirmed live on KDE/KWin, where
  uinput is the only `KEY_EVENT` provider, but not KWin-specific: the same
  crash can occur on any desktop where uinput ends up providing key
  events. Fixed by routing all three to the `KEY_EVENT` provider, the same
  way every other composite operation dispatches.
- `examples/07_keys_and_pointer.py` used `{BKSP}` for backspace, which is
  not a recognized `KEY_ALIASES` abbreviation (`BAC`/`BS`/`BKS`, or the
  unabbreviated `BackSpace`) and was rejected by every backend. Fixed to
  `{BAC}`.
- `ToolCaptureBackend.capture()` trusted a screenshot tool's exit code
  alone. On KDE/KWin, `spectacle` intermittently exits 0 while leaving the
  output file empty — confirmed with pyguitest entirely out of the loop:
  plain `spectacle -b -n -f -o path` reproduced it directly, printing
  `KWin screenshot request failed: The process is not authorized to take a
  screenshot` and still exiting 0. That is a KWin/spectacle bug, not a
  pyguitest one, and left open in `docs/validation.md` — but trusting exit
  code 0 meant callers got a path to a corrupt image under a name that
  claimed success. Fixed by checking the destination is non-empty before
  returning it (both stages of the capture-then-crop path too), so this
  now raises a clear, actionable error instead.
- `examples/06_a_real_test.py`'s `test_the_window_is_actually_showing`
  guarded `is_window_viewable()` with `gui.supports(Capability.WINDOW_STATE)`,
  but that capability is also declared for `active_window()`'s sake on
  `KdotoolBackend`, which still refuses `is_window_viewable()` itself
  (see above) — `supports()` cannot predict a per-verb refusal like that,
  so the test errored on KDE/KWin instead of skipping. Fixed by catching
  `CapabilityUnsupported` around the call and skipping on it.
- `examples/04_drive_an_editor.py` and `examples/06_a_real_test.py` both
  type text into the editor and then clean up with a bare
  `process.terminate()`. Once the document has unsaved text, gedit's
  response to SIGTERM is its own "Save changes?" dialog rather than
  exiting — confirmed live: the process was still running when the
  interpreter exited, reported as a `ResourceWarning` rather than anything
  pyguitest raised. Fixed both to `wait(timeout=5)` after `terminate()`,
  falling back to `kill()` so cleanup cannot hang on that dialog.

## [0.1.0] — 2026-08-29

First public release.

### Added

- Capability negotiation as public API: `connect()`, `supports()`,
  `Capability`, `CapabilitySet` and the T1–T6 tier scale from the
  X11::GUITest audit in `docs/wayland-audit.html`.
- Element automation over AT-SPI, the one layer that behaves identically
  under X11 and Wayland.
- Input injection backends: X11, XDG desktop portal (RemoteDesktop),
  GNOME Shell extension, libei (opt-in), uinput, and the `wdotool`/`wtype`
  command-line tools.
- Screen capture and image search: portal capture, `grim`, X11, and
  template matching through ImageMagick.
- Window management per compositor, including the GNOME Shell extension
  path, since Mutter implements no foreign-toplevel protocol.
- A `pyguitest` command-line entry point.
- PEP 561 type information (`py.typed`); no hard runtime dependencies.

[0.41.0]: https://github.com/ctrondlp/pyguitest/compare/v0.40.0...v0.41.0
[0.40.0]: https://github.com/ctrondlp/pyguitest/compare/v0.39.0...v0.40.0
[0.39.0]: https://github.com/ctrondlp/pyguitest/compare/v0.38.1...v0.39.0
[0.38.1]: https://github.com/ctrondlp/pyguitest/compare/v0.38.0...v0.38.1
[0.38.0]: https://github.com/ctrondlp/pyguitest/compare/v0.37.0...v0.38.0
[0.37.0]: https://github.com/ctrondlp/pyguitest/compare/v0.36.1...v0.37.0
[0.36.1]: https://github.com/ctrondlp/pyguitest/compare/v0.36.0...v0.36.1
[0.36.0]: https://github.com/ctrondlp/pyguitest/compare/v0.35.1...v0.36.0
[0.35.1]: https://github.com/ctrondlp/pyguitest/compare/v0.35.0...v0.35.1
[0.35.0]: https://github.com/ctrondlp/pyguitest/compare/v0.34.0...v0.35.0
[0.34.0]: https://github.com/ctrondlp/pyguitest/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/ctrondlp/pyguitest/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/ctrondlp/pyguitest/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/ctrondlp/pyguitest/compare/v0.30.0...v0.31.0
[0.30.0]: https://github.com/ctrondlp/pyguitest/compare/v0.29.0...v0.30.0
[0.29.0]: https://github.com/ctrondlp/pyguitest/compare/v0.28.0...v0.29.0
[0.28.0]: https://github.com/ctrondlp/pyguitest/compare/v0.27.0...v0.28.0
[0.27.0]: https://github.com/ctrondlp/pyguitest/compare/v0.26.1...v0.27.0
[0.26.1]: https://github.com/ctrondlp/pyguitest/compare/v0.26.0...v0.26.1
[0.26.0]: https://github.com/ctrondlp/pyguitest/compare/v0.25.0...v0.26.0
[0.25.0]: https://github.com/ctrondlp/pyguitest/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/ctrondlp/pyguitest/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/ctrondlp/pyguitest/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/ctrondlp/pyguitest/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/ctrondlp/pyguitest/compare/v0.20.2...v0.21.0
[0.20.2]: https://github.com/ctrondlp/pyguitest/compare/v0.20.1...v0.20.2
[0.20.1]: https://github.com/ctrondlp/pyguitest/compare/v0.20.0...v0.20.1
[0.20.0]: https://github.com/ctrondlp/pyguitest/compare/v0.19.1...v0.20.0
[0.19.1]: https://github.com/ctrondlp/pyguitest/compare/v0.19.0...v0.19.1
[0.19.0]: https://github.com/ctrondlp/pyguitest/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/ctrondlp/pyguitest/compare/v0.17.1...v0.18.0
[0.17.1]: https://github.com/ctrondlp/pyguitest/compare/v0.17.0...v0.17.1
[0.17.0]: https://github.com/ctrondlp/pyguitest/compare/v0.16.3...v0.17.0
[0.16.3]: https://github.com/ctrondlp/pyguitest/compare/v0.16.2...v0.16.3
[0.16.2]: https://github.com/ctrondlp/pyguitest/compare/v0.16.1...v0.16.2
[0.16.1]: https://github.com/ctrondlp/pyguitest/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/ctrondlp/pyguitest/compare/v0.15.1...v0.16.0
[0.15.1]: https://github.com/ctrondlp/pyguitest/compare/v0.15.0...v0.15.1
[0.15.0]: https://github.com/ctrondlp/pyguitest/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/ctrondlp/pyguitest/compare/v0.12.0...v0.14.0
[0.12.0]: https://github.com/ctrondlp/pyguitest/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/ctrondlp/pyguitest/compare/v0.10.1...v0.11.0
[0.10.1]: https://github.com/ctrondlp/pyguitest/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/ctrondlp/pyguitest/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/ctrondlp/pyguitest/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/ctrondlp/pyguitest/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/ctrondlp/pyguitest/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/ctrondlp/pyguitest/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/ctrondlp/pyguitest/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/ctrondlp/pyguitest/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/ctrondlp/pyguitest/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/ctrondlp/pyguitest/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/ctrondlp/pyguitest/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/ctrondlp/pyguitest/tree/v0.1.0
