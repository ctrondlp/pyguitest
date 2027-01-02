# Injecting pointer and keyboard input

Input is the one area where the mechanism you get decides what your typing
actually produces, so it is worth knowing which one you are on. In rough
order of preference: `eiinput` (keymap-safe, needs libei), the `wdotool` /
`wtype` CLI tools (keymap-safe; `wdotool` wherever the RemoteDesktop portal
answers, `wtype` on wlroots and COSMIC), `xdotool` and XTest (keymap-safe
too, but needs an X connection, so X11 or XWayland -- and under XWayland it
reaches only that session's X clients, never its native Wayland ones), then
`uinput` and `ydotool` (keymap-*unsafe*).

None of those is a choice on Windows or macOS, where there is no uinput and no
X server to type through: `win32` sends Unicode through `SendInput` and
`macquartz` posts it through `CGEventKeyboardSetUnicodeString`, so both are
keymap-safe by construction and neither needs a daemon or a group membership.
[On Windows](#on-windows-virtual-keys-scan-codes-and-unicode) and
[on macOS](#on-macos-key-legends-and-one-collision) are the details, including
the key spellings that differ from X11's.

What has and has not been exercised against a real desktop is recorded in
[validation.md](validation.md).

## XTest on GNOME asks for consent, and list order decides who injects

Measured on GNOME Shell 51.0 (Mutter 51.0, `xdg-desktop-portal-gnome` 51.0,
Xwayland 24.1.13) on Fedora 45, 2026-09-30. With the `x11` backend named
*before* the input backend --

```python
# x11 first: XTest injects
pyguitest.connect(backend=["x11", "atspi", "input"])
```

-- every `move_mouse()`, `click()`, `type_text()` and `tap_key()` made
`xdg-desktop-portal-gnome` raise a **Remote Desktop** dialog, "Allow Remote
Interaction", with *Cancel* and *Share*. The script did not stop: it carried on
with focus held by a dialog, so anything it typed next was not going to the
application. Listing the input backend first, or using a plain `connect()`, raised
none, because there uinput ranks above `x11` and does the injecting:

```python
# uinput injects; x11 answers for windows
pyguitest.connect(backend=["input", "x11", "atspi"])
```

In an explicit list the earlier name wins a capability both can provide, and
`x11` can provide input as well as windows, which is easy to forget when it was
named for its window list. If you name `x11` to get window geometry, name the
input backend ahead of it. The prompt is the compositor's, not pyguitest's, and
the answer to give an unexpected one is *Cancel*: nothing here needs the remote
interaction it grants. What was not established is whether an event is delivered
before the prompt is answered; the runs that raised it were stopped.

## uinput: `/dev/uinput` permissions

Injection through uinput needs one more step than the rest, because
`/dev/uinput` is root-only by default. Install the input packages for your
distribution (`pyguitest doctor` names them, or see
[install.md](install.md)), then:

```sh
sudo usermod -aG input $USER        # put yourself in the 'input' group
```

**On Fedora that is not sufficient on its own**, and the failure is silent:
`/dev/uinput` ships as `root:root` mode `0600`, so it grants the `input`
group nothing and joining that group changes nothing. Confirm with
`ls -l /dev/uinput` — if it is not `root input` / `crw-rw----`, add a udev
rule so the node is group-accessible:

```sh
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
    | sudo tee /etc/udev/rules.d/99-uinput.rules
sudo udevadm control --reload-rules
```

`static_node=uinput` matters: `/dev/uinput` is created when the module loads
rather than by a hotplug event, so permissions have to be applied at
module-load time. The rule takes effect on the next boot; to fix the running
node without rebooting, `sudo chgrp input /dev/uinput && sudo chmod g+rw
/dev/uinput` (reloading the module usually fails with "Module uinput is in
use").

Group membership is established at **login** and inherited by every child
process, so opening a new terminal is *not* enough — it inherits the old
set. Either:

```sh
newgrp input        # this shell only, takes effect immediately
```

or log out and back in, which fixes the whole session.

Verify with `id -nG` — **no username**. `id -nG $USER` reads the group
database and will show `input` the moment `usermod` runs, whether or not
your current processes have it, which is misleading. The check that actually
matters is whether Python can open the device:

```sh
python3 -c "import os; print(os.access('/dev/uinput', os.W_OK))"
```

`pyguitest doctor` performs exactly that test.

## ydotool: the daemon and its socket

`ydotool` is the alternative to python3-evdev and also packaged, but it
needs a `ydotoold` daemon running; python3-evdev needs no daemon.

Fedora's `ydotool` package ships `ydotool.service`, which runs `ydotoold` as
**root** with no arguments. ydotoold defaults to a fixed socket at
`/tmp/.ydotool_socket` (deliberately outside any one user's runtime dir, so
a root daemon and non-root clients *can* share it) — but it creates that
socket `root:root` mode `0600`, so nothing but root can actually open it
yet:

```sh
sudo systemctl enable --now ydotool   # starts the daemon; socket is still root-only
ls -la /tmp/.ydotool_socket           # confirm: srw-------. 1 root root
```

Running the client under `sudo` "works" but is not the fix — it just runs
*pyguitest itself* as root, which loses `DISPLAY`/`WAYLAND_DISPLAY`/
`DBUS_SESSION_BUS_ADDRESS`/`XDG_RUNTIME_DIR` (your desktop session lives on
those) unless painstakingly reconstructed with `sudo -E`. The actual fix is
to have the daemon create the socket group-owned by `input` and
group-writable, the same group already used for `/dev/uinput` above:

```sh
sudo systemctl edit ydotool
```

Paste this and save (empties the packaged `ExecStart=` first, since systemd
appends by default rather than replacing it):

```ini
[Service]
ExecStart=
ExecStart=/bin/sh -c 'exec /usr/bin/ydotoold --socket-own=0:$(getent group input | cut -d: -f3) --socket-perm=0660'
```

```sh
sudo systemctl daemon-reload
sudo systemctl restart ydotool
ls -la /tmp/.ydotool_socket           # now: srw-rw----. 1 root input
```

One more mismatch: the `ydotool` *client* does not default to
`/tmp/.ydotool_socket` at all — it looks in `$XDG_RUNTIME_DIR/.ydotool_socket`
(`/run/user/<uid>/.ydotool_socket`), which is a different default from the
daemon's, on the ydotool build Fedora ships. Point the client at the socket
the daemon above actually created:

```sh
echo 'export YDOTOOL_SOCKET=/tmp/.ydotool_socket' >> ~/.bashrc
```

(open a new shell, or `source ~/.bashrc`, for it to take effect). With both
of those in place — group membership on the socket, and the client pointed
at where the daemon actually listens — `ydotool` works with no `sudo`.

## Keymap safety

uinput and ydotool both go through `/dev/uinput`, which injects *below* the
compositor, so the session's active keyboard layout is applied to whatever
you type. On a US layout that is invisible; on AZERTY or Dvorak,
`type_text("Hello")` produces different characters. `type_text` warns, and
`type_text(..., allow_keymap_unsafe=False)` refuses outright — use that in
any suite that asserts on typed content.

**Ask before you type: `gui.keymap_safe`.**
`supports(Capability.TEXT_ENTRY)` answers whether this session can type at
all, which on these routes is genuinely yes. It cannot answer whether what
arrives is what you wrote, and that is two separate limits: the layout above
applies to ASCII as much as anything else, and characters outside ASCII have
no key position at all — in-process `uinput` raises for those, while
`ydotool` passes the string to the tool, which inspects nothing and reports
success, so they are dropped or mistyped with no error. Do not rely on an
exception to catch this. `keymap_safe` is the read for that fork, and False
is a fact to branch on rather than a defect to route around:

```python
if not gui.keymap_safe:
    self.skipTest("typed text is layout-dependent on this session")
gui.type_text(name)
```

`allow_keymap_unsafe=False` is the other way to spend the same answer —
refuse at the call rather than check beforehand.

Among the CLI tools, the only keymap-safe option on GNOME is
[wdotool](https://github.com/cushycush/wdotool), which speaks libei through
the RemoteDesktop portal and needs no group membership. No distribution
packages it yet, so it has to be built from source. On sway and Hyprland,
`wtype` is keymap-safe and packaged; it does **not** work on GNOME or KDE,
whose compositors lack the protocol it needs.

**On COSMIC, `wtype` types but does not send named keys.** Measured there:
its typing reaches an application, while `wtype -k Return` exits zero and
nothing receives it. So from 0.23.0 `wtype` keeps `TEXT_ENTRY` on COSMIC and
gives up `KEY_EVENT`, and the `uinput` backend beside it serves keys instead
— which means COSMIC wants the `uinput` extra installed for anything that
presses a key rather than typing text, and `pyguitest` (run with no
subcommand) shows the two capabilities served by different members.
wlroots compositors are unaffected: the same call works on sway and
Hyprland, which is why this is scoped to the one compositor rather than
taken off the tool.

`pyguitest doctor` prints whichever of these apply to your machine.

**Typing returns before the application has read the keys.** If a script types
and at once focuses another field, the last characters can land in the second
one. Set `connect(event_delay=0.05)`, which `type_text` pays once after the
text, or check the value with `gui.expect_value(...)` before moving on. On KDE
Wayland a modifier pressed right after an ordinary key waits up to 30 ms, since
KWin would otherwise apply it to the key before.

### On Windows: virtual keys, scan codes and Unicode

None of the above applies there, and the reason is that Windows has three ways
to inject a keystroke where Linux has the one this ranking is about:

| Route | What it sends | Follows the active layout? |
|---|---|---|
| `KEYEVENTF_UNICODE` | one UTF-16 code unit, virtual-key field zero | no — the system synthesizes the keystroke |
| virtual key | a `VK_*` code | yes |
| scan code | a physical position, `KEYEVENTF_EXTENDEDKEY` where it is one | yes |

`Win32Backend` injects through `SendInput` in plain `ctypes`, with no
comtypes and no daemon ([adr-003-windows.md](developers/adr-003-windows.md)
has the design). `type_text` uses **the Unicode route**, which is keymap-safe
by construction because it never consults the active layout — and needs no
daemon, group membership or consent prompt. There is nothing for `doctor` to
warn about here, and `allow_keymap_unsafe` is accepted and ignored.

One key is built differently from X11: `&` is **not a key of its own**.
Windows forms AltGr from Ctrl plus the right Alt key, so an `&(...)` group
presses both, and releases both. It is the whole AltGr chord and needs no
Ctrl added to it. An application watching the keyboard sees Ctrl go down as
well, which is also what it sees from a physical AltGr key. When what you
want is the third-level *character*, prefer `type_text()`: the Unicode route
produces it without touching the layout at all. `#` needs no such care — it
is the Super/Windows key here exactly as it is everywhere else
(`VK_LWIN`); see [the key table](api.md#key-names). One spelling that
deliberately does *not* change: `type_text("~")` types a tilde, though
Windows' own SendKeys dialect reads `~` as Enter.

`press_key` and `send_keys` name a key by its virtual key, and each event
also carries the scan code the active layout gives that key, with
`KEYEVENTF_EXTENDEDKEY` set for the extended keys (the right-hand modifiers,
the navigation cluster, keypad Enter). Windows fills in neither on its own,
and applications that read them — a browser's `KeyboardEvent.code`, for one —
would otherwise see the wrong key or none.

The Windows trap is not keymaps but privilege: see
[troubleshooting.md](troubleshooting.md#injected-input-vanishes-on-windows).

### On macOS: key legends, and one collision

None of the ranking above applies on a Mac either, and for the same reason it
does not on Windows: `macquartz` types through
`CGEventKeyboardSetUnicodeString`, so `type_text` never asks what layout is
active, and `allow_keymap_unsafe` is accepted and ignored rather than refusing.

A plain `connect()` composes `macquartz` along with the element and window
backend, so input needs nothing named:

```python
gui = pyguitest.connect()
```

It was opt-in until 0.23.0. Composing it asks for nothing — the PostEvent
*request* is behind `connect(backend="macquartz", backend_options={"request":
True})` — and the capability is reported only where the preflight says the
grant is already there.

Injection needs the **PostEvent** grant (`kTCCServicePostEvent`), not
Accessibility, although System Settings lists it in the same pane, Privacy &
Security > Accessibility. It is granted by hand, against the application that
launched the process. Over SSH there is no such application; the grant then
attaches to the SSH session's own identity (`sshd-keygen-wrapper`), and
injection works once that entry has been granted Accessibility.

Reading the pointer back needs no grant: `pointer_position()` is a single
`CGEventGetLocation` read. `sync()` is not available: `CGEventPost` reports
nothing about what was consumed, so `INPUT_SYNC` is absent.

Chords are the part that has to be rewritten, because a Mac names a key after
the legend printed on it where X11 names the modifier:

| X11 keysym | macOS key | Why |
|---|---|---|
| `Super_L` / `Super_R` | `command` / `rightcommand` | named after the legend on the key |
| `Alt_L` / `Alt_R` | `option` / `rightoption` | as above |
| `Control_L`, `Control_R`, `Shift_L`, `Shift_R` | `control`, `rightcontrol`, `shift`, `rightshift` | as above |
| `Page_Up`, `Page_Down`, `bracketleft`, `bracketright`, `apostrophe` | `pageup`, `pagedown`, `leftbracket`, `rightbracket`, `quote` | spelling only |
| `BackSpace` / `Delete` | `delete` / `forwarddelete` | a collision, not a spelling difference |

The last row is the trap. Lower-cased, X11's `Delete` is this table's `delete`,
which on a Mac is the key labeled **delete** — the one X11 calls `BackSpace`.
Telling them apart is why the lookup is case-sensitive, so a chord written with
the wrong spelling plays back the wrong key instead of failing loudly.
Everything else is matched case-insensitively and needs no translation:
`Return`, `Tab`, `Left`, `F5`.

The one modifier with no Mac equivalent at all is `&`. On X11 it is
`ISO_Level3_Shift` and under uinput the right Alt key; a Mac has neither, and
`macquartz` offers exactly `^` (control), `%` (option), `+` (shift) and `#`
(command). So `send_keys("&(q)")` — which the recorder emits for an AltGr
chord, and which a Linux-authored script spells the same way — is **refused**
rather than approximated. It used to type a literal ampersand into the focused
application and report success, because the character tables have `&` as
shift-7: a silent change of meaning, in the direction that quietly edits a
document instead of pressing a chord.

Which exception comes back is a deliberate distinction, and the same one
`send_keys` documents everywhere:

| What you asked for | What comes back |
|---|---|
| A name that is not a key at all — a typo, a Windows-only spelling | `ValueError`: the string itself is wrong |
| A real key in the portable vocabulary that this desktop lacks — `Insert`, `Scroll_Lock` | `CapabilityUnsupported`: the string is fine and the desktop cannot serve it |
| A `send_keys` modifier sigil this backend has no key for — `&` on a Mac | `CapabilityUnsupported`, naming the sigils it does offer |

Collapsing them into one type is what the split fixes. A caller catching
`CapabilityUnsupported` to fall back to another route is right to, and should
not have that swallow its own typos; a caller catching `ValueError` on bad
syntax should not have a missing key land there.

The keypad is addressable by name (`kp_0`…`kp_9`, `kp_add`, `kp_subtract`,
`kp_multiply`, `kp_divide`, `kp_decimal`, `kp_enter`, `kp_equal`), along with
`clear` — the key where a PC keyboard has Num Lock — and `section`, the key an
ISO Mac keyboard carries beside the left shift. The media and browser keys
have no virtual key code on a Mac, so they answer `CapabilityUnsupported`. `{CAP}` and `{HEL}` resolve
here as they do elsewhere, to `capslock` and `help`.

## Media, browser and input-method keys

The media and browser keys go by their X names — `XF86AudioMute`,
`XF86AudioRaiseVolume`, `XF86AudioLowerVolume`, `XF86AudioPlay`,
`XF86AudioStop`, `XF86AudioPrev`, `XF86AudioNext`, `XF86Back`, `XF86Forward`,
`XF86HomePage`, `XF86Mail`, `XF86Search` and `XF86Favorites` — in
`press_key`, `release_key` and `tap_key`, on every backend except
`macquartz`. The spelling with an underscore (`XF86_AudioMute`) works too.

The input-method keys (`Kanji`, `Henkan`, `Muhenkan`, `Hiragana_Katakana`,
`Zenkaku_Hankaku`, `Kana_Lock`, `Eisu_toggle`, `Hangul`, `Hangul_Hanja`) are
recognized names everywhere, but only a desktop whose keyboard has the key can
press it. Elsewhere they raise `CapabilityUnsupported`, never `ValueError`.

## `eiinput`: keymap-safe input over libei

`connect(backend="eiinput")` — opt-in — covers what `portal` deliberately
cannot: absolute pointer motion, via
[libei](https://libinput.pages.freedesktop.org/libei/) rather than the
portal's own D-Bus methods, using
[python-libei](https://github.com/ctrondlp/python-libei) for the bindings.
Unlike `portal`'s `NotifyPointerMotionAbsolute`, this needs no PipeWire
stream and no ScreenCast consent — verified live (2026-08-26, GNOME 50) by
enumerating every device the seat offers, with and without a ScreenCast
source selected: identical either way, absolute-pointer region included.

Installing what it needs: the native `libei` and `libeis` libraries from
your distribution (`libei libeis` on Fedora and openSUSE, `libei1 libeis1`
on Debian/Ubuntu, `libei` on Arch), then the bindings:

```sh
pip install 'pyguitest[eiinput]'   # or: pip install 'python-libei[portal]'
```

The two halves are separate on purpose: `python-libei` is pure ctypes and
its wheel carries no `.so`, so pip installs the bindings and the
distribution supplies the library they load. `liboeffis` is not needed; the
RemoteDesktop session is negotiated over D-Bus by python-libei's
`libei.portal` module, which (unlike `oeffis_create_session()`) can pass
`persist_mode` and `restore_token`. The extra requires python-libei 0.8.5 or
newer and pulls in PyGObject, which that module needs. `libeis` is only
needed to run `tests/test_eiinput_libei.py`, not at runtime.

This is the only backend here that is **keymap-safe by construction**.
`Device.keyboard_key()` takes a raw Linux keycode and the compositor
interprets it through the very keymap it handed the client, so `xkb.py`
compiles that keymap and looks the answer up rather than guessing: on a
French AZERTY layout `type_text("a")` presses the physical Q key, where
`uinput`'s hardcoded US table types "q". Typing is refused outright if no
keymap could be read (guessing is exactly the failure being avoided), and a
character the active layout cannot produce raises rather than pressing
something approximate.

### The two-pointer trap

Relevant if you write libei code of your own: **one seat resumes two
pointer devices**, `virtual pointer` (relative) and `shared virtual absolute
pointer` (absolute, with a region), as separate `DEVICE_RESUMED` events, the
relative one first in every run observed. Taking the first device to resume
yields one whose `pointer_motion_absolute()` logs a libei warning and does
nothing, with no exception. pyguitest waits for the absolute device.

## `portal`: input through xdg-desktop-portal

`connect(backend="portal")` — deliberately not part of automatic detection
at all; see [Backend registry](developers/structure.md#backend-registry) —
talks to `org.freedesktop.portal.RemoteDesktop` for keyboard and pointer
button/scroll injection, with every method transcribed from the actual
portal XML rather than assumed. It is the furthest out of the backends; see
[validation.md](validation.md) for exactly how far it has been driven.

### Avoiding repeat consent dialogs

There is no way to skip the dialog the *first* time — that first click is
the portal's actual security boundary, not something pyguitest sits in front
of. What the protocol *does* support is not asking again: `SelectDevices`
takes a `persist_mode` option (`2` = "permissions persist until explicitly
revoked"), and once a session is approved under that mode, `Start()`'s reply
carries a `restore_token`. Passing that token back into a later
`SelectDevices` call lets the portal recognize the previously-approved
session and skip straight to `Start()` — the same mechanism every
screen-sharing and remote-desktop app uses to avoid re-prompting on every
launch, not a bypass of it. Each successful restore returns a token in its
own `Start()` reply, and the caller must save that one in place of the old:
the portal is free to answer with a different token, and code that keeps
reusing the original would eventually present a stale one. (Measured
2026-09-01 on GNOME: the same token comes back on every restore. That is one
portal's behavior, not a guarantee to rely on.)

This is implemented, on both `portal` and `eiinput`, and is opt-in: a plain
`connect(backend="portal")` sends neither option and prompts every time, so
nothing starts persisting behind your back. Ask for it explicitly, and save
the token that comes back:

```python
gui = connect(
    backend="portal",
    backend_options={
        "persist_mode": 2,  # PERSIST_UNTIL_REVOKED
        "restore_token": saved,  # None on the first run
    },
)
save_it_yourself(gui.backend.restore_token)  # save every run; replaces `saved`
```

Forcing an input backend by name gives you *only* that backend, and neither
`portal` nor `eiinput` can find an element or list a window. To get both in
one session, name both — the options are then keyed by backend, and the
token is read off that member:

```python
gui = connect(
    backend=["eiinput", "atspi"],
    backend_options={"eiinput": {"persist_mode": 2, "restore_token": saved}},
)
save_it_yourself(gui.backend.member("eiinput").restore_token)
```

If `connect()` fails *after* the dialog was approved, the exception carries the
new token, so the next run need not ask again. That needs python-libei 0.10.0
where the failure was the portal's own last step:

```python
try:
    gui = connect(backend="eiinput", backend_options=options)
except PyGUITestError as exc:
    if exc.restore_token:
        save_it_yourself(exc.restore_token)
    raise
```

pyguitest deliberately never writes the token anywhere itself — see the
caution below for why that is your decision rather than the library's.

**Caution:** a `restore_token` is a standing grant of keyboard and pointer
injection to whatever presents it — treat it as a credential, not a
convenience flag. It is scoped to the requesting app and kept in the
portal's own permission store (`$XDG_DATA_HOME/flatpak/db`, per the
[xdg-desktop-portal wiki](https://github.com/flatpak/xdg-desktop-portal/wiki/The-Permission-Store)),
where the user can revoke it independently of your code (KDE Plasma 6.5+ has
a dedicated Application Permissions settings page for this; on other
desktops it is the portal-permission-store contents or, for a
Flatpak-packaged caller, `flatpak permission-reset`). Don't request
`persist_mode=2` on a shared or multi-tenant machine without telling whoever
clicks Allow what they are persisting, and don't build automation that
clicks the dialog *for* the user — that would defeat the reason it exists.
`persist_mode=1` (app-lifetime only) or `0` (default, no persistence, one
dialog per run) are the lower-privilege choices when repeat-prompt annoyance
is not worth the standing grant.

For CI or other headless runs where no user can click anything at all,
`xdg-desktop-portal` ships fake portal backends for its own test suite that
answer `Start()` with no UI — appropriate only inside a sandbox you control,
never pointed at a real user's session. That is the same boundary
python-libei's `eis.Eis.create_for_fd()` already draws for testing without a
portal at all, and the boundary `tests/test_portal_dbusmock.py` works
inside.

## Scrolling: detents, and which way is up

`scroll(dx, dy)` counts **wheel detents** — one notch of a physical
wheel — and `dy` positive scrolls **up**, `dx` positive scrolls right.
The same on every backend.

Neither half was free, because the mechanisms underneath disagree:

| | Units | `dy > 0` |
|---|---|---|
| X11, xdotool, wdotool | buttons 4–7, clicked `abs(dy)` times | up |
| uinput, ydotool | `REL_WHEEL` | up |
| portal | `NotifyPointerAxisDiscrete` | **down** |
| eiinput | `scroll_delta` — logical **pixels** | **down** |

So `scroll(0, 3)` used to mean three notches on four backends and three
*pixels* on `eiinput`, in the opposite direction on two of them. The
X11 reading won on numbers and on lineage — this package is the successor
to an X11 module — so `eiinput` now sends `scroll_discrete` (120 units to
the detent) and both it and `portal` negate `dy`. Horizontal needed no
fix: positive is right in both conventions.

## Motion between the two points

`move_mouse()` teleports. One event goes out and the pointer is simply
somewhere else, which is all a click needs and not enough for anything that
watches the pointer on the way:

- **Drag-and-drop.** GTK and Qt both arm on the press and begin the drag only
  once motion afterwards crosses a threshold. Press, teleport, release is not
  a drag — it is a click at the destination.
- **Hover.** Enter/leave crossings, tooltips, hover-reveal buttons,
  drop-target highlighting. A teleport *into* a widget does cross into it; a
  teleport *through* one never happens.
- **Velocity.** Kinetic scrolling, flick gestures and gesture recognizers all
  derive speed from event timestamps.
- **Approach.** Hot corners and pointer barriers fire before arrival.

`glide()` sends the same move as a stream of events on a wall-clock schedule,
and `drag()` wraps a press and a release around one:

```python
gui.move_mouse(120, 400)
gui.glide(600, 400, duration=0.3)  # ~36 events over 300ms

gui.drag((120, 400), (600, 400))  # press, glide, release

gui.glide(600, 400, via=[(300, 120)])  # routed over the toolbar on the way
```

`duration` is wall-clock seconds and `rate` the points per second, so the two
give `duration * rate` events; 120 Hz by default, which is in the range of a
real mouse without flooding a backend that pays per event. Each pause is
computed against the moment the glide began rather than the end of the last
one, so a backend with real per-event cost — `eiinput` frames and pumps its
socket every time — loses that cost from the pauses instead of adding it to
the total. The session's `event_delay` is charged once for the whole gesture,
not once per point.

### Where the path starts

Wayland has no pointer readback: `POINTER_QUERY` is tier NO_PATH on every
compositor, and only an X connection answers it. So a `Session` remembers
where it last *sent* the pointer and interpolates from there. A hand on the
physical mouse invalidates that; pass `start=(x, y)` where it matters, and
note that `drag()` always takes its start explicitly. With no history and no
readback, `glide()` raises rather than assuming `(0, 0)` — a drag from the
wrong corner does not fail, it succeeds at something else.

Under XWayland the readback deserves the same suspicion as no readback at
all. X answers only for the pointer over an X surface; over a native Wayland
window it returns the last position it knew, with nothing to mark it stale
([validation.md](validation.md)). A glide falling back to that read starts
from the wrong place and runs anyway — the one outcome the raise above
exists to avoid. Where both are live, prefer an explicit `start`.

### On natural-looking paths

The route is straight unless `via` names waypoints. Randomised, natural-looking
wobble — Bézier control points and Gaussian jitter — is a bot-detection
evasion technique, and there is nothing on this side of the compositor looking
for it. In a test suite it buys only flakiness: a path that varies run to run
is a click that occasionally grazes a tooltip and lands somewhere else.

The non-straight path that *is* worth having is a deliberate one, which is
what `via` is for — crossing a particular widget on the way, or holding the
angle a GTK submenu's navigation triangle wants to keep the parent menu open.
Both are reproducible. `ease` is available for the rest of the argument (a
callable from a fraction in [0, 1] to one, clamped) and is off by default,
because constant velocity is what a flick test wants: an ease-out decelerates
into the target, and a flick released at zero speed does not throw.

`move_mouse_naturally()` is the deliberate exception, and the word doing the
work is *seeded*: a minimum-jerk speed ramp, an arch on every leg, a slow
drift and an overshoot that corrects back onto the target — all drawn from a
generator seeded, by default, from the move itself. So the same move is the
same events every run, which is what the objection above is actually about.
It is for a region that reacts to being crossed, and for a take that has to
look performed.

## Typing to a human rhythm: `type_text_naturally()`

The same argument, one device over. `type_text()` sends every character with
the same gap after it, and that even stream is the right shape for filling in
a form and the wrong one for two cases:

- **A field that reacts to the timing and not only to the result.** A search
  box that debounces on a timer, an autocomplete that fires between
  keystrokes, a validator that runs per character. A flat gap either never
  trips them or trips them identically every time, and neither is what a
  person does.
- **A take that has to look typed** — a demo, a screen recording, an insert
  for film or TV, where even keystrokes read as a script however good the
  text is.

```python
gui.type_text_naturally("Hello, how are you?")
gui.type_text_naturally(query, wpm=35, drift=0.35)  # slower, more uneven
gui.type_text_naturally(line, typos=0.04, seed=7)  # mistakes, repeatably
```

`wpm` is the rate — words per minute at the standard five characters to the
word, defaulting to 52, the mean of the largest published keystroke sample
there is (Dhakal et al., CHI 2018, 136 million keystrokes). Three terms then
shape the time around that mean, and they are separate because they are
visible separately:

| Term | Default | What it does |
|------|---------|--------------|
| `rhythm` | `1.0` | The gaps the text and the fingers make unavoidable: longer at word, clause and sentence boundaries, longer again when one finger makes both keystrokes, shorter on a doubled letter or when the hands alternate. |
| `drift` | `0.2` | The rate itself waxing and waning in slow swells across the passage — the thing an even stream most obviously lacks. |
| `jitter` | `0.35` | Lognormal scatter on each individual gap, which is what makes a rhythm ragged rather than breathing. |

The three multiply and are then scaled to the duration asked for, so **the
mean rate stays what you set while the instantaneous rate moves around it**.
Measured over a 160-character passage at the default 52 WPM: 52.3 WPM
overall, with twenty-character windows running between 45 and 63.

`typos` is the fourth, and it is **off by default** where
`move_mouse_naturally`'s `overshoot` is on. An overshot pointer passes over a
pixel and comes back, invisible to the application. A typo is not: the field
genuinely holds the wrong character until the Backspace lands, so a
per-keystroke listener sees it, and a `maxlength` that truncates the slip
leaves the Backspace eating a character that was meant to stay. Switch it on
for a take; think first for a test.

`seed` is the same promise as the pointer's: left alone it comes from the text
itself, so typing the same string twice gives identical gaps. `latency` is the
reaction time before the first keystroke and defaults to the session's
`event_delay`; `pause` adds one hesitation part-way through, at a word
boundary, because a hand that stops to think stops between words.

A backend with real per-character cost is the honest limit. Each gap is slept
against the moment the first keystroke went out, so that cost comes out of the
gaps rather than being added to the total — but a backend slower per character
than the rate asks for cannot be made to keep up by arithmetic, and the
rhythm flattens towards as-fast-as-it-goes. `xdotool`, `wtype` and `ydotool`
spawn a process per call; a lower `wpm` is the answer there, not a shorter
gap.

## Knowing the input arrived: `sync()`

Every GUI script grows a `time.sleep()` after injection, and every one of
them is a guess — too short and the test is flaky, too long and the suite
crawls. `Capability.INPUT_SYNC` replaces the guess with an answer:

```python
gui.click()
gui.sync()
assert gui.element(name="Saved")
```

`eiinput` is the one backend that can offer it, because libei has a real
round trip — `ei_new_ping()`, answered by a `PONG` event. The reply cannot
be sent before EIS has read past everything queued ahead of the ping, so
receiving it proves the compositor consumed this session's events rather
than merely that the socket accepted them. `ei_new_ping` arrived in
libei 1.4, but 1.4.0 itself is refused (it can
[crash on teardown](install.md)), so in practice this needs libei 1.5 or
newer; where the call is missing the capability is withheld rather than
faked.

**What it does not prove**, and the distinction is the whole point of
trusting it: the *compositor* has the events. Whether the application under
the pointer processed them, laid out, or repainted is a separate question,
and `gui.wait_until(lambda: ...)` on the state you actually care about is
what answers it. `sync()` removes one source of flakiness underneath that,
not all of them. There is no protocol anywhere in this stack that reports
"the client repainted" — see `docs/developers/wayland-audit.md`.

Returns `True` once confirmed and `False` on timeout, matching
`wait_for_window` and the rest of the wait family; it raises
`CapabilityUnsupported` where no backend can round trip, rather than
quietly returning `False` and handing back the false confidence it exists
to remove.

## Reading the pointer on Wayland: `wait_for_pointer_activation()`

Every other capability in this section injects. `Capability.INPUT_CAPTURE`
is the one that reads: the opt-in `inputcapture` backend
(`connect(backend="inputcapture")`) negotiates
`org.freedesktop.portal.InputCapture`, needs `python-libei[portal]>=0.8.5`
(the `eiinput` extra also covers it), and offers exactly one operation:

```python
gui = pyguitest.connect(backend="inputcapture")  # a real consent dialog
position = gui.wait_for_pointer_activation(timeout=30.0)
if position is not None:
    x, y = position
    ...
```

**This is not `pointer_position()`, and could not honestly be spelled that
way.** X11's version answers synchronously, any time it is called; this
can only ever answer at the moment the compositor decides to divert input
here, which happens when a real user's pointer physically crosses a
screen edge `wait_for_pointer_activation` set a barrier on. There is no
way to trigger that on demand, so the call can legitimately block for as
long as `timeout` allows waiting for someone to do that — and once it
happens, **every physical or logical pointer, keyboard or touch device the
compositor chose to divert stops reaching the desktop at all** until this
method reads the answer and releases it, which it does as its very next
step, before anything else runs. Returns `None` on timeout rather than
raising — matching every other `wait_for_*` method here — since nobody
moving the pointer there in time is the ordinary outcome, not an error.

Call this only when that trade is genuinely wanted. It is not a drop-in
replacement for a synchronous position read, and composing it into an
automatic `connect()` would let a caller who never asked for it divert
their own input by surprise — which is exactly why the backend is opt-in
and never auto-selected, the same rule `eiinput` and `portal` follow.

**Live-validated on 2026-09-12** — on GNOME Shell 51.rc/Wayland; see
`docs/validation.md` for the run. `Activated` arrives and carries a
`cursor_position`, so a timeout is no longer the outcome to expect *for a
deliberate edge crossing on that compositor with Mouse Integration off*.
The method still returns `None` whenever no activation arrives, and that
remains the ordinary answer for a barrier nobody crossed. What has
not changed is who can check it: verifying it needs a user who has
deliberately accepted that their own input will be diverted, not merely
someone who clicked Allow on a dialog, so
`examples/_inputcapture_validate.py` is still written for that person to run
themselves — and the Mouse Integration note below is part of making it work,
not only part of injecting input.

## When injected input appears to do nothing

**Check your environment before suspecting the backend.** On a VirtualBox
guest, *Mouse Integration* slaves the guest pointer to the host's mouse via
an absolute "VirtualBox USB Tablet" device, continuously overriding anything
injected inside the guest — libei, uinput and ydotool alike. Symptoms are
confusing: clicks land and hover fires, but the cursor never visibly moves.
Turn it off with **Input → Mouse Integration** (Host+I).

The same setting decides whether `wait_for_pointer_activation()` can fire at
all. Its barriers run along the screen edges, and with Integration on the
guest's pointer *is* the host's mouse: once the host's own cursor leaves the
VM window there is nothing left to report, so the guest never sees an attempt
to leave the screen and a barrier there has nothing to fire on. Push at an
edge for as long as you like and nothing happens — the same symptom, from the
same cause, as an injected event being overridden. The first live activation,
on 2026-09-12, was made with Integration off.

Two more checks worth running:

```sh
sudo libinput debug-events --device /dev/input/eventN   # do the events reach libinput?
loginctl seat-status seat0                              # is the device on your seat?
```
