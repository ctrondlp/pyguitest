# Glossary

The words this project leans on, defined once. Each entry says what the word
means *here* — a few have looser meanings elsewhere — and links the page that
owns the detail. The same vocabulary is used by
[pyguitest-recorder](https://github.com/ctrondlp/pyguitest-recorder) and
[python-libei](https://github.com/ctrondlp/python-libei).

**Accessibility (AT-SPI, UIA, AX).** The layer a toolkit publishes its
widgets through for assistive technology — AT-SPI on Linux and the BSDs, UI
Automation on Windows, the Accessibility API on macOS. It is the first place
pyguitest looks, because a control found there is found by what it *is*
(role) and what it is *called* (name), which survives the window moving,
the theme changing, and the layout being redesigned. What an application
publishes is up to the application — [testable-guis.md][testable-guis] is
written for its developers.

**Element.** One node of the accessibility tree: a button, a text field, a
menu item. `gui.button("OK")`, `gui.element(role=..., name=...)` and
`gui.elements(...)` return elements. Distinct from a **window**, which is the
compositor's or window system's object — an element lives inside an
application's published tree, a window is what the desktop manages.

**Element automation.** Driving an application through its elements — the
accessible action first, coordinates only as a fallback — as opposed to
driving it by synthesizing input at screen positions.

**Role / name.** The two halves of finding an element: the role is the kind
of control (`push button`, `check box`, `combo box` — AT-SPI's vocabulary is
canonical, and the other platforms' names are mapped into it), and the name
is the label its developer gave it. `docs/api.md` lists the role constants.

**Backend.** One mechanism for one slice of the work: `atspi` for elements,
`x11` for an X display, `uinput` for in-process input injection, `cosmic`
for COSMIC's own window protocols, and so on.
[install.md](install.md#what-each-backend-needs) tables what each one needs.

**Member / composite.** A session is usually several backends at once —
elements from one, injection from another, capture from a third. Each
backend in that assembly is a *member* of the *composite*, and
`backend.providers()` reports which member serves which capability.
[developers/structure.md](developers/structure.md#backend-registry) has the
registry and priorities.

**Opt-in backend.** One a plain `connect()` never selects, because
constructing it can raise a consent dialog — `portal`, `eiinput`,
`portalcapture`, `inputcapture`. Naming it, as in
`connect(backend="eiinput")`, is how you ask.

**Capability.** One thing a session may or may not be able to do —
`Capability.WINDOW_PLACEMENT`, `Capability.SCREEN_CAPTURE` — declared by the
backend that serves it and asked about with `gui.supports(...)`. Grouped
into **tiers**; tier 6 is the readback set (pointer position, key state and
friends) that only X11, `win32` and partly `macos` can serve, because
Wayland removed those on purpose.

**Session type: X11, XWayland, native Wayland.** *X11* is a real X server
owning the whole display. *XWayland* is the X server a Wayland compositor
runs for its X clients — X11 tools work there, but they see only X clients
and only their half of the desktop. *Native Wayland* clients are invisible
to X11 entirely. Which one you are on decides most of what a session can
do; `pyguitest debug` reports it.

**Compositor / window manager.** The program that owns the desktop. On
Wayland the compositor (Mutter, KWin, COSMIC, sway, Hyprland, niri) is also
the display server, and window control goes through whatever interface it
chooses to offer. On X11 the window *manager* is a separate client, and the
four EWMH window operations (move, resize, maximize, close) are requests it
must advertise in `_NET_SUPPORTED` before pyguitest will claim them.

**Input injection.** Synthesizing pointer and keyboard events into the
session — the write direction, and what `click()`, `type_text()` and
`send_keys()` do. [input.md](input.md) covers every route and its
permissions.

**Input capture.** The *read* direction: receiving the user's own real
input, which is a different mechanism and a different permission model from
injection — the two are never interchangeable here. In pyguitest it exists
only as the opt-in `inputcapture` backend (the pointer position at a
screen-edge crossing); desktop-wide capture for recording is
pyguitest-recorder's job.

**Keymap-safe.** An injection route that types *characters* rather than key
positions, so `type_text("café")` arrives as written on any keyboard
layout. `uinput` and `ydotool` inject scancodes below the layer that knows
the layout and are keymap-*unsafe*; `gui.keymap_safe` is the per-session
answer. [input.md](input.md#keymap-safety) explains the ranking.

**Portal (xdg-desktop-portal).** The desktop's consent-brokered D-Bus
services. Three matter here: **RemoteDesktop** grants input injection (the
`portal` and `eiinput` backends negotiate it), **Screenshot** grants capture
(`portalcapture`), and **InputCapture** grants input *capture*
(`inputcapture`). Each raises a consent dialog unless a persisted grant is
restored, which is why their backends are opt-in.

**libei / EIS.** The emulated-input protocol Wayland compositors adopted:
the application speaks libei, the compositor speaks EIS, and the
RemoteDesktop portal brokers the connection. The `eiinput` backend rides it
through [python-libei](https://github.com/ctrondlp/python-libei).

**uinput.** The kernel's device for synthesizing input below the
compositor, onto the real seat. Needs `/dev/uinput` access, is
keymap-unsafe, and on several Wayland compositors its *pointer* events are
dropped while keyboard events arrive — measured, not assumed
([install.md](install.md#the-pointer-on-wayland-measured-rather-than-assumed)).

**Extras.** The pip install options — `[atspi]`, `[x11]`, `[uinput]`,
`[eiinput]`, `[windows]`, `[macos]`, `[dev]`. None is required; each adds
the dependencies one backend family needs.

**Validation.** Not one thing: [validation.md](validation.md#the-states-a-claim-can-be-in)
keeps a ladder from *implemented* through *unit-tested* and *live-session
tested* up to *non-vacuously proven*, and its entries say which rung they
stand on. "Tested" in these docs means a rung on that ladder, not a green
checkmark.

**Recorder.** [pyguitest-recorder][recorder], the sibling package that
captures a real session and writes the pyguitest script for it. Generated
scripts are plain pyguitest source and do not need the recorder to replay.

**Torture test.** [pyguitest-torture-test][torture], the deliberately
hostile Qt and GTK4 fixture the fleet validation drives — hundreds of named
widgets, each interaction verified against the fixture's own status bar.

[recorder]: https://github.com/ctrondlp/pyguitest-recorder
[torture]: https://github.com/ctrondlp/pyguitest-torture-test
[testable-guis]: https://github.com/ctrondlp/pyguitest-recorder/blob/main/docs/testable-guis.md
