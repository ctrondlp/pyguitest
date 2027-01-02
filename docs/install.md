# Dependencies and installation

**Nothing is required.** `pip install pyguitest` pulls nothing, and every
third-party import in the source is guarded, so the package imports and runs
with no other packages present — you get the tier-1 capabilities and an
honest report of what is missing.

Everything beyond that is opt-in, because no single set of packages spans
GNOME, KDE, wlroots, X11, the BSDs and Windows. Which packages you want
depends entirely on which backend has to serve you, so start from the matrix.

**Most readers can skip this page.** `pyguitest doctor` reads
`/etc/os-release`, works out which distribution you are on, and prints the
exact command with the package names filled in; on Windows and macOS it
answers in that platform's terms instead. This page is the same information
as a reference, for when you would rather look it up.

## What each backend needs

Backends are composed automatically: a session is usually several at once
(elements from one, injection from another, capture from a third). Install
for the rows you need; missing rows degrade to an unsupported capability
rather than an error.

| Backend | Serves | pip extra | From your distribution | On `PATH` |
|---|---|---|---|---|
| `atspi` | elements — buttons, text fields, dropdowns; windows on GNOME | `[atspi]` (dogtail) | PyGObject, pyatspi, at-spi2-core | — |
| `windows` | window control on sway, Hyprland, niri and COSMIC (placement excepted on the last two) | — | — | — (unix sockets, stdlib only) |
| `windows` (KWin) | window control on KDE | — | — | `kdotool` |
| `kwinevents` | window open/close/title events on KDE | — | PyGObject | — (loads an ad hoc KWin script at runtime; nothing to install) |
| `kscreen` | outputs with their size and KWin's scale factor, on KDE | — | — | `kscreen-doctor` (ships with plasma-workspace) |
| `gnomeshell` | window control, prompt-free per-window capture, and outputs with their scale on GNOME | — | PyGObject | — (plus the [Shell extension](../gnome-shell-extension/README.md), installed by hand) |
| `input` | pointer and keyboard through a CLI tool | — | — | `wdotool`, `wtype`, `ydotool` or `xdotool` |
| `uinput` | in-process pointer and keyboard | `[uinput]` (evdev) | — | — (needs [`/dev/uinput` access](input.md#uinput-devuinput-permissions)) |
| `eiinput` *(opt-in)* | keymap-safe input over libei | `[eiinput]` (`python-libei[portal]`, which brings PyGObject with it) | `libei` **1.5.0+ or 1.2.x and older** (see below), gobject-introspection | — |
| `portal` *(opt-in)* | keyboard and pointer buttons/scroll via the RemoteDesktop portal, and the clipboard with `clipboard=True` — the only clipboard path on GNOME | — | PyGObject | — |
| `capture` | screenshots | — | — | `grim`, `gnome-screenshot`, `spectacle`, `import` or `screencapture` |
| `portalcapture` *(opt-in)* | screenshots via the Screenshot portal, no tool needed | — | PyGObject | — |
| `imagesearch` | finding a control by a picture of it | — | — | `compare` or `magick` (ImageMagick) |
| `clipboard` | clipboard text | — | — | `wl-copy`/`wl-paste`, `xclip` or `xsel` (`pbcopy`/`pbpaste` on macOS) |
| `inputcapture` *(opt-in)* | reading the pointer position when it crosses a screen edge, via the InputCapture portal | `[eiinput]` | `libei` | — |
| `x11` | everything, including tier-6, on a real X11 session — under XWayland minus screen capture, and the four manager-performed window operations only where the window manager advertises each in `_NET_SUPPORTED` | `[x11]` (python-xlib) | — | — |

The `windows` *backend* (compositor window control on Linux) is unrelated to
the `[windows]` *extra* (UI Automation on Microsoft Windows); the names
collide for historical reasons. Windows and macOS have backends of their own
— `win32` and `uia`, `macos` and `macquartz` — described under
[On Windows](#on-windows) and [On macOS](#on-macos). `[dev]` (pytest, ruff,
mypy) is covered in [CONTRIBUTING.md](../CONTRIBUTING.md).

One row asks for a libei that is new enough *or* old enough. libei **1.3.901
and 1.4.0** segfault when an ei context is torn down before its handshake
completes — a crash upstream fixed in 1.5.0, and one Debian 13 ships — so
python-libei refuses to create a context on those two releases, and `eiinput`
reports itself unavailable rather than risking the process. Nothing else is
affected, and `eiinput` is opt-in; see
[eiinput reports BackendUnavailable naming a libei teardown crash](troubleshooting.md#eiinput-reports-backendunavailable-naming-a-libei-teardown-crash).

Two rows need less than they appear to. `windows` on sway, Hyprland, niri and
COSMIC needs **nothing at all**: window control speaks their unix sockets
using only the standard library — though placement is the one operation niri
and COSMIC leave out, since a scrolling tiler never places a window and
COSMIC's protocols carry no move request. And on a real X11 session `x11`
with python-xlib installed captures and encodes PNGs itself, so it needs no
screenshot tool either; under XWayland that one capability is withdrawn (see
[How capture picks a path](#how-capture-picks-a-path)).

### The extras, all of them

The pip extras, what each adds, and where it applies. None is required: the
package runs with none of them and reports what is missing.

| Extra | Adds | Platform |
|---|---|---|
| `atspi` | the element tree (dogtail) | Linux, the BSDs |
| `x11` | the X11 backend — windows, input, the tier-6 reads, and native capture (whole-screen on a real X session, per-window under XWayland) | Linux, the BSDs |
| `uinput` | in-process pointer and keyboard through `/dev/uinput` (evdev) | Linux, the BSDs |
| `eiinput` | keymap-safe input over libei, and the InputCapture portal | Linux, the BSDs |
| `windows` | the element tree (UI Automation, via comtypes) | Windows |
| `macos` | elements, windows and input (PyObjC) | macOS |
| `dev` | pytest, ruff, mypy and dbusmock, for working on pyguitest itself | any |

Extras combine: `pip install "pyguitest[atspi,uinput]"` is the common Linux
line. `windows` and `macos` carry environment markers on each requirement, so
installing them on another platform is a no-op rather than an error. `atspi`
pulls only dogtail — PyGObject and pyatspi come from your distribution (below)
— and the rest are pure-Python wheels. Several capabilities need no extra at
all: the uinput and libei *backends* need theirs, but the CLI-tool input,
capture, image-search and clipboard paths need only a binary on `PATH`, and
the Screenshot and Clipboard portals need only PyGObject.

## By desktop, in practice

| Desktop | What you install |
|---|---|
| sway / Hyprland / niri | `pip install pyguitest` — window control needs nothing else; `wtype` (keymap-safe typing) and `grim` (capture) come from your distribution, and elements want `'pyguitest[atspi]'` plus the GNOME row's packages |
| COSMIC | `pip install 'pyguitest[uinput]'` + `wtype` — windows, capture and screens need nothing; `wtype` adds keymap-safe typing, and uinput adds keyboard input. **Do not count on a pointer here** — see [the note below](#the-pointer-on-wayland-measured-rather-than-assumed) |
| GNOME | `pip install 'pyguitest[atspi]'` + four distribution packages |
| GNOME, pure Wayland (no XWayland) | as GNOME, plus the [pyguitest-window-control extension](../gnome-shell-extension/README.md) for window placement/minimize |
| KDE | as GNOME, plus `kdotool` for windows, and `gsettings set org.gnome.desktop.interface toolkit-accessibility true` or no application publishes any elements — [see below](#on-kde-one-more-step-that-is-not-a-package). `kscreen-doctor` is what answers `screens()`; it ships with Plasma, so it is normally already there |
| X11 | `pip install 'pyguitest[x11]'` for windows, input, capture and tier-6 — add `'pyguitest[atspi]'` too for elements, since AT-SPI works on X11 exactly as it does on GNOME |
| Any portal-supporting desktop, deliberately | your distribution's PyGObject (`python3-gi`, `python3-gobject`), then `connect(backend="portal")` and click Allow (once, if you opt into `persist_mode`) |
| Keymap-safe input over libei, deliberately | `pip install 'pyguitest[eiinput]'` + your distribution's `libei`, then `connect(backend="eiinput")` |
| Screenshots with no tool installed at all, deliberately | your distribution's PyGObject (`python3-gi`, `python3-gobject`), then `connect(backend="portalcapture")` — the only capture path that works inside a Flatpak sandbox |

`pyguitest doctor` reports which of these you have and names what is missing,
including the GNOME Shell extension. The opt-in rows are different:
`connect()` never selects them on its own, and `doctor` names one only where
it is the sole route (`portalcapture`, on a GNOME session with no other
capture path) — see [Backend registry](developers/structure.md#backend-registry)
for why they are opt-in.

### The pointer on Wayland, measured rather than assumed

This row used to say that on COSMIC "the pointer comes from uinput". The
first half of the reasoning still holds — COSMIC implements no unprivileged
virtual-pointer protocol, so uinput is the only thing left to try — but the
conclusion did not survive being measured. On **four** Wayland sessions,
`uinput` pointer events are accepted by the kernel and then dropped before
the compositor ever sees them, while keyboard injection through the very same
device works:

| Session | Measured | Where |
|---|---|---|
| Pop!_OS / COSMIC | pointer dropped, keyboard fine | torture-test `AGENTS.md` |
| Debian 13 / GNOME | pointer dropped, keyboard fine | torture-test `AGENTS.md` |
| A local GNOME desktop | pointer dropped, keyboard fine | torture-test `AGENTS.md` |
| Fedora KDE / KWin | `gui.click()` changed nothing; the AT-SPI action click did | pyguitest-recorder `docs/developers/status.md`, 2026-10-27 |

So on a Wayland session, plan for keyboard and accessible actions and treat a
working synthetic pointer as something to verify, not to assume:

- `Element.click()` activates through the accessible action **where the
  element publishes one**, and that path needs no pointer at all. It is what
  every pointer-free driver in the torture fleet uses, on five compositors.
  Where an element offers no usable action the AT-SPI backend falls back to
  a coordinate click, which does need pointer input — so on a session with
  no working pointer, pass `click(via="action")` to forbid that fallback and
  get a refusal you can see instead of a click that silently does nothing.
- Reach keyboard-only controls by moving focus (Tab-seeking until
  `Element.focused`), not by clicking into them.
- Where you genuinely need pointer *motion*, `connect(backend="eiinput")`
  sends over libei through the portal, which the compositor consumes
  because it asked for consent first. It is opt-in for that reason, and the
  consent dialog cannot be answered unattended — which is why it is not the
  default and why CI runs tend to end up on the keyboard path anyway.

One trap when diagnosing this: two different faults produce the same silence.
The one above is pointer-only, with the keyboard still working. The other is
a `KEY_POWER`/udev `uaccess` misclassification, fixed in the uinput backend
([backends/uinput.py](../src/pyguitest/backends/uinput.py)), which took out
pointer **and** keyboard together and survived reboots. If keystrokes are
landing, you are looking at the first one.

## Worked examples: what one extra alone actually gets you

The table above says `x11` is windows, input and capture, and that elements
need `atspi` too. Taken literally, that means a plain `pip install
"pyguitest[x11]"` should give you a working script that drives a real
window by keystroke and screenshot but cannot look anything up by role or
name — and that is exactly what [validation.md](validation.md#bsd-the-x11-extra-alone-no-atspi-on-a-real-x11-desktop-2026-10-11)
confirms, live, on a GhostBSD/MATE box with only `python-xlib` installed
and no root access at all:

```python
import pyguitest

# event_delay paces every discrete input event send_keys() generates, not
# just send_keys() calls as a whole -- at the default of 0.0, a trailing
# `~` (Enter) can reach a widget that is still processing the keystrokes
# just before it. See the validation entry above for what that looked
# like against mate-calc before this was set.
with pyguitest.connect(event_delay=0.05) as gui:
    print(gui.environment.summary())
    print(
        "elements available:", gui.supports(pyguitest.Capability.ELEMENT_TREE)
    )  # False

    with gui.start_app(["mate-calc"]) as app:
        window = gui.expect_window("Calculator", timeout=15)
        gui.activate_window(window)
        gui.wait_window_focus(window, timeout=5)

        # No element lookup available -- pure keyboard input instead.
        gui.send_keys("7*6~")  # ~ is Enter

        gui.screenshot("result.png", window=window)

        try:
            gui.button("7")
        except pyguitest.CapabilityUnsupported as e:
            print("as expected, no element tree:", e)
```

Add `atspi` and the same desktop gets the element tree too — this half is
the pattern used throughout the rest of the docs and book, not something
freshly verified in this run (the box above had no root to install the
system packages `atspi` needs):

```python
import pyguitest
from pyguitest import Role

with pyguitest.connect() as gui:  # backend=["atspi", "x11"] automatically
    with gui.start_app(["mate-calc"]) as app:
        window = gui.expect_window("Calculator", timeout=15)
        gui.activate_window(window)
        gui.wait_window_focus(window, timeout=5)

        gui.expect_element(role=Role.PUSH_BUTTON, name="7").click()
        gui.expect_element(role=Role.PUSH_BUTTON, name="×").click()
        gui.expect_element(role=Role.PUSH_BUTTON, name="6").click()
        gui.expect_element(role=Role.PUSH_BUTTON, name="=").click()
```

Both examples install, and run, without touching anything outside the two
pip extras named above: no system package manager, no `sudo`, nothing
beyond what `pip install "pyguitest[x11,atspi]"` fetches on a machine that
already has PyGObject and pyatspi from its distribution.

## On Windows

No `/etc/os-release`, no package manager, and nothing pip cannot supply
except ImageMagick:

| | |
|---|---|
| `pip install pyguitest` | windows, input, screenshots and the clipboard — everything but the element tree |
| `pip install "pyguitest[windows]"` | + the element tree (UI Automation, through `comtypes`). Use double quotes: Command Prompt does not strip single ones |
| ImageMagick | `winget install ImageMagick.ImageMagick`, only for locating a control by a picture of it. That install provides `magick` without the legacy commands, which is enough: pyguitest calls `magick compare` and `magick identify` directly |

Every Windows mechanism is an API call — `SendInput`, `EnumWindows`, GDI
capture, the Win32 clipboard — so there is no CLI tool to install and no
daemon or group membership to arrange. There is no PRIMARY selection, so
`get_clipboard(primary=True)` raises.

The `windows` extra carries an environment marker, so
`pip install "pyguitest[windows]"` succeeds on every platform and only
installs something on Windows.

Two conditions stop a test without raising anything, and `pyguitest doctor`
names both when it sees them:

- **An elevated target window.** A process that is not elevated cannot inject
  into one that is: Windows (UIPI) drops the events without an error or a
  prompt.
- **No interactive desktop.** A service, a scheduled task running in session 0,
  or an SSH session cannot see the logged-in desktop, so `windows()` returns
  nothing.

`pyguitest debug` reports the rest of the environment the backends depend on:
window station, integrity level, DPI awareness, Windows build, and whether
`comtypes` is importable. [troubleshooting.md](troubleshooting.md#injected-input-vanishes-on-windows)
has the symptoms and fixes.

## On macOS

As on Windows, there is nothing to install from a package manager except,
optionally, ImageMagick:

| | |
|---|---|
| `pip install pyguitest` | screenshots (`screencapture`) and the clipboard (`pbcopy`/`pbpaste`), both of which ship with macOS |
| `pip install "pyguitest[macos]"` | + elements and windows through Accessibility (the `macos` backend), and input through `CGEventPost` (the `macquartz` backend), via PyObjC |
| ImageMagick | `brew install imagemagick`, only for locating a control by a picture of it |

The `macos` extra carries an environment marker on each requirement, so it
installs cleanly, as a no-op, on Linux and Windows. A Mac has a single
selection, so `get_clipboard(primary=True)` raises.

### Permissions

macOS gates each capability behind a privacy grant (TCC). None can be granted
from code; each is switched on by hand under **System Settings > Privacy &
Security**, and `pyguitest doctor` lists whichever are missing.

| Grant | Pane | Needed for | Without it |
|---|---|---|---|
| Accessibility | Accessibility | elements, window control | element queries come back empty rather than raising |
| Screen Recording | Screen Recording | screenshots and image search — plus the Window Server's own copy of window titles, which still arrive through Accessibility without it | `screencapture` writes a black image, so pyguitest raises `PermissionRequired` before calling it |
| PostEvent | Accessibility (listed in the same pane) | injected pointer and keyboard input | posted events are dropped silently |

A grant is recorded against an application, not against you: usually the app
that launched Python (Terminal, iTerm, an IDE), sometimes the signed Python
interpreter itself. If a grant seems to have no effect, look for both rows. A
virtualenv built on a different Python can count as a new application and
need granting again, and grants do not carry over to another machine or a
container. `tccutil reset Accessibility` withdraws an earlier answer.

`connect(backend="macos", backend_options={"request": True})` asks macOS to
show the Accessibility prompt. The PostEvent request shows nothing in the
cases measured so far (macOS 26.7), so grant that one by hand.

### Connecting with input

A plain `connect()` composes input along with everything else:

```python
gui = pyguitest.connect()
```

`macquartz` supplies the pointer and keyboard; `macos` supplies elements and
windows; `screencapture` and `pbcopy` supply capture and the clipboard. None
of them asks for a grant by being composed — `macquartz` *preflights*, and
reports its input capabilities only where PostEvent is already granted. So a
Mac with that grant can type, and one without it has no `KEY_EVENT` in
`supports()` and `require()` says so by name rather than letting an injected
event go quietly nowhere.

The preflight is `macquartz`'s, not a rule for the whole Mac. `macos` reports
the window list, window geometry, activation, the screen list and the pointer
position whatever is granted — CoreGraphics answers those and Accessibility
gates none of them. Capture is the third shape: both capture capabilities are
reported whether or not Screen Recording is granted, and the permission is
checked when the capture is actually taken, so a denied Mac raises
`PermissionRequired` naming the grant instead of writing a black PNG.

`macquartz` was opt-in until 0.23.0, which meant a plain `connect()` on a Mac
had no pointer or keyboard at all and every script had to name backends.
Scripts that still do are unaffected — naming backends composes exactly the
ones named, so add `"capture"`, `"clipboard"` or `"imagesearch"` to the list
if the script takes screenshots, uses the clipboard, or calls
`locate_image`.

## Distribution packages (pip cannot supply these)

The `atspi` extra is **not self-sufficient**: dogtail declares no
dependencies, and PyGObject and pyatspi do not build cleanly from source, so
both come from your distribution. `pyguitest doctor` prints the command for
yours; the table is the same information.

The GTK 3 entry is there for a reason that surprises people: dogtail's own
`utils.py` runs `gi.require_version("Gtk", "3.0")` when it is imported,
whatever toolkit your application uses. Without that typelib
`import dogtail.tree` raises *"Namespace Gtk not available"*, pyguitest
treats dogtail as a missing optional dependency and composes **without the
element backend at all** — leaving a session with input and windows and no
elements. A GNOME or KDE desktop pulls GTK 3 in long before you read this, so
it never comes up there; a Qt-only or minimal system is where it bites. On
Debian the introspection data is a separate package, which is why that column
names the typelib rather than the library.

<!-- generated from pyguitest.hints._PACKAGES; tests/test_docs.py pins it -->

| | Fedora | Debian / Ubuntu | Arch | KaOS | openSUSE | FreeBSD |
|---|---|---|---|---|---|---|
| *install with* | `sudo dnf install` | `sudo apt install` | `sudo pacman -S` | `sudo pacman -S` | `sudo zypper install` | `sudo pkg install` |
| Elements (AT-SPI) | `python3-gobject python3-pyatspi at-spi2-core gtk3` | `python3-gi python3-pyatspi gir1.2-atspi-2.0 gir1.2-gtk-3.0` | `python-gobject python-atspi at-spi2-core gtk3` | `python3-gobject3 at-spi2-core gtk3` | `python3-gobject python3-atspi at-spi2-core typelib-1_0-Gtk-3_0` | `py312-pygobject py312-atspi at-spi2-core gtk3` |
| Screenshots | `gnome-screenshot` | `gnome-screenshot` | `grim` | `spectacle` | `gnome-screenshot` | `gnome-screenshot` |
| Input injection | `ydotool python3-evdev` | `ydotool python3-evdev` | `ydotool python-evdev` |  | `ydotool python3-evdev` | `ydotool py312-evdev` |
| Image search | `ImageMagick` | `imagemagick` | `imagemagick` | `imagemagick` | `ImageMagick` | `ImageMagick7` |

**A virtualenv needs `--system-site-packages`** to see these, since they are
installed into the system Python:

```sh
python3 -m venv --system-site-packages .venv
```

An unrecognized distribution still gets the component names from `doctor`,
just without a command.

FreeBSD's `py312-` prefix follows the ports tree's default Python, not the
interpreter you run: ports build these modules for one Python version, so on
a system whose `python3` is another version (GhostBSD 26.1 ships 3.11 against
a 3.12 ports default) the package installs and the import still fails.
`pyguitest doctor` reports what it can actually load.

`libei`, for the opt-in `eiinput` backend, is not in the table; see
[input.md](input.md#eiinput-keymap-safe-input-over-libei).

### AT-SPI also needs the bus to be running

The packages are one half; a running accessibility bus is the other. Ask
for it directly:

```sh
gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus     --method org.a11y.Bus.GetAddress
```

A desktop session starts `at-spi-bus-launcher` for you and this answers
with an address. A container, a CI runner or a headless session often has
neither the service nor a session bus to start it on; there the `atspi`
backend declines with a message naming the address it looked for.
`pyguitest debug` reports the same answer on its `a11y bus` line, or "could
not ask" when `gdbus` is missing.

On an **X11 session the address comes from the root window, not the session
bus.** When `DISPLAY` is set and `WAYLAND_DISPLAY` is not, libatspi reads the
`AT_SPI_BUS` property on the root window, and nothing clears that property
when the bus it names goes away — a crashed session or test harness can leave
it pointing at a dead socket while `GetAddress` above answers for a live one.
Check the property itself:

```sh
xprop -root AT_SPI_BUS
```

libatspi aborts the whole process when it cannot reach the bus, so pyguitest
checks this address before loading it: a stale property shows up as a
declined `atspi` backend and on `debug`'s `a11y bus` line, not as a crash.
`xprop -root -remove AT_SPI_BUS` deletes the stale property from the running X
server, after which libatspi should fall back to the session bus.

### Chromium and Electron apps need an AT to be announced

VS Code, Chrome, Slack and anything else built on Chromium or Electron
publish **no accessibility elements at all** until something says an
assistive technology is running:

```sh
gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus     --method org.freedesktop.DBus.Properties.Get org.a11y.Status IsEnabled
```

`false` is the normal answer on a desktop with no screen reader. The symptom
is that `windows()` lists the window (that comes from the compositor) while
the application has no node in the accessibility tree at all, so
`window_element()` and every element query behave as though it were not
running.

For a test that launches the application itself, start it with
`--force-renderer-accessibility`. For an application that is already
running, set the property to true. That covers every application in the
session, and they run slower for as long as it stays set:

```sh
gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus     --method org.freedesktop.DBus.Properties.Set org.a11y.Status IsEnabled "<true>"
```

The same call with `"<false>"` turns it back off. pyguitest itself only reads
this property; `pyguitest debug` reports it on its `chromium a11y` line.

### On KDE, one more step that is not a package

GTK applications load their AT-SPI bridge only when the GNOME setting
`toolkit-accessibility` is on. A GNOME session has it on; a KDE session
usually does not, and **the symptom is not an error**: the packages are
installed, `doctor` lists AT-SPI as present, and element queries simply come
back empty. Turn it on:

```sh
gsettings set org.gnome.desktop.interface toolkit-accessibility true
```

`doctor` warns about this on KDE, and `debug` reports the value on every
desktop. The warning is limited to KDE because the setting being off is not a
problem everywhere: a GNOME session has been seen with it off and AT-SPI
working normally.

## Building from source, on an older build environment

Installing from a wheel needs nothing special; this section is only about
building from source. Both this package and pyguitest-recorder declare their
license as an SPDX string (PEP 639) — `license = "GPL-2.0-or-later"` in
`pyproject.toml`, rather than the older `license = {text = "..."}` table.
That form needs **setuptools 77 or newer**. An older one either fails the
build or silently drops the license metadata from the wheel, and its error
names the metadata rather than anything in this package. `pip` in a fresh
virtualenv gets a new enough setuptools on its own; the failure comes from a
system Python or build environment that pins an old one.
`pip install -U setuptools`, or `python -m build` in a fresh virtualenv,
fixes it.

## External tools (never installed by pip)

Discovered on `PATH` at runtime. Absence degrades a capability; it never
raises.

| Group | Tools |
|---|---|
| Input | `wdotool`, `wtype` *(wlroots and COSMIC)*, `ydotool` *(keymap-unsafe)*, `xdotool` *(X11 only)* |
| Capture | `grim` *(wlroots only)*, `gnome-screenshot` *(real X11 only)*, `spectacle` *(KDE only)*, `import` *(X11 only, and real X11 only)*, `screencapture` *(macOS only)* |
| Clipboard | `wl-copy`/`wl-paste` (wl-clipboard — not on GNOME, where the `portal` row above is the only clipboard path), `xclip`, `xsel` *(X11 only)*, `pbcopy`/`pbpaste` *(macOS only)* |
| Windows | `swaymsg`, `hyprctl`, `niri msg`, `kdotool` |
| Screens | `kscreen-doctor` *(KDE only)* — the `kscreen` member; every other compositor answers `screens()` through a socket or D-Bus and needs no tool |
| Image search | `compare` or `magick` (ImageMagick) |

*X11 only* means the tool needs an X connection, which XWayland carries, so
it is selected on an XWayland session too. What limits it there is which
clients it can see, never whether it runs.

*Real X11 only* is stricter, and is about capture rather than about which
clients a tool can see. These tools screenshot by reading the X root window,
and XWayland refuses that outright — a 1×1 read fails exactly as a
full-screen one does. So they are not selected on a Wayland session at all,
XWayland included; being installed there does not make them usable, and
`gnome-screenshot` in particular hangs for the full timeout before failing.

Which input tool you get, and what it does to your typing, is
[input.md](input.md).

## Environment variables

Two, both optional, both honored on every platform. Nothing here changes
which capability is available; they are the only two knobs the package reads
from the environment.

| Variable | What it does |
|---|---|
| `PYGUITEST_SCREENSHOT_DIR` | Where `capture_on_failure()` writes its bundle when it is not given a `directory`. Falls back to the system temporary directory, which is why a failure bundle can be hard to find after a long run. A `screenshot()` with no `path` goes to the system temporary directory regardless. |
| `PYGUITEST_DOGTAIL_LOGS` | Set it to anything non-empty and the noise `dogtail` prints while it is imported is let through instead of swallowed. It is swallowed because it includes a multi-line complaint about `gnome-ponytail-daemon` that alarms a first-time reader; that complaint is worth reading when element geometry is what is failing, which is what this is for. |

Neither is in the environment block `pyguitest debug` prints. That block lists
the variables that decide *which session this is* (`XDG_SESSION_TYPE`,
`WAYLAND_DISPLAY`, `DISPLAY`, `SWAYSOCK` and the rest); these two decide where
output lands and how loud an import is.

## How capture picks a path

**On GNOME under Wayland, per-window capture is prompt-free if you install
the [Shell extension](../gnome-shell-extension/README.md).** It runs inside
gnome-shell, so it sidesteps the sender allowlist that closes every other
route, and it reads the window's own actor — an occluded window still comes
back whole. It has no whole-screen method. Read that extension's own README
before enabling it: while it is on, anything that can reach your session bus
can screenshot any window with no prompt.

**For the whole desktop on GNOME, the Screenshot portal is the capture
path** — verified end to end on GNOME Shell 50.4. The other two do not work
there and cannot be made to: `gnome-screenshot` cannot reach the Shell's own
screenshot interface (restricted to an allowlist of senders since GNOME 42),
falls back to X11, captures nothing, and hangs; and XWayland refuses
`GetImage` on the root window outright — a 1×1 request is rejected as firmly
as a full-screen one, under every pixmap format and plane mask.

```python
gui = pyguitest.connect(backend="portalcapture")
gui.screenshot("shot.png")
```

The first call raises a consent dialog. The grant then persists — the
desktop's permission store records it, and later calls are silent, so an
unattended suite prompts once on a machine and never again. Inspect or
revoke it with `flatpak permissions screenshot`. Note this is the *desktop*
remembering, not something pyguitest can ask for: unlike RemoteDesktop and
ScreenCast, the Screenshot portal has no `persist_mode` or `restore_token`
in its interface at all.

**X11 screen capture is withdrawn under XWayland**, and only there. An X
connection inside a Wayland session works perfectly well for input, window
control and everything else — but native Wayland surfaces are never
composited into the X root window, so a root-window grab cannot return the
desktop. On GNOME 50 the grab fails outright; had it succeeded, it would
have returned an image of the wrong thing. Per-window capture is unaffected:
an XWayland-backed X11 client has its own drawable with its own content. On a
real X11 session nothing changes.

**A tool that is installed but broken does not take capture down with
it.** This happens in practice: `import` is broken on Fedora 43 (below), and
`gnome-screenshot` cannot capture at all on GNOME 42+ Wayland. When the
selected backend fails, the next capable one is tried, the broken one is
skipped for the rest of the session, and a `CaptureFallbackWarning` says
which tool failed and why — `pyguitest doctor` cannot see that problem,
since the tool *is* installed.

ImageMagick also does the cropping whenever a region is asked of a tool that
has no exact-rectangle mode, so `gnome-screenshot` or `spectacle` alone
gives you whole-screen capture, and `magick`/`convert` alongside either
gives you regions and per-window capture too.

It does the template matching for the same reason. `IMAGE_LOCATE` is served by
`compare` (ImageMagick 6, or a 7 that installed the legacy commands) or by
`magick` (`magick compare` and `magick identify` under IM7's dispatcher, which
is the only entry point a `winget` install lays down) — see
[troubleshooting.md](troubleshooting.md#template-matching-is-slow-or-times-out).
Cost scales with the area searched, not with the template: on a build
without ImageMagick's FFT delegate, one small window takes a few seconds and
a full 1080p desktop about a minute, so `locate_image(within=...)` is worth
passing for speed as well as accuracy.

`import` (ImageMagick) is a capture tool on a real X11 session only. On
Fedora 43 it is currently broken: `import -window root` fails with
`import: missing an image filename` whatever the arguments
([ImageMagick issue 8459](https://github.com/ImageMagick/ImageMagick/issues/8459)). On such a session, installing `gnome-screenshot`
sidesteps it — it outranks `import` in tool selection — and installing
`python-xlib` sidesteps both, since `X11Backend` then captures with no tool
at all.