# Troubleshooting

Symptom first, then what causes it, then what to do. If your problem is not
here, `pyguitest debug` collects everything a bug report needs — see
[Which tool to reach for](#which-tool-to-reach-for) at the end.

- [`gui.button("Save")` raises ElementNotFound](#guibuttonsave-raises-elementnotfound)
- [No GTK3 or Qt application has any accessible elements](#no-gtk3-or-qt-application-has-any-accessible-elements)
- [`connect()` gives me input and windows but no elements at all](#connect-gives-me-input-and-windows-but-no-elements-at-all)
- [One application has no accessible elements at all](#one-application-has-no-accessible-elements-at-all)
- [A call raises BackendCallTimeout, or the script hangs and ignores every timeout](#a-call-raises-backendcalltimeout-or-the-script-hangs-and-ignores-every-timeout)
- [Nothing works on macOS: no elements, no input, black screenshots](#nothing-works-on-macos-no-elements-no-input-black-screenshots)
- [Injected input does nothing](#injected-input-does-nothing)
- [eiinput reports BackendUnavailable naming a libei teardown crash](#eiinput-reports-backendunavailable-naming-a-libei-teardown-crash)
- [The wrong characters get typed](#the-wrong-characters-get-typed)
- [Injected input vanishes on Windows](#injected-input-vanishes-on-windows)
- [`wait_for_process` matches only the program name on Windows](#wait_for_process-matches-only-the-program-name-on-windows)
- [A window will not come to the front on Windows](#a-window-will-not-come-to-the-front-on-windows)
- [A window operation returns without error and nothing moves](#a-window-operation-returns-without-error-and-nothing-moves)
- [CapabilityUnsupported on a window operation](#capabilityunsupported-on-a-window-operation)
- [`geometry()` reports a position nowhere near the window](#geometry-reports-a-position-nowhere-near-the-window)
- [`geometry()` is a few dozen pixels off between two sessions on GNOME](#geometry-is-a-few-dozen-pixels-off-between-two-sessions-on-gnome)
- [An element's coordinates are nowhere near its window](#an-elements-coordinates-are-nowhere-near-its-window)
- [`wait_for_window` hands back a window with no position yet](#wait_for_window-hands-back-a-window-with-no-position-yet)
- [Pointer and key-state reads look stale](#pointer-and-key-state-reads-look-stale)
- [Focus assertions never match anything](#focus-assertions-never-match-anything)
- [On GNOME, clicks work but typing and Tab do nothing](#on-gnome-clicks-work-but-typing-and-tab-do-nothing)
- [The clipboard reads back empty](#the-clipboard-reads-back-empty)
- [Screenshots fail, or contain the wrong thing](#screenshots-fail-or-contain-the-wrong-thing)
- [Template matching is slow, or times out](#template-matching-is-slow-or-times-out)
- [`connect()` raises BackendUnavailable](#connect-raises-backendunavailable)
- [A test passes locally and fails in CI](#a-test-passes-locally-and-fails-in-ci)
- [Which tool to reach for](#which-tool-to-reach-for)

## `gui.button("Save")` raises ElementNotFound

Three causes, in the order worth checking.

**The name is not what you think.** Accessible names are not always the
visible label — a toolbar button may be named "Save document", or carry a
tooltip as its description instead. Look before guessing:

```sh
pyguitest inspect --window "Text Editor"
```

**The role is not what you think.** `gui.button()` looks for a push button.
A toolbar item may be a toggle button, a menu item, or a plain image inside a
clickable container. `gui.element(name="Save")` without a role tells you
whether the name exists at all; the tree dump above tells you what it is.

**The application is slow to publish it.** A control that appears after a
dialog opens is not there when the line runs. That is what the waits are
for:

```python
gui.expect_element(name="Save", timeout=10).click()
```

`expect_element` raises `ElementNotFound` if nothing appears in time;
`wait_for_element` returns `None` instead, so do not chain `.click()` onto
it.

**On macOS, check the Accessibility grant.** Without it every element query
comes back empty — see
[Nothing works on macOS](#nothing-works-on-macos-no-elements-no-input-black-screenshots).

If nothing in the application is findable, the next entry is the one you
want.

## No GTK3 or Qt application has any accessible elements

If it is *every* GTK3 and Qt application rather than one, and GTK4
applications are fine, check `NO_AT_BRIDGE`:

```sh
echo "${NO_AT_BRIDGE:-<unset>}"
```

Set to anything but empty or `0`, it stops GTK3 and Qt registering with the
accessibility bus at startup, so those applications publish no elements at
all. Nothing errors: the bus is healthy, `libatspi` is installed,
`gui.windows()` lists the windows from the compositor, and only the element
queries come back empty. GTK4 ignores the variable, which makes the gap look
selective rather than total and so much harder to recognize.

Shells, containers, CI images and tool runners often export it to silence
GTK's "couldn't connect to accessibility bus" warning, so it may have been
set by something other than you. `pyguitest doctor` mentions it in its notes.
Unset it for whatever launches the application under test, not only for the
test process:

```python
import os
import subprocess

environment = {**os.environ}
environment.pop("NO_AT_BRIDGE", None)
subprocess.Popen(["gedit"], env=environment)
```

## `connect()` gives me input and windows but no elements at all

Not one application: *nothing* has elements, and `gui.supports(
Capability.ELEMENT_TREE)` is False while the session otherwise looks
healthy. The backend list is the tell — `niri+uinput+clipboard:wl-copy`
rather than `niri+atspi+uinput+...`, with no `atspi` in it.

The usual cause is dogtail failing to import, and the usual reason for
*that* is a missing GTK 3 typelib. dogtail's `utils.py` runs

```python
gi.require_version("Gtk", "3.0")
```

at import time, whatever toolkit your application uses, so without that
typelib the import raises *"Namespace Gtk not available"*. dogtail is an
optional dependency, so pyguitest declines to treat its absence as an error
and composes without the element backend — correct behavior that is very
hard to read from the outside. Confirm it directly:

```sh
python3 -c 'import gi; gi.require_version("Gtk", "3.0")'   # ValueError if missing
python3 -c 'from dogtail import tree'                      # the real error, unswallowed
```

`pyguitest doctor` names your distribution's package; see
[install.md](install.md#distribution-packages-pip-cannot-supply-these). A
GNOME or KDE desktop has GTK 3 long before you get here, so this is a
Qt-only or minimal-system problem — measured on KaOS, where everything else
was installed and correct.

Two neighbors worth ruling out while you are here: `NO_AT_BRIDGE` (above)
stops GTK3 and Qt publishing in the first place, and on macOS a **locked or
sleeping machine** produces the same shape — `gui.windows()` keeps listing
windows from the window server while the accessibility tree answers nothing
at all, and `AXIsProcessTrusted` stays true throughout, so it looks like a
permissions or code problem rather than a screen that needs unlocking.

## One application has no accessible elements at all

Chromium, Electron, VS Code, Slack and anything else on that stack publish
**nothing** to the accessibility bus until something announces that an
assistive technology is running. The symptom is confusing rather than
obvious: `gui.windows()` lists the window (that comes from the compositor)
while the application has no node in the tree whatsoever — so
`window_element()` and every element query behave as though it were not
running.

Ask directly:

```python
from pyguitest.session import assistive_technology_enabled

print(assistive_technology_enabled())  # False is the usual answer
```

`pyguitest debug` reports the same thing on its `chromium a11y` line. The fix
depends on who starts the application: launch it with
`--force-renderer-accessibility` for a test that starts it itself, or set
`org.a11y.Status.IsEnabled` true session-wide, which works everywhere but
costs those applications real performance.
[install.md](install.md#chromium-and-electron-apps-need-an-at-to-be-announced)
has the exact commands.

## A call raises BackendCallTimeout, or the script hangs and ignores every timeout

`BackendCallTimeout` means one *single* backend call never returned — not
that a `wait_for_*` loop ran out of patience. The two are easy to confuse
and the distinction is what tells you where to look:

| | What ran long | What the timeout bounds |
|---|---|---|
| `wait_for_*` / `wait_until` timing out | the *condition* never became true | how long **polling** continues between calls |
| `BackendCallTimeout` | one call never returned **at all** | that **one call** |

Confirmed live on AT-SPI/dogtail: a single `gui.elements()` touching one
`QTreeView`'s subtree locked up completely, and took the whole script with
it — every `wait_for_*` deadline in that script was only ever checked
*between* calls to a function that never handed control back. Before the
bound existed the symptom was a script that hung forever and survived
SIGTERM; now it raises.

What to do when you see it:

1. **Treat it as a wedged toolkit, not a slow one.** 20 seconds for one
   accessibility call is already far outside the normal range (a whole
   `gui.elements()` walk over a ~130-element window costs a few seconds).
   Raising the budget usually just makes the hang take longer to report.
2. **Narrow the search so it stops touching the widget that wedges.** Scope
   the search to a window or container with `within=`, or
   drive that one control through `Element.click()`/`do_action()` instead of
   walking its children.
3. **Restart the accessibility bus if every call starts timing out.** A
   degraded `at-spi2` bus makes this error appear everywhere at once rather
   than on one widget.
4. **Only then adjust the budget**, per session:

   ```python
   gui = pyguitest.connect(backend_options={"atspi": {"call_timeout": 45}})
   ```

   This covers the backend's own calls (the element searches, `extents`,
   `element_at`, `windows`, `active_window`, `activate_window`,
   `is_window_viewable`, `geometry`). `Element`'s properties and methods are
   bounded too, but to the built-in 20s default — an element holds no
   reference back to its backend.

One caveat worth knowing: raising this does **not** kill the call. Nothing
in Python can force another thread to abandon a blocking native call, so the
wedged call may still be sitting there afterwards, holding whatever it holds.
A caller that retries in a loop can therefore accumulate stuck threads;
catch it, report it, and tear the session down rather than retrying
indefinitely.

## Nothing works on macOS: no elements, no input, black screenshots

On a Mac each capability sits behind its own privacy grant, and a missing
grant usually fails quietly rather than raising. Run `pyguitest doctor`
first: it names every grant this process lacks.

| Symptom | Likely cause | Fix |
|---|---|---|
| Element queries find nothing | the Accessibility grant | System Settings > Privacy & Security > Accessibility |
| `move_mouse()`, `click()` or `type_text()` raise `CapabilityUnsupported` | the PostEvent grant is missing, so `macquartz` withdraws every input capability | Privacy & Security > Accessibility — the PostEvent grant, granted against the application that launched the process. (Before 0.23.0 the cause was `macquartz` being opt-in; it is composed by a plain `connect()` now) |
| Input calls return but nothing moves or types | the PostEvent grant | Privacy & Security > Accessibility — the same pane, a separate grant |
| `PermissionRequired` naming Screen Recording | the Screen Recording grant | Privacy & Security > Screen Recording |

A grant belongs to an application, not to you: usually the one that launched
Python (Terminal, iTerm, an IDE), sometimes the Python interpreter itself. If
a grant you switched on has no effect, look for a second row naming the other
one, and quit and reopen the launching app. Over SSH the grants attach to the
SSH session instead; see [input.md](input.md#on-macos-key-legends-and-one-collision).
[install.md](install.md#on-macos) has the full setup.

## Injected input does nothing

Work down this list; it is ordered by how often each one is the answer.

1. **Is there an input path at all?** `pyguitest doctor` says what is missing
   and how to install it. On a *Wayland* session, injection needs
   `/dev/uinput` permission, a `ydotool` daemon, libei, or portal consent,
   and no desktop has all of these by default. Two Linux routes need none of
   them and are worth checking for first: an X11 or XWayland session injects
   through XTest with nothing to set up, and `wtype` types on a compositor
   implementing `zwp_virtual_keyboard_manager_v1` (sway, Hyprland, COSMIC)
   with no permission either. So a session that already has a working route
   should not be sent looking for a daemon to install.
2. **Is it only the pointer, on Wayland?** If keystrokes land and clicks do
   not, one likely cause needs no misconfiguration at all: `uinput` pointer
   events are accepted by the kernel and dropped before the compositor sees
   them, measured on COSMIC, GNOME and KWin. Confirm which pointer backend
   was actually selected first — `pyguitest doctor` names it, and backends
   compose independently, so a session can have working keyboard input and
   no usable pointer backend. Then click through `Element.click(via="action")`
   (the accessible action, which needs no pointer; plain `click()` can fall
   back to coordinates on an element that publishes no action) or use
   `connect(backend="eiinput")` for real motion over libei — [the full note
   is in
   install.md](install.md#the-pointer-on-wayland-measured-rather-than-assumed).
   If the keyboard is dead *too*, this is not your problem; keep reading.
3. **Did a consent dialog appear and get dismissed?** Portal-based input
   raises one, and a dismissed prompt looks exactly like injection silently
   failing.
4. **Is something else driving the pointer?** On a VirtualBox guest, *Mouse
   Integration* continuously overrides every injected pointer position —
   clicks land and hover fires, but the cursor never visibly moves. Host+I
   turns it off.
5. **Did the events reach the kernel and the session?**

   ```sh
   sudo libinput debug-events --device /dev/input/eventN
   loginctl seat-status seat0
   ```

[input.md](input.md#when-injected-input-appears-to-do-nothing) is the full
version of this list, with the per-backend detail behind each step. None of
it applies on Windows or macOS: see
[Injected input vanishes on Windows](#injected-input-vanishes-on-windows) or
[Nothing works on macOS](#nothing-works-on-macos-no-elements-no-input-black-screenshots).

## eiinput reports BackendUnavailable naming a libei teardown crash

`connect(backend="eiinput")` declines, with a message about libei segfaulting
when a context is torn down before its handshake completes. That is python-libei
refusing to create a context at all, and it is the right outcome: libei
**1.3.901 and 1.4.0** crash the whole process in `ei_disconnect()` when the
handshake never completed — including from inside libei's own `ei_dispatch()`
when the compositor goes away first, which no Python code can intercept.
Upstream fixed it in **1.5.0**. Debian 13 (trixie) ships an affected 1.3.901.

`pyguitest debug` prints the version it read and the full reason on its `libei`
line, and `pyguitest doctor` says so too when the condition is live here.

What to do:

- **Use another input backend.** Every other one is unaffected, and `eiinput`
  is opt-in anyway — a session that does not ask for it by name never built it.
  On a Wayland session that means the portal or uinput paths; see
  [input.md](input.md).
- **Or install libei 1.5.0 or newer**, which is a distribution question rather
  than something pip can supply.
- If your compositor always completes the handshake and never disappears
  mid-connect, `PYTHON_LIBEI_ALLOW_PRE_HANDSHAKE_CRASH=1` lifts python-libei's
  refusal. It does not make the crash impossible, only accepted — python-libei's
  own troubleshooting page is the detail.

## The wrong characters get typed

`type_text("Hello")` producing something else means the injection path is
below the layer that knows your keyboard layout. `ydotool` and raw `uinput`
inject scancodes *underneath* the compositor, and no protocol reports the
active layout back to them, so on a non-US layout the characters differ.

pyguitest ranks input tools by exactly this property and warns during
detection when only keymap-unsafe ones are present. Prefer `wdotool`,
`wtype`, or the libei backend; on X11 the X11 backend resolves characters
through the server's own keymap. [input.md](input.md#keymap-safety) explains
the ranking, and `pyguitest doctor` says which tools you have.

From a script, `gui.keymap_safe` is the read for this: `False` means this
session's route injects below the compositor, so skip or branch rather than
assert on typed text. `gui.type_text(text, allow_keymap_unsafe=False)`
refuses at the call instead.

On X11, characters that need a group switch (AltGr on many layouts) are
typed by holding the server's own group-switch key. If the X server's keymap
has no `ISO_Level3_Shift` or `Mode_switch` key at all, `type_text()` raises
`CapabilityUnsupported` for those characters rather than typing the wrong
ones; adding such a key to the keymap (for example with `setxkbmap`) is the
fix.

## Injected input vanishes on Windows

Three causes, none of which raises anything. `pyguitest debug` reports the first
two; the third is visible only in the symptom.

**The window you are driving is elevated and this process is not.** Windows'
UIPI (User Interface Privilege Isolation) lets the call succeed and drops the
events: the injection reports that it sent them, the target never sees a
keystroke, and nothing anywhere says so — Windows deliberately does not prompt
for this. `pyguitest debug` reports both halves (whether this process is
elevated, and whether the window in the foreground belongs to an elevated
process), and `pyguitest doctor` prints `input to an elevated window` when they
disagree. Start the terminal elevated — Run as administrator — and run the
suite from there; a runner that cannot be elevated has to drive applications
that are not, which is usually the honest arrangement for a test anyway.

**This process is not on an interactive desktop.** A service, a scheduled task
running in session 0, or an ssh session has no window station to draw on:
`windows()` returns nothing and every injection goes nowhere. The symptom is
"no window matches anything" rather than an error. `debug` reports `not on an
interactive desktop` and `doctor` names it, with the fix being to run the suite
from the logged-in session — Windows' own Task Scheduler calls that "Run only
when user is logged on".

**A UAC prompt is up.** The secure desktop takes the screen while a consent
prompt waits, and nothing on the ordinary desktop receives input until it is
answered, so a suite already running looks as though it has hung. This one is
invisible from inside the process, and deliberately so: the window station and
every other probe keep answering exactly as they did, which is why no hint
fires for it and this paragraph exists instead. Answer the prompt and re-run.

## A window will not come to the front on Windows

`activate_window` raises `did not become the foreground window`. Windows only
lets a process take the foreground if it has just had input of its own, or
already holds it, so a script activating a window while something else is in
front is refused by default. pyguitest sends a mouse move of zero distance and
tries once more before giving up, and that is enough where the cause is only
that the foreground lock is held. If it still raises, something is actively
holding the foreground: a person typing, a window that cannot be activated
(`WS_EX_NOACTIVATE`), or an elevated window while this process is not — see
[above](#injected-input-vanishes-on-windows). A *minimized* window is named
separately in the message, because activating never restores one; call
`minimize_window(window, False)` first.

A related trap, since it looks like this one: a modern Windows application
(Calculator everywhere, Notepad and most inbox apps on Windows 11) is a
packaged program behind a stub. `start_app(["calc.exe"])` tracks the stub,
which hands off and exits — measured: `is_running()` False under a live
window, and `terminate()` touching nothing. Launch the application by its
AUMID instead (`start_app(["Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"])`,
the identifier PowerShell's `Get-StartApps` lists, or the
`shell:AppsFolder\` spelling): that goes through `ActivateApplication` and
tracks the application's real process, with its real exit code.

Two caveats stay even then. The first is finding the window. A *UWP-hosted*
packaged app is drawn in `ApplicationFrameHost.exe` rather than in its own
process — Calculator, measured — so `pid=app.pid` matches nothing for those
and `title` is the filter that works. That is not every packaged app: a
full-trust (desktop bridge) one creates its own windows, where `pid=app.pid`
works and is the filter to prefer, since a title can match some other window
carrying the same text. Try `pid=` first and fall back to `title`. To settle
which case an app is in, compare the pid against the window list rather than
reaching for `pyguitest inspect`, which reports roles, names and states and
no pids at all:

```python
app = gui.start_app(["calc.exe"])
print(app.pid, [w.pid for w in gui.windows()])
```

A pid of the app's own among them means `pid=app.pid` will match; an app whose
windows all belong to `ApplicationFrameHost.exe` is the hosted case. The
lifecycle calls act on the real application either way.

The second caveat is that a single-instance packaged app which is *already
running* gets reactivated rather than launched, and `start_app` raises instead
of handing back a process it did not start — stop that instance yourself
first, or drive it by window title. One exception: the check compares the
process's creation time against the moment of the activation, so if Windows
will not report a creation time for it the ownership question cannot be
answered and the activated process is returned as though it had been
launched. Context-manager cleanup then stops an application this session did
not start, so on a Windows build where that read fails, drive single-instance
apps by title rather than by `start_app`.

## `wait_for_process` matches only the program name on Windows

`Session.wait_for_process` `.search()`es your pattern against each process's
**full command line** on Linux, macOS and the BSDs, where `/proc` or `ps`
carries one. The calling script and the processes that started it are left
out, since their own command lines often contain the pattern. Windows carries no command line anywhere the process-list API reaches, so
there the pattern is matched against the **executable's filename alone**:

```python
gui.wait_for_process("notepad")  # ✓ matches "notepad.exe"
gui.wait_for_process(r"manage\.py")  # ✗ matches nothing, then times out
```

Anything naming the program works. Anything depending on an *argument* does
not — most often a script behind its interpreter, where `manage.py` finds
nothing and `python` finds every Python on the machine. There is no error for
this, because from inside the call a pattern that matches nothing looks the
same as a program that has not started yet: it simply times out and returns
`None`.

The reason is a cost, not an oversight. `CreateToolhelp32Snapshot` is fast,
needs no privileges and sees every process including services, but reports only
`szExeFile`. The one API that does carry command lines is WMI's
`Win32_Process.CommandLine`, and reaching it means a `wmic` or PowerShell
subprocess — roughly a second, on *every poll* of a loop that runs every
`interval` seconds. See
[docs/developers/adr-003-windows.md](developers/adr-003-windows.md).

**Nothing else about pids is limited on Windows**, and there are two ways to
get one without matching a name at all. If you started the process, you already
have it:

```python
with gui.start_app(["python", "manage.py", "runserver"]) as app:
    gui.wait_for_idle(app.pid, timeout=30)
```

And if you did not start it, a *window* carries one — usually the better route
in a GUI test, since it identifies the process you are actually driving rather
than the first one with a matching name:

```python
window = gui.wait_for_window("Notepad", timeout=10)
gui.wait_for_idle(window.pid, timeout=30)
```

`wait_for_idle(pid, ...)` never had the command-line limit above — it reads CPU
time through `GetProcessTimes` and only ever wanted a pid. The one caveat on
the window route is `WINDOW_PID`'s own: a Store (UWP) application's toplevel
belongs to `ApplicationFrameHost.exe`, so `window.pid` is the host's rather
than the application's. Where that matters, ask the element tree instead —
UI Automation reports the real process, so `element.pid` is right there. A
packaged app that is *not* UWP-hosted — a full-trust desktop-bridge one —
owns its windows, and `window.pid` is the application's there as usual.

## A window operation returns without error and nothing moves

Distinct from `CapabilityUnsupported` below: that is pyguitest refusing.
This is the compositor accepting a request, answering, and doing nothing —
so the call returns, no exception is raised, and the window stays where it
was.

The case this was written from: Hyprland changed `hyprctl dispatch` to be
parsed as Lua, and the long-standing
`focuswindow address:0x...` form became a syntax error. The daemon replied
with an error *string* rather than failing the request, so
`activate_window`, `move_window`, `resize_window` and `minimize_window` all
became silent no-ops on an otherwise perfect session. Nothing held focus
afterwards, which made every subsequent key press land somewhere else — the
symptom looked like broken input, three layers away from the cause.

pyguitest 0.17.1 and later send the Lua form
(`hl.dsp.focus({ window = "address:0x..." })`), work out which syntax a
daemon wants from its own reply, and raise on any reply that is not `ok` --
`WindowNotFound` for a window the daemon cannot find, `PyGUITestError`
carrying the daemon's text for anything else -- so on Hyprland this
particular silence is gone. They also float a tiled window before moving or
resizing it, since Hyprland answers `ok` to a pixel move of a tiled window
and leaves it in the layout. If you are on an older pyguitest, or on a
compositor that has made a similar change, ask it by hand and read the
reply rather than the exit status:

```sh
hyprctl dispatch focuswindow address:0x...   # "')' expected near 'address'" = the Lua parser
hyprctl activewindow                          # "Invalid" = nothing is focused at all
```

A compositor can also decline to focus anything *while being perfectly
willing to move windows*: if `activewindow` says `Invalid` with a visible
window present, and `hyprctl clients` shows that window at a
`focusHistoryID` other than 0, something which is not a window — a layer
surface such as a bar or launcher — holds keyboard focus, and no window can
take it until that releases. `wait_window_focus` returns False in that
state, and it is worth checking its return value rather than assuming the
request was honored.

## CapabilityUnsupported on a window operation

This is the library working as designed: the desktop you are on does not
offer that operation, and pyguitest refuses to pretend otherwise rather than
doing nothing quietly.

```python
print(gui.report())  # the whole support table for this session
gui.supports(Capability.WINDOW_PLACEMENT)
```

Window control is the area that varies most. GNOME, KDE, sway, Hyprland and
niri each expose a different subset, and Mutter implements neither
foreign-toplevel protocol — which is why GNOME needs the optional
`pyguitest-window-control` extension for the full set. `pyguitest doctor`
says whether it is installed.

**On a Wayland session, an X11 connection is not a second route to window
control.** Moving, resizing, maximizing and closing a window over X11 are
requests to a *window manager*, and what manages X clients on a Wayland
session is the compositor's Xwayland shim rather than a window manager in the
X11 sense. Measured: COSMIC's `Smithay X WM` and niri's `xwayland-satellite`
each advertise `_NET_WM_STATE` and neither `_NET_MOVERESIZE_WINDOW` nor
`_NET_CLOSE_WINDOW`, so pyguitest withholds the operations they do not
advertise — on COSMIC that is placement, resize and close; on niri all four,
since its shim lists the state mechanism without the two maximized states.
A move there used to report success and leave the window where it was.

So `CapabilityUnsupported` on `move_window` is the expected answer on those
desktops even with a real X11 connection in the composite, and it is not a
sign the connection is broken. GNOME's own Xwayland is the counter-example
and advertises all of them, as do real X11 managers (Mutter/Muffin,
Metacity/Marco), so nothing changes on a genuine X session. `gui.report()`
names the member serving each capability, and the ones withheld are simply
absent from the table.

Write against the capability rather than the desktop name:

```python
if gui.supports(Capability.WINDOW_PLACEMENT):
    gui.move_window(window, 100, 100)
else:
    ...  # skip the test, or take a different route
```

## `geometry()` reports a position nowhere near the window

Confirmed live on **GNOME's XWayland specifically**: `move_window()` visibly
moves the window to the right place, and a `geometry()` call immediately
after reads back a position nowhere near it.

The working hypothesis is that Mutter's XWayland integration does not keep
the decoration-frame position it reports over X11 in sync with where the
window actually renders — the same mechanism `xdotool` and `wmctrl` read, so
they are affected identically. It is one diagnostic session on one machine,
not an independently confirmed root cause.

Practical advice: treat `geometry()` results as suspect on GNOME's XWayland,
and do not build a test on reading a position back after setting it. Under a
native X11 session and on other compositors this does not apply. Full write-up
in [validation.md](validation.md#known-caveat-geometry-on-gnomes-xwayland).

## `geometry()` is a few dozen pixels off between two sessions on GNOME

With the pyguitest GNOME Shell extension enabled, a plain `connect()` answers
`geometry()` from the extension, which reports the window's **visible frame**
(Mutter's `get_frame_rect()`). The `x11` backend answers for the same window with
the **client** window in root coordinates. The two differ by the server-side
title bar on an X11 application, and by the invisible drop-shadow margin on a
client-side-decorated GTK3 or libadwaita one.

Measured on GNOME Shell 51.0 with a GTK3 window under XWayland (2026-09-30):

| session | `geometry()` of the same window |
|---|---|
| `connect()` | `(470, 135, 980, 737)` |
| `connect(backend=["x11", "atspi"])` | `(470, 172, 980, 700)` |

The window is not moving: 37 pixels is the title bar. Anything that measures a
window-relative offset in one session and applies it in the other lands that far
off. pyguitest-recorder is the case that found it: it records through the X11
provider, and a generated script's bare `connect()` replays through the
extension's, so every coordinate click came out 37 pixels too high — and, on
that window, onto the tab strip instead of the field.

Until the two answer alike, pin the session that measured: name the providers
explicitly, input backend first (see
[the XTest consent note](input.md#xtest-on-gnome-asks-for-consent-and-list-order-decides-who-injects)).

```python
gui = pyguitest.connect(backend=["input", "x11", "atspi"])
```

With that, recorded sessions replayed here reproduced the original exactly: the
application's own event log and final state were identical. Which rectangle
`geometry()` means is a property of the backend answering, and it is not yet the
same across them.

## An element's coordinates are nowhere near its window

On a **native Wayland client**, AT-SPI reports element extents in the
window's own coordinates rather than the screen's — and pyguitest passes them
on as screen coordinates, because the guard that withholds them applies to a
session with no XWayland at all, and GNOME and KDE both run XWayland. So on
an ordinary Wayland desktop `extents()` answers confidently and wrongly for
every native client.

Measured on GNOME Shell 51.rc, one GTK3 window at `(510, 183, 900, 747)`:

| client | `extents()` of its `Open` button |
|---|---|
| the same app through XWayland | `(516, 183, 71, 46)` — screen coordinates, inside its window |
| the same app running natively | `(32, 23, 71, 46)` — outside its own window |

What makes it dangerous is that nothing disagrees with it:
`element_at(67, 46)` *returns that button*, because AT-SPI hit-tests in the
same wrong space, so every containment and corroboration check passes. A
click computed from those numbers lands near the top-left of the screen.

Affected: `extents()`, `element_at()`, and `Element.double_click()`, which
locates by rectangle. **Not** affected: `focus()`, `set_text()`, `select()`
and the rest, which perform an accessible action and use no coordinates —
and `Element.click()` wherever the element publishes an action; spell that
`click(via="action")` on Wayland, since a plain `click()` falls back to the
rectangle on an element that publishes none, which puts it back in the
affected set. Prefer the action paths on Wayland — they are the better style
anyway. `Session.geometry()` is unaffected too; it reads the
compositor, not AT-SPI.

Detail, and why the fix is not a simple one, in
[validation.md](validation.md#known-caveat-element-geometry-on-native-wayland-clients).

## `wait_for_window` hands back a window with no position yet

On native Wayland a window can be listed before Mutter has placed it, and
`geometry()` then answers `(0, 0, 0, 0)` — a well-formed value, not an error,
so arithmetic on it silently produces a point at the screen's origin.
Measured on GNOME Shell 51.rc at about 0.3s wide; the same application
through XWayland never showed it, having a frame rect from its first
appearance. `app_id` and `pid` can likewise still be empty on the snapshot
`wait_for_window` returns.

`focus_window()` already waits for the geometry to stop changing, which
covers it; so does waiting for the value yourself:

```python
window = gui.expect_window(app_id="org.gnome.TextEditor")
gui.focus_window(window)  # waits for it to settle
gui.wait_until(lambda: gui.geometry(window) != (0, 0, 0, 0))
```

## Pointer and key-state reads look stale

`pointer_position()`, `is_key_pressed()` and `is_button_pressed()` work on
X11 and Windows, and `pointer_position()` on macOS too. No Wayland compositor
allows reading global input state, by design: it is what a keylogger reads.

Under **XWayland** they exist and answer, but only for X's world, and where
they cannot answer they return **the last value they had rather than an
error**. Measured on GNOME Shell 51.beta: commanded over an X surface, the
pointer query matched to within rounding; commanded over a native Wayland
surface, it went on reporting the previous position indefinitely. Key state
is accurate only while an X client holds focus.

A stale coordinate is a well-formed answer, so this fails silently — a test
asserting on it fails somewhere else entirely, or passes for the wrong
reason. Trust a tier-6 read under XWayland only when you know an X client is
under the pointer or holding focus. On a real X11 session none of this
applies. Detail in
[validation.md](validation.md#known-caveat-the-tier-6-queries-under-xwayland).

## Focus assertions never match anything

`focused()`, `assert_focused()` and `assert_tab_order()` depend on the
desktop publishing per-widget keyboard focus to the accessibility bus. Some
do not.

GNOME does publish it: `focused()` searches the active window's application
first, so it finds the focused widget rather than the shell's own window,
which also claims focus (measured on GNOME Shell 51.rc with GTK3 and GTK4
clients). A desktop where only a toplevel ever claims focus makes
`focus_tracking_works()` return `False`. Probe before relying on them:

```python
if gui.focus_tracking_works():
    gui.assert_focused(name="Email")
```

`pyguitest debug` reports the same probe. Note this does not affect
`active_window()`, which reads a different mechanism and stays correct.

## On GNOME, clicks work but typing and Tab do nothing

The signature: on a GNOME (Mutter) Wayland session, buttons and checkboxes
respond, but typing into a field, `tap_key("Tab")` and anything that needs a
specific widget to hold keyboard focus silently has no effect — no
exception, the field just stays empty. It reads as broken input, and the
keyboard layout is a red herring (it happens on a plain `us` layout).

The cause is almost always that the **pyguitest-window-control GNOME Shell
extension is installed and enabled but not loaded in this session**. Without
it, pyguitest cannot activate a native-Wayland window, so the window never
takes real keyboard focus and keys land nowhere, while clicks keep working
because those go through AT-SPI actions, which need no focus. (Measured on
Ubuntu 26.10 / GNOME Shell 51, 2026-10-17.)

Confirm it:

```sh
gnome-extensions info pyguitest-window-control@pyguitest.local
```

`State: INACTIVE` with `Enabled: Yes` is this problem. GNOME activates
extensions only at login and GNOME 45+ removed the runtime reload, so
`gnome-extensions enable` does nothing until you **log out and back in** (on
X11, restart the shell: `Alt+F2`, `r`). After the relogin it should read
`State: ACTIVE`. `pyguitest doctor` names this case directly and tells you to
log out rather than to reinstall. The extension's own
[README](../gnome-shell-extension/README.md) has the install and activation
detail.

## The clipboard reads back empty

The failure mode worth knowing: on the portal backend, `set_clipboard()`
hands the portal **no bytes**. It declares ownership and then has to answer a
`SelectionTransfer` signal once per paste, from a GLib loop on a daemon
thread. When that answering machinery does not run, nothing raises — the
clipboard simply reads as empty to every application.

Check with a *separate process*, not with `get_clipboard()` in the same one:

```sh
xclip -selection clipboard -o     # X11 / XWayland
wl-paste                          # native Wayland
```

The write path is confirmed working on GNOME Wayland (a real `xclip` in
another process pasted back exactly what was written). If yours reads empty,
capture `pyguitest debug` output and the clipboard tools it lists —
`ToolClipboardBackend` and the portal backend fail in different ways, and
which one you are on decides the fix. See
[validation.md](validation.md) for what has been measured on which desktop.

## Screenshots fail, or contain the wrong thing

**A window screenshot includes what is on top of it.** There are two
mechanisms and the difference is visible in the image: where a backend
serves `WINDOW_CAPTURE` the window's own pixels are read — its X11 drawable,
`PrintWindow` on Windows, `screencapture -l` on macOS, COSMIC's own toplevel
source, or the GNOME Shell extension's own actor — so anything stacked over
it is absent; everywhere else, the Linux tools that have no per-window mode
among them, the rectangle is looked up and cut out of a full-screen capture,
which includes whatever covers it.

On macOS both of those routes need the **Screen Recording** grant, and a
denied grant fails *successfully* — `screencapture` exits 0 and writes a
uniformly black image, for a window and for the screen alike — so a
`PermissionRequired` naming the grant and the interpreter is raised before
the tool runs instead. Grant it under System Settings > Privacy & Security >
Screen Recording, to the binary `pyguitest doctor` reports as the one this
run is using. macOS's per-window capture is `screencapture -l`, and a live run
on macOS 26.7 measured what it returns: the rectangle `geometry()` reports
(the drop shadow is left out with `-o`, which this package passes), the
window's own pixels with anything covering it absent, and a window hanging off
the edge of a display whole rather than clipped. The one failure that cannot be
detected is a window that has **closed since its id was read** — the tool exits
0 and writes a black image of the right size, so nothing distinguishes it from
a window that is genuinely black. Re-read the window's geometry before
capturing it if the window may have gone.

```python
gui.supports(Capability.WINDOW_CAPTURE)  # True = the native, un-occluded path
```

**Capture failed entirely.** Capture needs either a tool, a portal, or the
X11 backend. `pyguitest doctor` reports which are available and
[install.md](install.md#how-capture-picks-a-path) explains the order they are
tried in. Portal capture raises a consent dialog, which — dismissed — looks
like failure.

**On macOS, a system dialog appears asking to "bypass the system private
window picker and directly access your screen and audio"**, naming
`com.apple.sshd-session` or whatever process is actually capturing, with
Allow and Open System Settings as the only choices. This is a separate,
session-level consent gate on top of the Screen Recording grant under System
Settings > Privacy & Security — seen even after that grant is already on —
and nothing in this package can preflight or answer it: a human has to be
present to click one of the two buttons. It has only been seen, not
deliberately provoked, so which capture call triggers it is not yet
narrowed down — see
[validation.md](validation.md#macos-closing-four-open-items-on-the-same-machine-2026-09-27)
for what is confirmed. An automated script capturing screenshots on a Mac
over SSH should expect this prompt at least once and cannot dismiss it
itself.

## Template matching is slow, or times out

**`locate_image` searches the whole desktop, and that is what it costs.**
Matching is a subimage search over every pixel of the haystack, so its runtime
tracks the *area searched* and not the template — a 16×16 button and a 200×200
one cost the same. Measured live on Windows 11 build 26200 against the `winget`
install of ImageMagick 7.1.2-31: 480×270 took 5.07s, 800×600 took 9.15s,
960×540 took 15.08s, and 1920×1080 took **51.35s**. Nothing is wrong with any
of those numbers; there is simply a lot of image between 4K and a button.

**Pass `within=`.** `gui.locate_image("icon.png", within=window)` looks the
window's rectangle up through `WINDOW_GEOMETRY` and searches only that
rectangle, so one window is a fraction of a desktop rather than the whole of
it — and it removes the chance of matching an identical control in a different
window. The match still comes back in screen coordinates, so the result clicks
without the window's own offset being added back on.

```python
window = gui.find_window("Text Editor")
match = gui.locate_image("save-icon.png", within=window)
gui.move_mouse(match.x + match.width // 2, match.y + match.height // 2)
gui.click()
```

**The time limit scales with the search.** The subprocess budget is derived
from the area searched (`area × 40µs`, at least 15s and at most five
minutes), and a timeout error names the budget it used, e.g.
`timed out after 83s`.

**Why Windows is the slow one.** ImageMagick's fast path for a subimage search
is its FFTW delegate, which a distro build or Homebrew's usually has and the
`winget` package does not — `magick -list delegate` is the check, and `fftw`
simply will not appear in the output on a build without it. On such a build
every search runs the slow path at 20–40µs per pixel, which is where those
numbers come from. Installing a build with FFTW is the fix for a full-screen
search; `within=` is the fix that needs no install.

**`magick` alone is enough, and is all Windows gives you.** `IMAGE_LOCATE` is
served by `compare`, by `magick`, or by both — `magick compare` and `magick
identify` are the same two operations under ImageMagick 7's dispatcher — so the
install the [Windows table](install.md#on-windows) names needs no legacy
command line added. `pyguitest doctor` reports which of the two it found, and
`IMAGE_LOCATE` is listed as missing only when neither is on `PATH`.

## `connect()` raises BackendUnavailable

A plain `connect()` never raises it: when nothing can drive the session it
returns a session with no capabilities, and `pyguitest` reports them all as
missing. `BackendUnavailable` comes from naming a backend —
`connect(backend="portal")`, say — that cannot be built here, and its message
says why: a missing library, a refused consent dialog, no display server (a
bare SSH session), or a container that cannot reach the host's buses and
sockets.

```sh
pyguitest debug     # says which of $DISPLAY, $WAYLAND_DISPLAY, the buses
                    # and the sockets it could see, and whether it is
                    # running inside a Flatpak or container
```

Container and Flatpak sandboxes change what every other probe sees, which is
why `debug` reports the sandbox explicitly rather than leaving you to infer
it from a wall of `False`.

## A test passes locally and fails in CI

Almost always a capability difference rather than a timing one. The runner
has a different display server, usually no compositor, and none of your
desktop's optional pieces.

Put this in the job and keep it as an artifact:

```sh
pyguitest debug --json > pyguitest-debug.json
```

Then compare it against the same file from your machine. The three usual
answers: the runner has no accessibility bus (so every element query fails),
no capture path, or no input permission. [recipes.md](recipes.md#running-in-ci)
covers the three arrangements that do work.

## Which tool to reach for

| Question | Command |
|---|---|
| What can this desktop do? | `pyguitest` |
| What should I install to unlock more? | `pyguitest doctor` |
| What do I paste into a bug report? | `pyguitest debug` (`--json` for a file) |
| What is there for my script to match on? | `pyguitest inspect --window "..."` |
| What would porting this Perl script involve? | `pyguitest migrate script.pl` |

All of them also work as `python3 -m pyguitest …`, for when the
`pyguitest` script is not on `PATH`. From a source checkout, install it
first (`pip install .`) or run with `PYTHONPATH=src`.
