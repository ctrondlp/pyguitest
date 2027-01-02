# pyguitest

[![Contributing](https://img.shields.io/badge/contributions-welcome-brightgreen.svg)](https://github.com/ctrondlp/pyguitest/blob/main/CONTRIBUTING.md)
[![CI](https://github.com/ctrondlp/pyguitest/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ctrondlp/pyguitest/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pyguitest)](https://pypi.org/project/pyguitest/)
[![License](https://img.shields.io/pypi/l/pyguitest)](https://github.com/ctrondlp/pyguitest/blob/main/LICENSE)

**Python GUI automation for real desktop applications.**

<p align="center">
  <img src="https://raw.githubusercontent.com/ctrondlp/pyguitest/main/docs/assets/pyguitest-demo.gif" alt="pyguitest driving a simple text editor">
</p>

Automate and test Linux, BSD, Windows and macOS desktop applications from
Python — even when the application has no automation API.

Pyguitest provides one Python API for mouse, keyboard, window, screenshot, and
accessible UI automation across Wayland, X11, XWayland, Windows and macOS.

Use it to:

- 🧪 Build reliable desktop GUI tests
- 🤖 Automate repetitive desktop tasks
- 🖱️ Control applications like a real user
- 🔎 Find and interact with accessible UI elements
- 📸 Capture screenshots and failure artifacts
- 🧰 Diagnose desktop automation environments
- 🔄 Modernize applications and test suites built around older X11 automation
  tools
- 🎬 Choreograph screen action for film, TV and stage — a character's typing,
  mouse movement and clicking, landing on cue

The desktop environments it can drive include, but may not be limited to:

- **GNOME** (Mutter) and **KDE Plasma** (KWin)
- **Xfce** and other X11 desktops, including the BSDs
- **COSMIC** (Pop!_OS)
- **sway**, **Hyprland** and **niri** (the wlroots family)
- **Windows** and **macOS**

**Status:** beta. Every capability is implemented on every backend that can
support it. Much of it has been run against real GNOME, KDE, COSMIC, sway,
Hyprland, niri and Xfce sessions — on Wayland, XWayland and X11 — and on
Debian, GhostBSD, Windows 10 and 11 and macOS. Every desktop listed above
has now met a live session.

[docs/validation.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/validation.md) records what each
run covered, including what it could *not* cover.

Because desktops differ in what they permit, what a session can do is
discovered at runtime rather than assumed — `gui.supports(...)` is how you
ask, and [docs/developers/design.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/developers/design.md) is why the
API is shaped that way instead of being a one-to-one port.

**New here?** [docs/getting-started.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/getting-started.md) is five
minutes from nothing to a working script. [docs/recipes.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/recipes.md)
answers "how do I…", and [docs/troubleshooting.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/troubleshooting.md)
answers "why didn't that work".

**Prefer a book?** *Python Desktop Automation* is a full-length companion to
pyguitest and pyguitest-recorder — the desktop automation mindset,
accessibility and toolkit differences, display servers, the recorder, and
professional test practice. Free to read, pay what you want:
[leanpub.com/python-desktop-automation](https://leanpub.com/python-desktop-automation).
The docs above remain authoritative for API detail; the book teaches the
workflow.

## What pyguitest is for

One Python API for driving an application that has no automation API of its
own — a desktop program somebody else wrote, which you cannot add a test hook
to. It works at the accessibility layer first, so a button is found by its
role and name rather than by where it happens to be drawn, and falls back to
coordinates only where a toolkit publishes nothing. That is the reason
`gui.supports()` exists: the API does not promise everything works
everywhere, it tells you what this session can do.

That shape decides what it is good at and what it is not:

- **Good at** applications with no API of their own, tests that have to
  survive a redesign or a theme change, and working out why something is not
  being found on a desktop you do not control.
- **Not a test framework.** It is a library: no pytest plugin, no fixtures,
  no runner. Use whatever you already use, and it will fit underneath it.
- **Not for browsers or mobile.** Web pages have WebDriver and Playwright,
  phones have their own tooling. This drives desktop windows on Linux, the
  BSDs, Windows and macOS.
- **Not the first choice where the application can help.** If a program ships
  a command line, a documented API or an in-app test hook, driving that is
  faster, more stable, and says what the test means instead of what it
  clicked. A toolkit's own test support is closer to the application than
  this can be.
- **Not a recorder.** [pyguitest-recorder][recorder] is a separate package
  that writes pyguitest scripts from a recorded session, and pyguitest does
  not depend on it.

## Install

Requires Python 3.10 or newer.

**Linux and the BSDs**

```sh
pip install pyguitest              # core; no dependencies
pip install 'pyguitest[atspi]'     # + element automation
pip install 'pyguitest[x11]'       # + the X11/XWayland backend (tier-6 reads, native capture)
```

Extras combine, and which ones you need depends on your desktop —
`pip install 'pyguitest[atspi,uinput]'` is a common line on GNOME/KDE,
`pip install 'pyguitest[uinput]'` is enough on COSMIC. See
[docs/install.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/install.md#by-desktop-in-practice)
for what each desktop actually needs, or just run `pyguitest doctor`.

The AT-SPI libraries come from your distribution (`pyguitest doctor` names
them), so a virtualenv needs `--system-site-packages` to see them.

**Windows**

```sh
pip install pyguitest              # core; window and input control
pip install "pyguitest[windows]"   # + element automation, through comtypes
```

**macOS**

```sh
pip install pyguitest              # core; screenshots and the clipboard
pip install "pyguitest[macos]"     # + elements, windows and input, through PyObjC
```

macOS asks for privacy grants (Accessibility, Screen Recording) in System
Settings — see
[On macOS](https://github.com/ctrondlp/pyguitest/blob/main/docs/install.md#on-macos).

Or from a checkout, if you are working from the source tree:

```sh
git clone https://github.com/ctrondlp/pyguitest.git
cd pyguitest
pip install .
pip install '.[atspi]'      # Linux and the BSDs
pip install '.[windows]'    # Windows
pip install '.[macos]'      # macOS
```

You do not need `-e`; that flag is for developing *this package*, and is
covered in [CONTRIBUTING.md](https://github.com/ctrondlp/pyguitest/blob/main/CONTRIBUTING.md).

**None are required.** The package imports and runs with nothing else
installed. What you add depends on which backend has to serve your desktop
— extras (`atspi`, `x11`, `uinput`, `eiinput`, `windows`, `macos`, `dev`), a
few distribution packages pip cannot supply, and sometimes a tool on `PATH`.
Rather than work that out from a document, ask the machine:

```sh
pyguitest doctor
```

It prints the exact commands — naming your distribution's packages on Linux
and the BSDs, and answering in Windows terms on Windows. For the whole
picture — a per-backend requirements matrix, the distribution package table,
and how capture chooses a path — see [docs/install.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/install.md).
Injecting input has its own setup (`/dev/uinput` permissions, the `ydotool`
daemon, libei, portal consent): [docs/input.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/input.md).

## What works where

Which backend serves which part of a session. This is the shape of the
answer, not a promise about your machine: what a session actually assembled
is what `connect()` reports, what `backend.providers()` lists, and what
`pyguitest doctor` prints.

| Session | Pointer and keys | Elements | Windows | Screenshots |
|---|---|---|---|---|
| X11, XWayland | `x11` (python-xlib), or a CLI tool | AT-SPI via `atspi` | X11 itself — listing and activation everywhere, placement only where a window manager advertises it | `x11` encodes the PNG itself — the whole screen on X11, one window at a time under XWayland |
| GNOME | a CLI tool, `uinput`, or libei (`eiinput`) | AT-SPI via `atspi` | `gnomeshell` with the extension, otherwise AT-SPI | the Screenshot portal (`connect(backend="portalcapture")` — a plain `connect()` has no path on Mutter), or the extension |
| KDE Plasma | a CLI tool, `uinput`, or libei (`eiinput`) | AT-SPI via `atspi`, once toolkit accessibility is switched on | `kdotool`, plus window events through KWin scripting | `spectacle` |
| COSMIC | `wtype` for keymap-safe typing, `uinput` for keys — the compositor drops a synthetic pointer, so clicks go through accessible actions | AT-SPI via `atspi` | `cosmic` — COSMIC's own toplevel protocols, spoken over the Wayland socket, standard library only | `cosmic` again — the compositor's copy-capture globals, whole screen or one window, no tool needed |
| sway, Hyprland, niri | a CLI tool, `uinput`, or libei (`eiinput`) | AT-SPI via `atspi` | their own sockets, standard library only | `grim` |
| Any desktop with a portal | the RemoteDesktop portal (`portal`) | — | — | the Screenshot portal (`portalcapture`) |
| Unattended CI | `x11` under Xvfb, or a headless session | AT-SPI, where a bus is running | `gnomeshell` on a headless GNOME | `x11` |
| Windows | `win32` (`SendInput`) | `uia`, via the `windows` extra (UI Automation) | `win32` (`EnumWindows`, plus window events through `SetWinEventHook`) | `win32` (GDI `BitBlt`, and `PrintWindow` for one window un-occluded) |
| macOS | `macquartz`, via the `macos` extra (`CGEventPost`) — composed automatically, and the PostEvent grant is made by hand in System Settings | `macos`, via the `macos` extra (the Accessibility tree) — the Accessibility grant is made by hand in System Settings | `macos`, joined to CoreGraphics for the on-screen list; titles need the Screen Recording grant | `screencapture`, which ships with the OS, and `-l` for one window un-occluded |

Two things the table cannot say. Whether an application publishes anything to
its accessibility layer is up to the application; [testable-guis.md][testable-guis]
is written for its developers. (And one the X11 row only hints at: on a
Wayland session the thing managing X clients is the compositor's Xwayland
shim, which on COSMIC does not advertise the move, resize or close requests
— and on niri not the maximize ones either — so each is withheld there
rather than accepted and ignored —
[troubleshooting.md][troubleshooting] has the measurements.) And which of these paths has been run against a
real desktop, on which versions, is recorded in
[docs/validation.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/validation.md).
The Windows and macOS rows in particular have been exercised on few machines
so far — one Windows 10 and one Windows 11 desktop, one macOS 26 machine —
so read the table as what is implemented and validation.md as what has been
measured.
[ADR 003](https://github.com/ctrondlp/pyguitest/blob/main/docs/developers/adr-003-windows.md) and
[ADR 004](https://github.com/ctrondlp/pyguitest/blob/main/docs/developers/adr-004-macos.md)
record each platform's design.

Much of what validation.md records comes from one deliberately hostile test
target: [pyguitest-torture-test][torture], a **701-widget** Qt application
built as the worst case for this library — 60 distinct widget classes and 95
`QAction`s across nine tabs, every control carrying a stable
accessible name, and a status bar that reports each action so a test can
prove an interaction *landed* rather than assume it. Its 104 uniquely-named
controls are each driven and status-bar-verified, plus the whole menu bar,
across the Linux, BSD, Windows and macOS fleet — including the first
widget-level drives on wlroots (Hyprland) and niri, sway having been
exercised earlier for window control alone. The torture repo's
[VALIDATION.md](https://github.com/ctrondlp/pyguitest-torture-test/blob/main/VALIDATION.md)
holds the current per-platform matrix — the authoritative list of what is
clean where, so this paragraph does not restate a count that would rot as the
fleet grows. Every real bug those runs turned up in pyguitest itself is
written up in
[validation.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/validation.md),
and every one of them is fixed.

## Usage

```python
import pyguitest

gui = pyguitest.connect()

# Widgets by what they are and what they are called -- the recommended way.
gui.button("OK").click()
gui.text_field("Name").set_text("Ada Lovelace")
gui.dropdown("Country").choose("Norway")

# Windows by title -- a plain string matches as a literal substring, a
# compiled regex as a pattern -- and by app id, which survives a title that
# changes with the document.
window = gui.find_window("Editor")
gui.find_window(app_id="org.gnome.TextEditor")

# Coordinates and keys, when you need them.
gui.move_mouse(500, 300)
gui.click()
gui.type_text("Hello")
gui.send_keys("^(a)^(c)")  # Ctrl-A, Ctrl-C

# Motion the toolkit can see, for drag-and-drop and hover.
gui.drag((120, 400), (600, 400))
```

Matching on role and name survives the application being moved or resized,
unlike clicking at `(842, 612)`. `elements()`/`element()` take more than
role and name -- `enabled`/`visible` filter on state, `name`/`description`
take a compiled regex instead of an exact string, and `predicate` is an
escape hatch for anything else (an ancestor/descendant check, say):

```python
import re

from pyguitest import Role

gui.elements(role=Role.PUSH_BUTTON, enabled=True)
gui.element(name=re.compile(r"^Save"))
gui.element(role=Role.CHECK_BOX, within=gui.window_element("Preferences"))
```

Ask before depending on anything that varies by desktop:

```python
from pyguitest import Capability

if gui.supports(Capability.WINDOW_GEOMETRY):
    x, y, w, h = gui.geometry(window)
```

`connect()` never raises on a limited desktop — a session with few capabilities
is the normal case, and `supports()` is how you find out. That includes macOS,
where the grants are made by hand in System Settings: the backends are all
composed by a plain `connect()`, and each reports a gated capability only where
its grant is already there. Not everything there is gated — the window list,
window geometry and activation, the screen list and the pointer position all
come from CoreGraphics and need no grant at all — so `supports()` is worth
asking rather than assuming a Mac with nothing granted can do nothing.

A session is usually several backends at once: elements from AT-SPI, injection
from a CLI adapter, capture from another. `CompositeBackend` merges their
capabilities and routes each call to whichever member provides it, so callers
see one object. `backend.providers()` shows the routing.

### Screenshots

```python
gui.screenshot("desktop.png")  # the whole desktop
gui.screenshot("editor.png", window=window)  # one window
gui.screenshot("corner.png", region=(0, 0, 400, 300))
```

`region` is `(x, y, width, height)` in screen coordinates — the same tuple
`gui.geometry(window)` returns, on every backend. You never write a tool's
own rectangle syntax; whichever tool the session picked gets its own built
for it. `window` is served two ways, and the difference shows in the image:
where the session serves `WINDOW_CAPTURE` the window's own pixels are read —
its X11 drawable, `PrintWindow` on Windows, `screencapture -l` on macOS,
COSMIC's own copy-capture globals, or the GNOME Shell extension's own actor
— so anything stacked on top of it is
absent, and a window hanging off the edge of a display comes back whole;
everywhere else, the Linux tools with no per-window mode among them, the
rectangle is looked up and cut out of a full-screen shot, which does include
whatever is covering it and does clip what is offscreen.
`gui.supports(Capability.WINDOW_CAPTURE)` tells you which you are getting.

**Automatically, when a test fails.** Nothing captures on its own — the
evidence has to be taken while the failure is still propagating, because
by the time an `except:` block runs the application under test is usually
gone. Wrap the part you want documented:

```python
with gui.capture_on_failure("artifacts"):
    gui.button("Save").click()
    assert gui.element(name="Saved")
```

Nothing is written when the block succeeds. On failure a bundle lands in
`artifacts/` (or `$PYGUITEST_SCREENSHOT_DIR`, or the temporary directory) —
the screenshot, the accessible tree, the active window and whatever had
keyboard focus — each path attached to the exception under its own name
(`.screenshot`, `.accessibility_tree`, `.active_window`,
`.focused_element`), and the original exception is re-raised untouched, so
the test runner still reports the real failure. An artifact that itself
fails is recorded on the exception as `.<name>_error` and swallowed — it
never replaces the failure it was trying to document.

## Examples

Runnable scripts in [examples/](https://github.com/ctrondlp/pyguitest/tree/main/examples), each degrading with an
explanation when the desktop cannot do what it asks:

```sh
python3 examples/01_what_can_i_do.py     # start here
python3 examples/03_widgets.py           # buttons, text boxes, dropdowns
python3 examples/06_a_real_test.py       # the one to copy: a unittest suite
```

## Tools

```sh
pyguitest                     # what this desktop can actually do
pyguitest doctor              # what to install to unlock more
pyguitest debug               # everything needed to diagnose a bug report
pyguitest inspect             # the accessible tree of every open window
pyguitest migrate script.pl   # what porting a Perl script involves
pyguitest record              # hand off to pyguitest-recorder, if installed
```

Each also works as `python -m pyguitest …`, for when the `pyguitest` script
is not on `PATH`.

`pyguitest debug` is what to paste into a bug report: package and Python
versions, every environment probe (not only the ones that came back true),
each detected tool's own `--version`, and whether the process is running
inside a Flatpak, toolbox, or other container -- which changes what every
other probe on this list actually sees. Add `--json` for a machine-readable
form.

`pyguitest inspect` walks the accessible tree of every open window and
prints it, grouped by application -- the tool for seeing what `gui.button(...)`
or `gui.element(role=..., name=...)` actually has to match against, without
writing a script first. `--window TITLE_REGEX` narrows it to one application;
`--json` gives the same tree as machine-readable data, the same split
`debug` uses.

The migration scanner reports the tier, the replacement and the line numbers
of every call it recognizes in a Perl script -- both halves of `qw(:ALL)`, so
the `:CONST` integers (`M_RIGHT` is `click(3)`, `M_UP` a `scroll(dy=1)`
detent) are explained alongside the 50 functions. Give it a directory and it
walks the Perl sources under it; `--json` emits the same report as data. It
exits non-zero on the two kinds of call a human has to decide about rather
than translate -- the ones Wayland refuses, and the one with no replacement
anywhere -- so a port can be gated in CI.

`pyguitest record` is an alias for [pyguitest-recorder][recorder], which
records desktop activity and writes the pyguitest script for it. That tool is
a separate package -- pyguitest does not depend on it, and installing pyguitest
does not install it -- so the subcommand reports how to install it if it is
absent. Everything after `record` is passed straight through, so
`pyguitest record --help` is the recorder's own help and every one of its
flags works unchanged.

[recorder]: https://github.com/ctrondlp/pyguitest-recorder
[torture]: https://github.com/ctrondlp/pyguitest-torture-test
[testable-guis]: https://github.com/ctrondlp/pyguitest-recorder/blob/main/docs/testable-guis.md
[troubleshooting]: https://github.com/ctrondlp/pyguitest/blob/main/docs/troubleshooting.md

## Documentation

**Start here**

- [docs/getting-started.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/getting-started.md) — five minutes to a
  working script, which API to reach for, and what X11, Wayland and XWayland
  each change
- [docs/choosing.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/choosing.md) — one table per fork, read from the
  task: find it now or wait for it, `expect_` or `assert_`, which wait, which
  click route, which way to type
- [docs/recipes.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/recipes.md) — task-shaped answers: waiting properly,
  forms, windows, screenshots, CI, and a cheat sheet for porting a Perl script
- [docs/troubleshooting.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/troubleshooting.md) — symptom first: nothing
  found, nothing typed, nothing captured

**Reference**

- [docs/api.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/api.md) — the full API reference: every public class,
  method and enum, with the capability each one needs
- [docs/install.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/install.md) — what each backend needs, per
  distribution, and how capture picks a path
- [docs/input.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/input.md) — injecting pointer and keyboard input:
  permissions, daemons, keymap safety, libei and the portal
- [python-libei](https://github.com/ctrondlp/python-libei) — the sibling
  package behind the `eiinput` backend: ctypes bindings for libei, EIS and
  the portal negotiation
- [docs/macos.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/macos.md) — the Mac, symptom first: which grant
  each failure names, and the locked-machine trap
- [docs/validation.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/validation.md) — what has been run against a real
  desktop, and what has not
- [docs/glossary.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/glossary.md) — the vocabulary, defined once:
  element vs window, injection vs capture, backend, capability, session types
- [docs/security.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/security.md) — what privilege each way of
  sending input needs, what it can reach, and what a recording holds
- [docs/ai-assistants.md](https://github.com/ctrondlp/pyguitest/blob/main/docs/ai-assistants.md) — rules for a coding
  assistant generating pyguitest code
- [testable-guis.md][testable-guis] — how to build a GUI that can be tested
  at all: the accessibility work that lets a test name a button instead of
  clicking a coordinate. Written to be handed to application developers;
  lives in the [recorder][] repository

**Design and internals** — [docs/developers/](https://github.com/ctrondlp/pyguitest/tree/main/docs/developers/): why the API
is not a port, the audit of the 50 exports it derives from, the four ADRs,
the repository structure, and the protocol gaps worth taking upstream.

## Contributing

Tests, lint, types, CI and the D-Bus suite: [CONTRIBUTING.md](https://github.com/ctrondlp/pyguitest/blob/main/CONTRIBUTING.md).

## License

GPL-2.0-or-later. See [LICENSE](https://github.com/ctrondlp/pyguitest/blob/main/LICENSE).
