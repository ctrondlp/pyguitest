"""Element automation, adapting dogtail.

dogtail is the established AT-SPI automation framework -- Red Hat's, used for
GNOME QA and still maintained. It already solves accessible-tree search,
predicates, retry-on-stale and action dispatch, so this module is an adapter
that maps dogtail's model onto the Capability interface, not a reimplementation.

This is the layer the audit put first: it needs neither the window geometry nor
the input permission that the other backends fight over, and it behaves the same
under X11 and Wayland -- the only backend with no per-compositor matrix.

One honest limitation. AT-SPI reports element coordinates via the Component
interface, but under a pure Wayland session a client does not know where it sits
on screen, so screen-relative extents are unreliable. WINDOW_GEOMETRY is
therefore declared only where those coordinates can be trusted.
"""

import contextlib
import functools
import io
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
from enum import Enum
from typing import TYPE_CHECKING, Any, NoReturn

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    BackendCallTimeout,
    BackendUnavailable,
    CapabilityUnsupported,
    ElementGone,
    ElementNotActionable,
    ElementNotFound,
    PyGUITestError,
    WindowNotFound,
)
from ..roles import Role, canonical_role, spellings
from ..session import SessionType
from .base import (
    GUIBackend,
    SharedElement,
    Window,
    click_by_pointer,
    focused_last,
    numeric_value,
    rect_contains,
    require_click_route,
    resolve_click_route,
)
from .base import matches_text as _matches_text

__all__ = [
    "AtspiBackend",
    "Element",
    "a11y_bus_probe",
    "a11y_bus_reachable",
    "available",
]


class _ProbeTimedOut(Exception):
    """One of the probe's subprocesses ran out of time.

    Carried as an exception rather than folded into "no address" because the
    two mean opposite things to the caller: a missing address sends libatspi
    on to the next source, while a question that timed out leaves this probe
    unable to say the address libatspi *will* use is safe. See the timeout
    rule in `a11y_bus_probe`.
    """


_AF_UNIX: int | None = getattr(socket, "AF_UNIX", None)
"""The Unix-socket address family, or None on a platform that has none.

CPython does not define `socket.AF_UNIX` on Windows, and naming it raises
`AttributeError` from inside `_address_connectable` -- which `except OSError`
does not catch, and which `pyguitest debug` would hit on any Windows box with
`AT_SPI_BUS_ADDRESS` set or an X server's `DISPLAY` in the environment, since
`_debug_data` asks this question on every platform.

Read through `getattr` into the family itself rather than kept as a `hasattr`
flag beside a bare `socket.AF_UNIX`, which is what this was. typeshed
declares `AF_UNIX` for every platform *except* win32, so naming it under a
flag mypy cannot follow is a failure of this package's own `mypy` gate on
Windows -- where mypy reads the host platform, so it is every run there --
and on no other platform. One value answering both "is it there" and "what
is it" leaves the runtime guard and the type check saying the same thing.

Not borrowed from `ipc._AF_UNIX`'s `getattr(..., -1)` default, because -1
does not degrade the way that reads: it is CPython's "use the default"
sentinel, so `socket.socket(-1, SOCK_STREAM)` succeeds and hands back an
AF_INET socket, and connecting *that* to a path string raises TypeError
rather than the OSError the caller treats as "nothing there"."""

_A11Y_BUS_TIMEOUT = 5
"""Seconds to wait for the accessibility-bus probe. Short because it runs
inside connect(): a probe that hangs would hang every session, and what it
waits for is a local round trip -- a D-Bus call, or `xprop` reading one
property off a display."""

_A11Y_BUS_ANSWERED = False
"""Memoized *positive* answer from a11y_bus_probe; a no is never cached.
Caching one would leave a process that started before its desktop did with
AT-SPI permanently unavailable, for a reason nothing reports -- and the
probe is a subprocess or two whose failing case fails immediately."""

_WAYLAND_COORDS = (
    "AT-SPI screen coordinates are unreliable in a pure Wayland session; "
    "a client is not told where it is on screen"
)
"""Why the coordinate capabilities are withheld, shared by all three calls
that can be refused for it so the three cannot drift apart."""

_MAX_DEPTH = 24
"""Descent limit for element_at, so a cyclic accessible tree cannot spin
forever. Deep enough for any real widget hierarchy; a tree that has not
bottomed out by here is malformed, and the node reached is still a truthful
answer, just not the deepest one."""

_OVERLAY_ROLES = ("popup menu", "menu", "tool tip")
"""Roles a toolkit opens as their own rendering surface, logically nested
under the control that opened them rather than exposed as a sibling of the
frame. `_open_overlay_at` looks for one of these, open, to correct
`_descend`'s answer when the frame's own point query cannot see it."""

_OVERLAY_SURFACE_ROLES = ("popup menu", "tool tip")
"""The overlay roles that ARE the floating surface, not just under one.

`_ascent` counts these as crossing an overlay even when they are the asked
node itself: a popup menu's or tool tip's own rectangle is the overlay's
box in the overlay's space, exactly as unplaceable as its items'. `menu`
is deliberately absent because the role is ambiguous on its own: GTK uses
it both for the menubar SLOT that opens a popup -- whose rectangle is in
the window's plane and composes correctly, measured live on GNOME, KDE and
COSMIC, where the wayland capture check aims the opener by its extents and
the menu opens -- and for a context-menu surface hanging under an ordinary
control. `_ascent` tells them apart by the parent: under a menu bar the
slot composes, anywhere else the asked `menu` counts as the surface. The
popup hangs UNDER the slot, so everything inside it still crosses `menu`
as an ancestor and refuses."""

_APPLICATION_ROLE = "application"
"""The role of the node every toplevel hangs off -- what `_window_frame`
stops under when no ancestor carries a window role at all."""

_MAX_DECORATION = 160
"""How far, per axis, a toolkit's own size for a toplevel may differ from
the compositor's before the two rectangles are taken to describe different
windows. Decorations are the whole of the difference where they describe
the same one -- a client-side shadow the toolkit counts and the compositor
does not (52px on GNOME's Adwaita, 40 on COSMIC, 90 on a GTK3 file chooser
under KDE), or a server-side titlebar the compositor counts and the toolkit
does not (28 on KDE Breeze, 36 on COSMIC, 40 on Mutter) -- all measured,
none anywhere near this. Past it, the source's window is one of the
application's *other* toplevels, and placing against it would put every
control in the wrong window; see `_source_rects`."""

_SHADOW_PROBE_CHILDREN = 8
"""How many of a toplevel's direct children `_shadow_margins` reads before
settling on a margin. GTK3 publishes two or three (titlebar, content box);
the bound keeps an unusual toplevel from costing a bus round trip per child."""


def _gi_component():
    """`Atspi.Component`, the class a Component-interface call is cast through.

    Used when `queryComponent` -- a camelCase alias PyGObject adds on some
    builds, not a GI-native method -- does not exist. See `_extents` for
    where this was found and confirmed live (PyGObject/at-spi2 2.56, Debian
    13).
    """
    import gi

    # `require_version` before the import, not after: without it
    # PyGObject loads the typelib unversioned and warns, and a *later*
    # clean `from gi.repository import Gio` in another backend then
    # dies with "metaclass conflict" -- which that caller reports as
    # "PyGObject is not installed", nowhere near the real cause.
    # Reproduced in one process: touching this helper first made the
    # portal backend unusable for the rest of the run.
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    return Atspi.Component


def _gi_coord_types():
    """`Atspi.CoordType`, the enum both coordinate-space constants come from.

    For when `pyatspi` itself is what is unavailable (see `_pyatspi`), not
    just `queryComponent`: the values are the same underlying C enum's.
    """
    import gi

    # `require_version` before the import, not after: without it
    # PyGObject loads the typelib unversioned and warns, and a *later*
    # clean `from gi.repository import Gio` in another backend then
    # dies with "metaclass conflict" -- which that caller reports as
    # "PyGObject is not installed", nowhere near the real cause.
    # Reproduced in one process: touching this helper first made the
    # portal backend unusable for the rest of the run.
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    return Atspi.CoordType


def _gi_atspi():
    """The `Atspi` module itself, for `DBUS_INTERFACE_ACTION`.

    Same `require_version`-before-import rule as the helpers above; see
    `_gi_component` for what breaks without it.
    """
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    return Atspi


def _gi_dbus():
    """`(Gio, GLib)`, for dispatching an accessible action asynchronously.

    Same rule again, and it matters most here: this is the one helper that
    imports `Gio`, which is exactly the import `_gi_component`'s comment
    records dying with "metaclass conflict" when an unversioned `Atspi`
    got loaded first.
    """
    import gi

    gi.require_version("Atspi", "2.0")
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    return Gio, GLib


def _gi_screen_coords():
    """`Atspi.CoordType.SCREEN`, the constant `pyatspi.DESKTOP_COORDS` names."""
    return _gi_coord_types().SCREEN


def _gi_window_coords():
    """`Atspi.CoordType.WINDOW`, the constant `pyatspi.WINDOW_COORDS` names.

    The coordinate space `_placed_extents` reads in: relative to the
    element's own toplevel. The one GTK4 fills in -- it answers (0, 0) in
    SCREEN for every node it owns, on X11 and Wayland alike, measured on
    4.24 across seven desktops, while WINDOW carries each node's real
    offset within its window. GTK3 and Qt answer WINDOW and SCREEN
    identically on Wayland (both window-relative, since the client is
    never told where it is), and on X11 answer WINDOW relative to the
    client window, which is what makes one placement rule work for all
    three; see `_client_inset`.
    """
    return _gi_coord_types().WINDOW


def _at_point(coords, node, x, y):
    """The child of `node` at a screen point, or None.

    Bounded like every other direct AT-SPI round trip in this module --
    `element_at` walks every application on the desktop, calling this once
    per node descended into, so an unbounded hang here would be the
    widest-blast-radius version of the same failure `_run_bounded`'s own
    docstring describes.
    """

    def _call():
        try:
            return node.queryComponent().getAccessibleAtPoint(x, y, coords)
        except AttributeError:
            return _gi_component().get_accessible_at_point(node, x, y, coords)

    return _run_bounded(_DEFAULT_CALL_TIMEOUT, _call)


def _can_drive_a_pointer(session) -> bool:
    """Whether `session` can click the pointer at an element's rectangle.

    The precondition for `_click_by_coordinate`'s first rung, asked of the
    session's own capabilities rather than discovered by trying and catching:
    all three are needed, because that rung reads the element's rectangle
    (`ELEMENT_GEOMETRY`), moves the pointer to it (`POINTER_MOVE`) and clicks
    (`POINTER_BUTTON`), and a session missing any of them has dogtail's own
    click as its only coordinate route.

    False for no session at all -- an element taken straight from a backend --
    and for a `supports()` that raises, which is a session answering nothing
    rather than answering no.
    """
    if session is None:
        return False
    try:
        return all(
            session.supports(capability)
            for capability in (
                Capability.POINTER_MOVE,
                Capability.POINTER_BUTTON,
                Capability.ELEMENT_GEOMETRY,
            )
        )
    except Exception:  # noqa: BLE001 - a session that cannot answer cannot point
        return False


def _frame_pid(frame):
    """A toplevel frame's process id, or None.

    The same read `Element.pid` does, duplicated here because `windows()`
    builds `base.Window` objects straight from a raw dogtail node, not an
    `Element`. Not actually particular to frames: the pid belongs to the
    application, libatspi answers it from the application's bus name for
    any node of it, and `_app_coords_trustworthy` leans on exactly that to
    ask a deep child without first walking up to its frame.

    `Window.pid` defaulted to `None` on every window this backend ever
    built, confirmed live (Debian 13, GNOME Wayland, no gnomeshell
    extension): a driver matching `find_windows(title=...)` results against
    a known pid got `None` back every time, so `next((w for w in ... if
    w.pid == app.pid), None)` always missed, and every element search
    scoped `within=` the window that *should* have been found instead fell
    back to searching the whole desktop tree -- find_windows and
    activate_window were never the problem; nothing had ever populated the
    one field that makes matching a window to its process possible at all.
    """
    try:
        # Bounded the same way Element.pid is -- this docstring already
        # says it is the same read, duplicated; the bound needs duplicating
        # along with it. See _run_bounded's own docstring for the hang
        # class this guards against.
        pid = int(_run_bounded(_DEFAULT_CALL_TIMEOUT, frame.get_process_id))
    except BackendCallTimeout:
        raise
    except Exception:  # noqa: BLE001 - an unanswered pid is not an error
        return None
    return pid or None


def a11y_bus_reachable():
    """Whether to let anything import dogtail. True when in doubt.

    The gate `available()` and `AtspiBackend` use. It folds "could not
    ask" into yes on purpose: refusing AT-SPI on a box that may well have
    a working bus is the worse of the two errors. `a11y_bus_probe` keeps
    that third answer for anything reporting rather than deciding.
    """
    return a11y_bus_probe() is not False


def a11y_bus_probe():
    """Whether the accessibility bus answers: True, False, or None.

    None means the question could not be asked -- no `gdbus`, and no `xprop`
    or no display when the session is one that would read the X11 property --
    which is a different line in a bug report from "it answered", and the
    reason this is separate from `a11y_bus_reachable`.

    libatspi does not fail politely when it cannot reach the bus. It calls
    `g_error()`, which **aborts the process**, and `import dogtail.tree`
    reaches that path on the way in: the module builds its `root` at import
    time from `pyatspi.Registry.getDesktop(0)`. So on a session with no
    reachable bus, importing dogtail takes the caller's whole program down
    with a core dump, and no try/except around the import can prevent it.
    Found by running `connect()` inside `scripts/headless-session.sh` --
    exactly where CI would run, and where the a11y bus launcher could not
    be activated.

    The question therefore has to be answered *before* the import, by
    something whose death is not ours -- and what it has to ask about is
    **the address libatspi would itself connect to**, which is not one
    question. `atspi_get_a11y_bus` consults three sources in a fixed order
    and stops at the first that yields an address: `$AT_SPI_BUS_ADDRESS`,
    then the `AT_SPI_BUS` property on the root window of the display (read
    only when `WAYLAND_DISPLAY` is unset), then
    `org.a11y.Bus.GetAddress` on the session bus. It then connects, and
    the connect is what calls `g_error()`. Asking the session bus alone was
    this probe's own bug, twice over: at-spi-bus-launcher outlives the bus
    it launched and goes on answering with that bus's address, so a
    GetAddress that succeeds says the launcher is alive and nothing about
    the bus; and on a session that has a `DISPLAY` and no
    `WAYLAND_DISPLAY` -- exactly what a recording looks like, since
    `scoped_environment` strips `WAYLAND_DISPLAY` -- libatspi never asks
    the session bus at all. Measured on this developer's desktop,
    2026-09-22: the root-window property named
    `$XDG_RUNTIME_DIR/at-spi/bus`, connecting to it was refused, the
    session bus answered a different and live `bus_0`, and this probe said
    True while `Atspi.get_desktop(0)` aborted the process with SIGABRT.

    `gdbus` and `xprop` are subprocesses rather than Gio and Xlib in this
    process for a second reason as well -- see
    `session.toolkit_accessibility`, which shells out for precisely this:
    importing Gio caches the session bus for the life of the process, which
    breaks tests/test_portal_dbusmock.py.

    Only a yes is remembered; see _A11Y_BUS_ANSWERED. A *timeout* answers
    False: the cost of being wrong there is a skipped backend, and the cost
    of being wrong the other way is a core dump.
    """
    global _A11Y_BUS_ANSWERED
    if _A11Y_BUS_ANSWERED:
        return True
    verdict = _bus_verdict()
    if verdict is True:
        _A11Y_BUS_ANSWERED = True
    return verdict


def _bus_verdict() -> bool | None:
    """Whether the address libatspi would use accepts a connection.

    `atspi_get_a11y_bus`'s three sources in its own order, stopping where
    it stops: an address from the environment ends the search for libatspi,
    and so does one off the X11 root window. Nothing else is asked, because
    libatspi would not ask it -- and a probe that answers about a bus
    libatspi never touches is worse than no probe, which is how the abort
    above got through.

    None only when no source could be consulted at all; see
    `_session_bus_verdict`.
    """
    address = os.environ.get("AT_SPI_BUS_ADDRESS") or None
    if address is None and _x11_bus_applies():
        try:
            address = _x11_address()
        except _ProbeTimedOut:
            return False
    if address is None:
        return _session_bus_verdict()
    return _address_connectable(address) is not False


def _x11_bus_applies() -> bool:
    """Whether libatspi would read the X11 root-window property at all.

    The gate is `WAYLAND_DISPLAY` unset and a display to read from, which is
    why one machine answers on one kind of session and aborts on the other:
    an XWayland desktop sets both and never reads the property, and anything
    that unsets `WAYLAND_DISPLAY` -- the recorder's `scoped_environment`,
    a hand-run `env -u` -- swings libatspi onto a property nothing clears.
    Taken from libatspi's source rather than inferred from behavior.

    Which display that is comes from `_x11_display()`, not from `DISPLAY`
    alone: libatspi asks `spi_display_name()`, which prefers
    `AT_SPI_DISPLAY`. Gating on `DISPLAY` being set made the
    `AT_SPI_DISPLAY`-only case -- that variable set, `DISPLAY` unset -- skip
    the property and answer from the session bus, reporting a reachable bus
    while libatspi read the stale property and aborted. That is the exact
    failure this probe exists to prevent, so the gate has to ask the same
    question `_x11_display()` does.
    """
    return "WAYLAND_DISPLAY" not in os.environ and _x11_display() is not None


def _x11_address() -> str | None:
    """The `AT_SPI_BUS` root-window property, or None if it cannot be read.

    libatspi's second source, and the one this probe went blind to. Nothing
    clears the property when the bus it names goes away, so it holds a
    leftover's address as often as a live bus's. `xprop` runs for the same
    reason `gdbus` does: a subprocess whose death is not ours.

    None for every way this can fail, because they mean one thing to
    libatspi -- no address from X11, and so on to the session bus. A display
    it cannot open (`xprop` exits 1) and a property nobody ever set
    (`no such atom on any window.`) are both that, which is why neither is
    answered as a no.
    """
    xprop = shutil.which("xprop")
    display = _x11_display()
    if xprop is None or display is None:
        return None
    try:
        probe = subprocess.run(
            [xprop, "-display", display, "-root", "AT_SPI_BUS"],
            capture_output=True,
            timeout=_A11Y_BUS_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # Not the same as "no property", and the difference decides whether
        # this probe can abort the process. A slow X server still has a root
        # window, and libatspi will still read the address off it -- so
        # falling through to the session bus here would answer confidently
        # about a bus libatspi is never going to touch, which is the exact
        # shape of the bug this rewrite exists to fix. The timeout rule in
        # `a11y_bus_probe` applies: answer no, and pay a skipped backend
        # rather than risk the core dump. `_session_bus_verdict` already
        # separates its two failures the same way.
        raise _ProbeTimedOut from None
    except OSError:
        return None  # no runnable xprop: still an unasked question
    return _address_from_x11(probe.stdout)


def _x11_display() -> str | None:
    """The display whose root window libatspi would read, or None.

    `spi_display_name`'s rule, mirrored because the two halves have to name
    the same display: `AT_SPI_DISPLAY` when it is set, taken as it stands,
    else `DISPLAY` with any screen suffix stripped. An empty one is no
    display at all -- `XOpenDisplay("")` fails -- and libatspi goes on to
    the session bus having read nothing.
    """
    display = os.environ.get("AT_SPI_DISPLAY")
    if display is None:
        display = os.environ.get("DISPLAY") or ""
        colon, dot = display.rfind(":"), display.rfind(".")
        if colon != -1 and dot > colon:
            display = display[:dot]
    return display or None


def _session_bus_verdict() -> bool | None:
    """`org.a11y.Bus.GetAddress` over `gdbus`: True, False, or None.

    libatspi's last source, and the only one that needs no display. None
    means no `gdbus` to ask with, or one on PATH that would not run: a
    question this never got to ask, which is not the same as a no.
    """
    gdbus = shutil.which("gdbus")
    if gdbus is None:
        return None
    try:
        probe = subprocess.run(
            [
                gdbus,
                "call",
                "--session",
                "--dest",
                "org.a11y.Bus",
                "--object-path",
                "/org/a11y/bus",
                "--method",
                "org.a11y.Bus.GetAddress",
            ],
            capture_output=True,
            timeout=_A11Y_BUS_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False
    except OSError:
        return None  # on PATH but would not run: still an unasked question
    if probe.returncode != 0:
        return False
    # An address is not a bus. `org.a11y.Bus` is answered by
    # at-spi-bus-launcher, which survives the bus it launched and goes on
    # handing out that bus's address afterwards -- so GetAddress succeeding
    # says the launcher is alive, and libatspi needs the thing one step
    # further on. Measured on a machine in exactly that state: GetAddress
    # answered `unix:path=/run/user/1000/at-spi/bus`, connecting to it was
    # refused, and `import dogtail.tree` took the process down with SIGABRT
    # -- the abort this probe exists to prevent, waved through by the probe.
    return _address_connectable(_address_from(probe.stdout)) is not False


def _address_from(reply: bytes | str | None) -> str | None:
    """The bus address out of `gdbus call`'s tuple syntax, or None.

    `gdbus` prints a one-element tuple -- `('unix:path=/run/user/1000/at-spi/bus',)`
    -- and the address is the quoted half. None for anything that does not
    parse, which reads as "cannot ask" rather than as a failure.
    """
    if isinstance(reply, bytes):
        reply = reply.decode("utf-8", errors="replace")
    match = re.search(r"'([^']*)'", reply or "")
    return match.group(1) if match else None


def _address_from_x11(reply: bytes | str | None) -> str | None:
    """The bus address out of `xprop -root`'s output, or None.

    One property line -- `AT_SPI_BUS(STRING) =
    "unix:path=/run/user/1000/at-spi/bus"` -- and the address is the quoted
    half. None for everything else, which is the `gdbus` half's rule and
    for the same reason, plus two forms `xprop` has of its own: `AT_SPI_BUS:
    no such atom on any window.` for a property nobody set, and nothing at
    all for a display it could not open. Both leave libatspi without an X11
    address, so both go on to the session bus rather than answering no.
    """
    if isinstance(reply, bytes):
        reply = reply.decode("utf-8", errors="replace")
    match = re.search(r'=\s*"([^"]*)"', reply or "")
    return match.group(1) if match else None


def _address_connectable(address: str | None) -> bool | None:
    """Whether a D-Bus address accepts a connection: True, False, or None.

    None keeps this probe's third answer intact -- an address naming no
    unix socket (tcp, or a form not handled here) is one this cannot check
    cheaply, and "cannot ask" must not become "no". A plain socket connect
    rather than a second `gdbus` run: it answers the identical question at
    no process cost, and unlike importing anything it cannot itself abort.

    **Every** address in the list is tried, not just the first. A D-Bus
    address is semicolon-separated alternatives, and libdbus walks them until
    one connects -- so judging the list by its first entry alone reported a
    dead leading entry as an unreachable bus and refused AT-SPI that libdbus
    would have gone on to reach. False therefore means at least one unix
    address was tried and none accepted; None means none was there to try.
    """
    if not address or _AF_UNIX is None:
        # No AF_UNIX (Windows) means a unix address is one this cannot test,
        # which is the None case rather than a no. Not left to the connect
        # below to discover: `socket.socket(-1, ...)` does not fail, it builds
        # an *AF_INET* socket -- -1 is CPython's "use the default" sentinel --
        # and connecting that to a path string raises TypeError, which
        # `except OSError` does not catch.
        return None
    tried = False
    for entry in address.split(";"):
        for part in entry.split(","):
            key, _, value = part.partition("=")
            if key == "unix:path":
                target = value
            elif key == "unix:abstract":
                target = "\0" + value
            else:
                continue
            tried = True
            try:
                with socket.socket(_AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(_A11Y_BUS_TIMEOUT)
                    probe.connect(target)
                return True
            except OSError:
                break  # this alternative is dead; libdbus would try the next
    return False if tried else None


def _dogtail():
    """Import dogtail, or return None. Never raises on a missing optional dep.

    dogtail logs to stdout while importing -- notably a multi-line complaint
    about gnome-ponytail-daemon. That noise is swallowed so a first run is not
    alarming; it does not mean ponytail is irrelevant here, though -- geometry()
    needs it, and raises a typed error at call time if the daemon is actually
    missing when that is used. Set PYGUITEST_DOGTAIL_LOGS=1 to see the import
    noise.
    """
    # Before the import, not after: see a11y_bus_reachable on why an
    # unreachable bus makes this import fatal rather than raising.
    if not a11y_bus_reachable():
        return None
    quiet = not os.environ.get("PYGUITEST_DOGTAIL_LOGS")
    sink = io.StringIO()
    try:
        with (
            contextlib.redirect_stdout(sink) if quiet else contextlib.nullcontext(),
            contextlib.redirect_stderr(sink) if quiet else contextlib.nullcontext(),
        ):
            try:
                from dogtail import config as dogtail_config

                dogtail_config.config.logDebugToStdOut = False
                dogtail_config.config.logDebugToFile = False
            except Exception:  # noqa: BLE001,S110 - best-effort; the failure is handled here, not propagated
                pass
            # tree alone, deliberately not dogtail.predicate: every search
            # here builds a plain-function matcher (`_build_predicate`),
            # which `Element.find` documents as the replacement for
            # dogtail's predicate objects -- their constructor keyword,
            # dispatch method and role spelling have all moved between
            # dogtail versions. Importing and storing the module anyway
            # left a live-looking `self._predicate` handle inviting the
            # next search feature to be built on GenericPredicate,
            # reintroducing exactly that cross-version breakage.
            from dogtail import tree
    except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
        return None
    return tree


def available():
    """Whether the library this backend needs is importable."""
    return _dogtail() is not None


_NO_DEFAULT = object()
"""Sentinel: `_node_attr` was given no `default`, so a missing attribute
should raise `AttributeError` like a plain attribute access would, not
silently answer some placeholder value."""


def _node_attr(node, attr, default=_NO_DEFAULT):
    """Bounded `getattr(node, attr)` / `getattr(node, attr, default)`.

    Every simple `Element` property below reads one attribute off the
    underlying dogtail node -- `self.node.name`, `self.node.showing`, and
    so on. Each one of those is exactly the shape of call `_run_bounded`
    exists for: ordinarily instant (dogtail caches most of them), but
    confirmed live (GhostBSD, the same session `BackendCallTimeout`'s own
    docstring describes) that `.name`/`.description` specifically can also
    hang completely, not just `find_elements`/`extents`/`get_process_id`.
    Routed through plain `getattr` rather than reimplemented per-property so
    every property gets the same protection without hand-wiring each one.

    An application that dies between two reads surfaces here as a raw
    `GLib.GError` out of the property's bus call -- measured live against a Qt
    fixture dying mid-walk, where it escaped through `Element.role` untyped.
    Translated to `ElementGone` when the message says the peer is gone
    (`_GONE_SIGNATURES`), and to a plain `PyGUITestError` when it says the peer
    is there but did not answer (`_UNANSWERED_SIGNATURES`); every other
    exception passes through unchanged, including `BackendCallTimeout` for a
    call that never returned at all. No liveness read first, unlike the action
    routes: a property read never legitimately blocks on an application-modal
    handler, so a dead-peer answer to one is already decisive.
    """
    fallback = () if default is _NO_DEFAULT else (default,)
    return _element_call(f"reading {attr!r}", getattr, node, attr, *fallback)


def _raise_peer_failure(what: str, exc: Exception) -> NoReturn:
    """Re-raise `exc`, typed where it says the peer is dead or unanswering.

    The one translation `_element_call` applies, shared with the two
    `_perform_action` routes (whose except blocks keep their own
    `_is_no_reply` check first): the next translated signature class is
    added here once, where a copy missed used to leak a raw `GLib.GError`
    from one DoAction path only.
    """
    if _is_gone(exc):
        raise _element_gone(what, exc) from exc
    if _is_unanswered(exc):
        raise _unanswered(what, exc) from exc
    raise exc


def _element_call(what, fn, *args):
    """Run one call on an element's node, bounded, with a dead peer typed.

    `what` names the call in the message. See `_node_attr` for which
    failures are translated and which pass through.
    """
    try:
        return _run_bounded(_DEFAULT_CALL_TIMEOUT, fn, *args)
    except PyGUITestError:
        raise
    except Exception as exc:  # noqa: BLE001 - re-raised typed in _raise_peer_failure
        _raise_peer_failure(what, exc)


_NO_SUCH_INTERFACE = ("no such interface", "no such object path")
"""What a call on an interface the object does not publish fails with.

GTK 4's wording, then Qt's: Qt answers for an interface it does not have as if
the object were not there at all. Qt has no Selection interface before 6.5.
"""


def _action_key(name):
    """An action's name with the spelling differences between toolkits removed.

    Qt publishes `ShowMenu` up to 6.11 and `Show Menu` from 6.12.
    """
    return name.lower().replace(" ", "")


_QT_SELECTION_TOGGLE = "Toggle"
"""The action Qt publishes on every item of a list, table or tree view.

It flips whether the item is *selected*. On a checkable cell it leaves the
check mark alone (measured on Qt 6.11.3 and 6.12.0), so `click()` performing it
on a selected cell deselected the cell. Compared exactly, because GTK3 spells
the action that ticks a check box cell "toggle".
"""

_QT_ITEM_ROLES = (
    Role.LIST_ITEM,
    Role.TREE_ITEM,
    Role.TABLE_ROW,
    Role.TABLE_CELL,
)
"""The roles Qt publishes `_QT_SELECTION_TOGGLE` on; see there."""


def _select_tree_row(node):
    """Select a tree's row through the tree's Table interface; whether it did.

    For Qt, which selects the wrong row through Selection. That interface takes
    a child's index and Qt answers with the row holding the same position
    *within its own parent item*, so a nested item selects one further up:
    "Child A", first under "Parent", selected "Parent". Nothing failed, and
    `select()` reported success. Measured on Qt 6.11.3 (X11) and 6.12.0
    (Wayland); the Table interface selected the row asked for on both.

    False wherever that route is not on offer or fails, which leaves the
    ordinary one and whatever it has to say. GTK calls its own a "tree table"
    and is not asked.
    """
    try:
        parent = node.parent
        if parent is None or parent.roleName != Role.TREE:
            return False
        table = parent.get_table_iface()
        row = table.get_row_at_index(node.get_index_in_parent())
        return row >= 0 and bool(table.add_row_selection(row))
    except Exception:  # noqa: BLE001 - the ordinary route answers instead
        return False


_CHECKABLE_ROLES = frozenset(
    {
        Role.CHECK_BOX,
        Role.RADIO_BUTTON,
        Role.TOGGLE_BUTTON,
        Role.CHECK_MENU_ITEM,
        Role.RADIO_MENU_ITEM,
    }
)
"""Roles that carry a check, radio or toggle state by definition.

What `Element.checkable` falls back to where the toolkit publishes no
`ATSPI_STATE_CHECKABLE`, and many do not: measured on GTK 3.24.52 with
at-spi2-core 2.62.1, a `Gtk.CheckButton` and a `Gtk.RadioButton` publish
ENABLED, FOCUSABLE, SENSITIVE, SHOWING and VISIBLE and nothing else -- no
CHECKABLE, though the state exists in that at-spi2 and `checked` tracks the
widget correctly.

Private, and here rather than beside `Role`'s own WINDOW_ROLES/TEXT_ROLES/
CHOICE_ROLES groups, because those are public: a caller passes them to
`elements(role=...)`. This list is one backend's workaround for one toolkit's
missing state, so publishing it would add API surface -- and a minor version
bump, which the recorder's PROFILE is pinned to -- for an implementation
detail. Worth promoting to `Role` if a caller ever genuinely wants to search
by it.
"""


class Element(SharedElement):
    """One node of the accessible tree.

    Thin wrapper over a dogtail Node. Exposes the subset the Capability
    interface promises, so callers are not coupled to dogtail's API; `node`
    remains reachable for anything this does not cover.
    """

    __slots__ = ("_role", "_session", "node")

    def __init__(self, node, session=None):
        """Wrap one dogtail node, and the session it was found through.

        `session` is set by Session as it hands an element out, never by a
        backend: a dogtail node knows nothing of the session above it, and
        double_click needs one, since the pointer is the session's. Optional
        so that an element taken straight from a backend is still
        constructible -- it simply cannot double_click. Elements made while
        walking the tree inherit it from the one they came from; see parent,
        children and find.
        """
        self.node = node
        self._session = session
        self._role = None

    @property
    def name(self):
        """The element's accessible name, such as a button's label."""
        return _node_attr(self.node, "name")

    @property
    def role(self):
        """The element's accessible role, such as 'push button'.

        Reported as `entry` rather than the raw `text` where at-spi2 has no
        role of its own for a single-line field -- which is every version
        measured on this fleet, 2.56 (Debian 13) through 2.62.2 (Fedora 45),
        so this is the *only* thing that answers `entry` anywhere rather
        than a bridge between two versions. See
        `_is_entry_reported_as_text` for why an EDITABLE-and-not-MULTI_LINE
        state check, not a plain alias, is what tells the two apart, and for
        the version claim that was withdrawn.

        Otherwise normalized through `canonical_role`, so a push button
        reads back as `Role.PUSH_BUTTON` on every at-spi2 version, not
        whichever raw spelling (`"button"` on 2.61.1, `"push button"` on
        2.56) this one happens to use -- the same version difference
        `find_elements(role=...)` already hides on the way in, now hidden
        on the way back out too. A button with a menu reads the same, where
        some builds of Qt say `"push button menu"`. A toplevel reads as
        `frame` where GTK 4.22.1 publishes it as `filler`; see
        `_is_window_reported_as_filler`.
        """
        # Memoized: an accessible's role never changes over its lifetime
        # (a push button stays a push button), so the answer is stable for
        # this wrapper -- and a tree walk reads it repeatedly, once to filter
        # and again per matched element, each read an AT-SPI round trip.
        if self._role is not None:
            return self._role
        raw = _node_attr(self.node, "roleName")
        if _is_entry_reported_as_text(self.node, (Role.ENTRY,), raw):
            self._role = Role.ENTRY
        elif raw == Role.FILLER and _element_call(
            # Through _element_call, not bare _run_bounded: the helper's
            # parent/roleName reads are bus round trips like any other, and
            # an application dying between them must surface as the typed
            # ElementGone every other read in this property raises -- not as
            # the raw GLib.GError no `except PyGUITestError` can hold.
            "reading 'parent'",
            _is_window_reported_as_filler,
            self.node,
            (Role.FRAME,),
            raw,
        ):
            self._role = Role.FRAME
        else:
            self._role = canonical_role(raw)
        return self._role

    @property
    def parent(self):
        """The containing element, or None at the root."""
        parent = _node_attr(self.node, "parent")
        return Element(parent, self._session) if parent is not None else None

    @property
    def children(self):
        """The elements directly inside this one."""
        return [
            Element(child, self._session) for child in _node_attr(self.node, "children")
        ]

    @property
    def visible(self):
        """Whether the element is currently showing."""
        return _node_attr(self.node, "showing")

    @property
    def enabled(self):
        """Whether the element accepts input, rather than being greyed out."""
        return _node_attr(self.node, "sensitive", True)

    @property
    def description(self):
        """The element's longer accessible description, often a tooltip."""
        return _node_attr(self.node, "description", "") or ""

    @property
    def text(self):
        """The element's text content, for text boxes and labels."""
        return _node_attr(self.node, "text", None)

    @property
    def value(self):
        """The numeric value of a slider, spinner, or progress bar, or None.

        The platform fact this has to survive: dogtail's `value` answers
        `False` on anything with no Value interface -- not None, and not an
        error -- so the raw read gave a *bool* for every push button, label
        and window on the desktop. Measured live before the fix: of nineteen
        roles on a GNOME tree and twenty-eight on a KDE one, only `slider`,
        `level bar` and `scroll bar` gave a float and every other role gave
        `False`, while uia and macos both gave None. `value is not None` --
        the guard the `float | None` annotation invites -- was therefore true
        for a push button here and false for one everywhere else.

        The read is this backend's; the shaping is `base.numeric_value`,
        which all three share so that this cannot drift again.
        """
        return numeric_value(_node_attr(self.node, "value", None))

    @property
    def checked(self):
        """Whether a check box, radio button, or toggle is set.

        Reports a real (non-None) boolean for every element, not only the
        checkable ones -- AT-SPI's checked state is just unset elsewhere.
        Read `checkable` first to know whether this value means anything.
        """
        return _node_attr(self.node, "checked", None)

    @property
    def checkable(self):
        """Whether the element has a check box, radio button, or toggle.

        The CHECKABLE state when the toolkit publishes one, and the role when
        it does not. The fallback is not belt-and-braces: GTK 3 publishes no
        CHECKABLE at all. Measured on GTK 3.24.52 / at-spi2-core 2.62.1, a
        `Gtk.CheckButton`'s whole state set is ENABLED, FOCUSABLE, SENSITIVE,
        SHOWING, VISIBLE -- so this read False for every check box and radio
        button on the toolkit most Linux applications are written in, while
        `checked` tracked them correctly all along.

        That made the advice `checked` gives -- and the example in
        `Session.checkbox`'s docstring -- actively wrong: gating on this
        skipped working checkboxes. Falling back to the role only widens the
        answer where the state is absent, so a toolkit that does publish
        CHECKABLE still decides for itself, and no element gains a `checked`
        value it did not already have. Same shape as `expanded`, which reads
        the state set directly because dogtail's own property answers nothing
        useful here.
        """
        if _node_attr(self.node, "checkable", False):
            return True
        return self.role in _CHECKABLE_ROLES

    @property
    def selected(self):
        """Whether a list item, tab, or menu item is currently selected.

        Same caveat as `checked`: this is a real boolean everywhere, not
        only on selectable elements. Read `selectable` first.
        """
        return _node_attr(self.node, "selected", None)

    @property
    def selectable(self):
        """Whether the element can be a list item, tab, or menu selection."""
        return _node_attr(self.node, "selectable", False)

    @property
    def expanded(self):
        """Whether a tree item or similar disclosure control is open.

        dogtail wires `checked` and `selected` to real AT-SPI states through
        its own `AccessibleState`, but never got as far as EXPANDED --
        `Node.collapsed` is the only trace of the pair, and GTK's own tree
        rows publish EXPANDABLE/EXPANDED, not COLLAPSED, so that property
        answers nothing useful here. Read directly off the node's own state
        set instead, the same primitive dogtail's own helper is built on --
        by each state's `.name`, not against `Atspi.StateType.EXPANDED`,
        so reading this needs no `gi.repository.Atspi` import of its own:
        every other property here stays within what dogtail's Node already
        gives, and `expanded`/`expandable` follow that rather than becoming
        the one pair that requires PyGObject wherever they are merely
        imported, extras declaration or not. Measured live against a GTK3
        GtkTreeView: a collapsed row's state set holds EXPANDABLE alone,
        and gains EXPANDED once opened. Same caveat as `checked`: read
        `expandable` first.
        """
        states = self._state_names()
        if "EXPANDABLE" not in states:
            return None
        return "EXPANDED" in states

    @property
    def expandable(self):
        """Whether the element can be expanded or collapsed, like a tree item."""
        return "EXPANDABLE" in self._state_names()

    def _state_names(self):
        """This node's AT-SPI states, by name -- `{"EXPANDABLE", ...}`.

        Delegates to `_node_state_names`; see there for why `.name` alone is
        not enough.

        Bounded here rather than inside `_node_state_names` itself, which is
        deliberate: the other caller of that helper is the search predicate,
        which already runs inside `find_elements`'s own bounded worker, and
        bounding it again there would spawn one thread per node per walk.
        This path -- an `Element` property a caller reads directly -- is the
        one that is not covered by anything else.
        """
        return _run_bounded(_DEFAULT_CALL_TIMEOUT, _node_state_names, self.node)

    def _perform_action(self, name, index=None):
        """Run the named accessible action, tolerating a handler that blocks.

        `index` is the action's own index, which dogtail's `actions` dict
        already carries (it maps name -> index), so the asynchronous route
        below costs no extra round trip on the hot path. Without one -- an
        older dogtail whose dict holds something else -- only the
        synchronous route is available.

        **The asynchronous route is the fix for a handler that does not
        return**; `_dispatch_action` carries the measurements. It is tried
        first and, when usable, is the whole story: nothing is left holding
        the connection, so the dialog the action opened is usable
        afterwards. Everything below is the fallback for a desktop where
        that route cannot be built at all.

        An action still unanswered when the settle time runs out is not
        taken as done on its own say-so. It is the expected shape of a
        modal-dialog opener -- but also of an application that stopped
        serving AT-SPI after its actions were enumerated, whose `DoAction`
        the synchronous route would have reported as a hang or a no-reply
        and this route would otherwise have reported as success. So the
        pending case asks `_application_answers` the same question the
        no-reply case asks, and an application that will not answer raises
        `BackendCallTimeout`, the hang signal it has always been. The read
        goes over libatspi's connection, not the one the action is pending
        on, so unlike the synchronous route's aftermath it does not queue
        behind the action; measured 2.0-2.6s against a live modal dialog,
        inside `_LIVENESS_TIMEOUT`.

        Bounded the same way every other Element property/backend call in
        this module is -- confirmed live (Pop!_OS/COSMIC) that
        `doActionNamed` can genuinely hang the same class of way
        `find_elements`/`extents`/etc. already could: a torture-test driver
        run blocked here for minutes, surviving even a plain `timeout`-sent
        SIGTERM (the call is stuck in a native GI/D-Bus call that never
        hands control back to the interpreter, same root cause
        `_run_bounded`'s own docstring describes), and only died to SIGKILL.
        `BackendCallTimeout` lets a caller treat that like any other
        bounded-but-failed AT-SPI call instead of hanging the whole process.

        The *other* way this call does not come back is not a hang at all,
        and used to be reported as a failure: a handler that opens an
        application-modal dialog runs its own event loop before returning,
        so libatspi's own timeout fires first and dogtail raises -- "Did not
        receive a reply", about an action that worked, with the dialog
        sitting open on screen. Measured on sway against the Qt torture
        fixture: the dialog opens, the call fails 12.3s later, and `click()`
        reported a failure for the one thing it had just successfully done.

        What this cannot do is tell a handler that is *running* a modal loop
        from one that is about to refuse: both are silence inside the settle
        window, and an application that answers the liveness read is
        reported as dispatched. A refusal the toolkit sends after that --
        measured as rare, since a refusal is decided before a handler runs
        and arrives inside the settle -- lands on a reply slot nobody is
        waiting on, and is dropped with it. The alternative is not better:
        waiting long enough to catch it is the 12.3s stall below, with the
        dialog unusable throughout, and raising it later would attribute an
        error to whichever call happened to drain the context next. So the
        contract is the one the docstring of `_dispatch_action` states -- the
        reply says the action was *accepted*, and what it did is read from
        the published state (`wait_for_window`, `expect_*`) -- and a caller
        who needs a refusal to surface asserts on the state rather than on
        the click.

        Clicking a menu item that opens a file chooser is ordinary, so a
        no-reply is now a return rather than a raise -- but only once the
        application has been asked whether it is still there, so the genuine
        hang above still surfaces. The caller still waits out libatspi's
        method timeout: `Atspi.set_timeout` is process-wide with no getter
        to restore the previous value from, and a shorter bound of our own
        would not help either, because calls on the connection queue behind
        the pending action (see `_LIVENESS_TIMEOUT`) -- so nothing can be
        asked about the application until that timeout releases it.
        """
        if isinstance(index, int) and not isinstance(index, bool):
            try:
                dispatched = _dispatch_action(self.node, index)
            except Exception as exc:  # noqa: BLE001 - re-raised typed below
                # The same guard the synchronous route below gets, and for
                # the same reason: GDBus reports an application that has
                # gone as a no-reply too ("message recipient
                # disconnected"), and that one must still raise -- typed,
                # where the message says the peer is gone outright.
                if _is_no_reply(exc) and self._application_answers():
                    return
                _raise_peer_failure(f"DoAction {name!r}", exc)
            if dispatched is _Dispatch.REPLIED:
                return
            if dispatched is _Dispatch.PENDING:
                if not self._application_answers():
                    raise BackendCallTimeout(
                        f"DoAction {name!r}", _ACTION_SETTLE + _LIVENESS_TIMEOUT
                    )
                return
        try:
            _run_bounded(_DEFAULT_CALL_TIMEOUT, self.node.doActionNamed, name)
        except BackendCallTimeout:
            # Our own bound: the call is still pending, so nothing can be
            # concluded about whether it was even dispatched. Left as the
            # hang signal it has always been.
            raise
        except Exception as exc:  # noqa: BLE001 - re-raised typed below
            if _is_no_reply(exc) and self._application_answers():
                # The action ran; its handler simply has not returned.
                return
            _raise_peer_failure(f"DoAction {name!r}", exc)

    def _application_answers(self):
        """Whether this element's application is still serving AT-SPI.

        The question that separates the two reasons a `DoAction` gets no
        reply. One is a handler that opened an application-modal dialog:
        `QFileDialog.getSaveFileName` and friends run their own event loop
        *inside* the handler, so the reply cannot arrive until the dialog
        closes -- but the application is running that loop and still
        answering everything else. The other is the hang
        `BackendCallTimeout` exists for, where it answers nothing.

        Measured on sway against the Qt torture fixture, with the modal
        dialog confirmed open and the action call confirmed still blocked:
        five ordinary AT-SPI reads all answered, including a lookup of
        elements *inside* the dialog. So "still serving" is a real
        distinction and not a hopeful one.

        `name` is the read, and the choice matters in both directions.
        `role` is answered from dogtail's cache -- 0.0s in that
        measurement, against 11.7s for the `name` read beside it, which had
        already been read once and still went to the bus -- so it would call
        a wedged application healthy. And `_node_state_names` cannot be used
        however convenient it looks: it deliberately answers a reaped node
        with an empty set rather than raising, so an application that has
        *gone* would read as one that is fine.

        That the name read goes to the bus is structural, not luck of the
        measurement. libatspi does keep a name cache, but
        `_atspi_accessible_test_cache` only serves from it once
        `atspi_event_main` has run or `atspi_accessible_set_cache_mask` has
        been called (at-spi2-core, `atspi-accessible.c`), and neither
        dogtail nor this module does either -- pyatspi's `event_main` runs
        only from `Registry.start`, which nothing here calls. So a primed
        name does not let a stopped application pass: the read is a fresh
        round trip every time, and bounded.
        """
        try:
            _run_bounded(_LIVENESS_TIMEOUT, lambda: self.node.name)
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return False
        return True

    @property
    def focused(self):
        """Whether the element currently has keyboard focus."""
        return _node_attr(self.node, "focused", False)

    @property
    def actions(self):
        """The names of the actions this element offers, e.g. 'click'."""
        return sorted(_node_attr(self.node, "actions", {}) or {})

    @property
    def pid(self):
        """The process this element belongs to, or None.

        Not every bridge answers, and one that does not raises rather than
        returning nothing -- so does a node whose application has since
        exited. A pid of 0 is the bridge saying it does not know, which is
        the same answer as not being asked.
        """
        try:
            # Bounded, not called directly: get_process_id() is a live
            # per-call round trip (unlike most of this class's properties,
            # which read an already-cached dogtail attribute), called once
            # per element in a tree walk -- exactly the shape of the other
            # confirmed-live AT-SPI hang this guards against (see
            # BackendCallTimeout's own docstring), just with many more
            # chances to hit it per walk. BackendCallTimeout is let through
            # rather than folded into "pid unknown" below, for the same
            # reason `_extents` lets it through: a hang is not the same fact
            # as a bridge honestly not answering.
            pid = int(_run_bounded(_DEFAULT_CALL_TIMEOUT, self.node.get_process_id))
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - an unanswered pid is not an error
            return None
        return pid or None

    @property
    def alive(self):
        """Whether the underlying widget still exists.

        Goes through dogtail's own `Node.dead` rather than reimplementing
        it against a raw AT-SPI state flag: dogtail decides by asking the
        bus directly (a node with no children and no parent is as sure a
        sign as the API gives), which does not depend on a DEFUNCT flag
        having already been set. A node the bus can no longer reach at
        all -- fully reaped, not merely marked dead -- raises from that
        same call rather than answering; caught here and folded into the
        same False, since a query this is meant to make safe should not
        itself become the thing that raises.
        """
        try:
            return not _run_bounded(_DEFAULT_CALL_TIMEOUT, lambda: self.node.dead)
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - a dead node can fail several ways
            return False

    def click(self, via=None):
        """Act on the element directly -- no coordinates, no injection.

        Tries AT-SPI's own action interface first, where the element offers
        one. `doActionNamed` needs no coordinates or daemon at all, and it
        is the reliable one: GTK measured live (a checkbox and a radio
        button, both on the probe window in pyguitest-recorder) reports the
        whole row as the element's rectangle, not the small toggle the row
        actually reacts to, so dogtail's own coordinate click lands past it
        and changes nothing -- silently. `element.click()` returned
        normally having done nothing, while `element.do_action("click")` on
        the identical element toggled it every time; nothing was ever
        raised for a caller to catch, which is why the fix is in the
        ordering rather than another exception to handle.

        dogtail's own `Node.click()` -- tried second now, where no action
        interface answers -- is coordinate-based even on X11, and under
        Wayland it synthesizes that click through GNOME's ponytail daemon,
        absent on every other Wayland compositor (KDE/KWin, sway, Hyprland,
        niri), where it raises a RuntimeError before ever reaching AT-SPI.
        Caught below and turned into the same ElementNotActionable an
        element with no Action interface at all gets -- KDE's QML-based
        Kickoff menu does this for its category labels, and coordinate
        clicking still works there, which is the case this order keeps the
        coordinate path for.

        The same except used to also be how an element with no usable
        position was caught: dogtail injects at the widget's own rectangle,
        and AT-SPI's INT_MIN "not showing" sentinel made `check_coordinates`
        raise `ValueError: Attempting to generate a mouse event at negative
        coordinates: (-2147483647, -2147483647)` before AT-SPI was asked
        anything, measured replaying `gui.menu_item("Gamma").click()` into a
        GTK3 combo box's popup. Acting through the published action first
        means that path is not reached at all where one exists -- confirmed
        live, the same combo item selects correctly through `do_action` with
        no position of its own to give -- and the `ValueError` branch below
        is what remains for an element offering neither.

        That last step is this backend's version of `click_by_pointer`, the
        helper Windows and macOS call: there, a toolkit publishes actions per
        widget and nothing at all for the widgets that publish none, so UIA
        and AX delegate to the Session's pointer at the element's rectangle;
        here dogtail's own `Node.click()` *is* that coordinate click, one rung
        up the same ladder. Three backends, one contract: an element that
        publishes an action is clicked through it, and one that publishes none
        is clicked by coordinate.

        `activate` comes last of all, and only for a role that is not
        text-bearing (`Role.TEXT_ROLES`). It means "click me" on most
        things that offer it and nothing else -- GTK4's `GtkExpander`
        publishes it alone, no click or press at all -- but on an entry,
        text, password or spin button it means "the user pressed Enter",
        which a caller calling `.click()` does not expect and should not
        get. Measured live (pyguitest-torture-test's Containers page): a
        plain `GtkEntry` publishes `activate` as its own only action too,
        which is the reason this is gated by role rather than added
        alongside click/press/toggle/show-menu outright.
        """
        route = resolve_click_route(self, via)
        if route == "pointer":
            require_click_route(self, "pointer")
            self._click_by_coordinate()
            return
        if route == "action":
            require_click_route(self, "action")
        actions = _run_bounded(_DEFAULT_CALL_TIMEOUT, lambda: self.node.actions) or {}
        # `toggle` last: GTK publishes it alone on a switch (a GtkSwitch has no
        # `click`), and UI Automation's click() already acts through its own
        # `toggle`. Without it a recorded click on a switch replayed as a
        # coordinate click, which on GNOME needs the ponytail daemon and
        # otherwise raised ElementNotActionable -- on an element with a
        # perfectly good action. `click` and `press` still win where present.
        # `show menu` comes after those three because a submenu entry's own
        # click is "open this menu": Qt publishes `ShowMenu` alone on its
        # menu openers, so without it `menu_item("Tools").click()` found no
        # clickable action and fell to the coordinate path, which hangs where
        # there is no pointer (a headless session) and misses the point where
        # there is one.
        name = next(
            (
                a
                for wanted in ("click", "press", "toggle", "showmenu")
                for a in actions
                if _action_key(a) == wanted
            ),
            None,
        )
        if self.role == Role.PUSH_BUTTON and {_action_key(a) for a in actions} == {
            "showmenu"
        }:
            # A `QToolButton` in `InstantPopup` mode, whose action does
            # nothing and reports nothing (measured on Qt 6.5.3, 6.8.3 and
            # 6.12.0). A `QPushButton` with a menu publishes `Set Focus` too,
            # and its action works.
            name = None
            unusable = (
                "its only action is show-menu, which does nothing on a Qt tool "
                "button that opens a menu at once"
            )
        else:
            unusable = "it publishes no click, press, toggle or show-menu action"
        if name is None and self.role not in Role.TEXT_ROLES:
            # 'activate' means "click me" everywhere except a text-bearing
            # role, where it means "the user pressed Enter" instead -- so
            # it is tried only as a last resort, after every role-neutral
            # action above already failed to match, and never for an
            # entry, text, password text or spin button, where firing it
            # would silently submit or confirm rather than click.
            #
            # Measured live on GTK4 4.24.1 (pyguitest-torture-test's
            # Containers page): a `GtkExpander` publishes `activate` as its
            # ONLY action -- no click, no press -- so without this it fell
            # straight through to the coordinate route below and, on a
            # toolkit that publishes no usable screen position either
            # (also measured there, separately), never actually drove the
            # control at all. A plain `GtkEntry` publishes `activate` too,
            # as its only action, and is exactly why this is role-gated
            # rather than folded into the list above outright: a caller
            # clicking an entry expects a click, and an entry offering no
            # other action must still fall to the coordinate route, not
            # silently fire its Enter-equivalent instead.
            name = next(
                (a for a in actions if a.lower() == "activate"),
                None,
            )
        # Neither route reports a disabled control: DoAction's reply does not
        # say whether anything happened, and Qt withdraws a disabled widget's
        # actions, which would send the click to the pointer route and have a
        # press that lands on nothing reported as successful. The type is the
        # one UIA and AX raise when they refuse the same press.
        if (name is not None or self.role in _PRESSED_ROLES) and _run_bounded(
            _DEFAULT_CALL_TIMEOUT, _reports_disabled, self.node
        ):
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                _BACKEND_NAME,
                f"{self!r} is disabled, so a click would do nothing",
                hint=". Wait for it with expect_enabled(), or use "
                "click(via='pointer') to press at its position regardless",
            )
        if name == _QT_SELECTION_TOGGLE and self.role in _QT_ITEM_ROLES:
            if self.selected:
                return
            try:
                self.select()
                return
            except CapabilityUnsupported:
                # Qt 6.4 and older, where the toggle is all there is. The item
                # is not selected, so it can only select it.
                pass
        if name is not None:
            # Dispatched so that a handler which opens a modal dialog does
            # not leave the connection held -- see `_perform_action` and
            # `_dispatch_action`, which is where that lives and why. The
            # index comes from the `actions` dict already read above, which
            # maps name -> index, so this costs no extra round trip.
            self._perform_action(name, actions.get(name))
            return
        if route == "action":
            raise ElementNotActionable(
                self.role,
                self.name,
                f"{unusable}, and via='action' forbids the pointer fallback",
            )
        self._click_by_coordinate()

    def _click_by_coordinate(self):
        """The pointer route: the session's own pointer, then dogtail's click.

        The step `click(via="auto")` falls to when the element offers no
        Action interface, and the whole of `click(via="pointer")`.

        **The session's pointer goes first, and that order is a bug fix.**
        dogtail used to be tried first, on the reasoning that where it works
        it needs nothing of the session -- true, and it misses the case that
        matters: dogtail does not always *fail loudly* where it cannot work.
        Measured on a Debian 13 GNOME/Wayland session driving an XWayland
        client, `x11+atspi` composed and every pointer capability reported:

            gui.move_mouse(center); gui.click()   -> the dialog opened
            gui.click_element(element)            -> the dialog opened
            element.click(via="pointer")          -> nothing happened at all

        The pointer did not move and nothing was clicked: dogtail's injection
        went nowhere on that compositor and raised nothing, so the second
        rung -- the session's own pointer, which had just served the two calls
        above -- was never reached. `via="pointer"` is the route a caller asks
        for when the user pathway is the point (it is what
        `pyguitest-recorder`'s `--click-via pointer` emits, for exactly that
        reason), and it was silently doing nothing on a whole class of
        desktop.

        So where the session can drive a pointer at a rectangle -- the three
        capabilities below -- that is the route, through `click_by_pointer`,
        the same rung UI Automation and AX end on. It is the mechanism every
        other input call in the script already uses, it moves the real
        pointer, and a failure in it is reported rather than silent.

        dogtail's own click remains the rung for a session that *cannot*
        point: one built with the accessibility half alone, or a compositor
        with no `ELEMENT_GEOMETRY` for the rectangle to come from. Its
        failures are still translated below -- a missing
        gnome-ponytail-daemon (GhostBSD/X11, KWin, sway) and AT-SPI's INT_MIN
        "not showing" sentinel -- into the typed refusal an element that
        genuinely cannot be clicked gets, with the session's pointer tried
        after it in case the session has extents dogtail did not.
        """
        session = getattr(self, "_session", None)
        if _can_drive_a_pointer(session):
            click_by_pointer(self, "a pointer click is the route this click takes")
            return
        try:
            _run_bounded(_DEFAULT_CALL_TIMEOUT, self.node.click)
        except BackendCallTimeout:
            raise
        except (RuntimeError, ValueError) as error:
            text = str(error).lower()
            # dogtail's `check_coordinates` wording, not any mention of the
            # word -- an unrelated error that happens to say "coordinates"
            # must surface as itself.
            if "ponytail" not in text and "negative coordinates" not in text:
                raise
            if "ponytail" in text:
                reason = (
                    "dogtail's coordinate click needs GNOME's "
                    "gnome-ponytail-daemon, which this desktop does not have"
                )
            else:
                reason = (
                    "AT-SPI reports it as not showing, so dogtail had no "
                    "position to click at"
                )
            session = getattr(self, "_session", None)
            pointer = session is not None and all(
                session.supports(capability)
                for capability in (Capability.POINTER_MOVE, Capability.POINTER_BUTTON)
            )
            if not pointer:
                # No second rung to try: refuse now, with dogtail's account
                # of the first one, rather than paying for a lookup that
                # cannot lead anywhere.
                raise ElementNotActionable(self.role, self.name) from error
            try:
                click_by_pointer(self, reason)
            except BackendCallTimeout:
                # A hang in the session's own extents lookup is the same
                # fact everywhere else in this file: not "cannot be
                # clicked", but "stopped answering". Keep them apart.
                raise
            except ElementNotActionable as refusal:
                # Chain dogtail's own failure underneath: the refusal says
                # what the session could not do, the cause names the rung
                # this desktop does not have. Tests pin the cause because
                # without it a ponytail-less desktop reads as "no session".
                raise refusal from error
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                # The session's pointer failed for a reason of its own --
                # report dogtail's refusal, which is the one that describes
                # the rung actually missing here.
                raise ElementNotActionable(self.role, self.name) from error

    def focus(self):
        """Give the element keyboard focus.

        dogtail reports this failure by *return value*: `grab_focus` answers
        False both for an element with no Component interface and from inside
        its own blanket `except`. That answer used to be discarded, so a
        `focus()` on an element with no way in returned normally and the next
        `type_text` went wherever focus actually was -- while the same script
        raises `CapabilityUnsupported` on Windows and macOS, which `base.py`
        documents as the point ("a caller who asked and got silence cannot
        tell that apart from the thing having happened").
        """
        granted = _run_bounded(_DEFAULT_CALL_TIMEOUT, self.node.grabFocus)
        if granted is False:
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                _BACKEND_NAME,
                "this element refused keyboard focus -- it publishes no "
                "AT-SPI Component interface, or its toolkit declined to take "
                "focus; clicking it is the other way in",
            )

    def set_text(self, text):
        """Replace the element's text content.

        Through `set_text_contents` rather than the `text` property, for the
        boolean: dogtail returns False for an element that is not valid or
        not editable text, and `setattr` discards whatever the setter
        returned, so writing to a read-only field -- or to a `text`-role
        label, which `Session.text_field` will happily match -- changed
        nothing and raised nothing. Windows and macOS raise here, which
        `base.py` records as deliberate.
        """
        written = _element_call("set_text", self.node.set_text_contents, text)
        if written is False:
            raise CapabilityUnsupported(
                Capability.TEXT_ENTRY,
                _BACKEND_NAME,
                "this element would not take text through the accessible "
                "interface -- it publishes no AT-SPI EditableText, or is "
                "read-only; `Session.type_text` sends real keys instead",
            )
        # GTK leaves the caret at the start, and so does Qt in a multi-line
        # field, where Qt's single-line one leaves it at the end. Suppressed
        # because the text did land: a field with no Text interface has no
        # caret to place.
        with contextlib.suppress(Exception):
            _element_call("set_text", self._caret_to_end)

    def _caret_to_end(self):
        """Put the caret after the last character."""
        self.node.set_caret_offset(self.node.get_character_count())

    def do_action(self, name):
        """Perform a named accessible action, such as "click" or "activate".

        An action whose handler opens a modal dialog leaves that dialog
        usable here, the same way `click` does and for the same measured
        reason -- see `_perform_action`. This is the route a caller reaches
        for when they know the action's name, so it is at least as likely to
        be aimed at a menu item that opens a file chooser.
        """
        actions = _node_attr(self.node, "actions") or {}
        self._perform_action(name, actions.get(name))

    def select(self):
        """Select this element, for a list item, tab, or menu entry.

        dogtail only logs a debug line for an element publishing no Selection
        interface and then asks the parent anyway, so a refusal arrives as a
        False return rather than an exception. Discarded, that left the same
        silence `base.py` rejects for the other two platforms: Windows and
        macOS raise `CapabilityUnsupported` here, having asked `selectable`
        first.
        """
        if _element_call("select", _select_tree_row, self.node):
            return
        try:
            selected = _element_call("select", self.node.select)
        except PyGUITestError:
            raise
        except Exception as exc:
            # GTK4 publishes Selection on a list and not on a `GtkColumnView`,
            # so asking the parent of a table cell fails rather than refusing.
            text = str(exc).lower()
            if not any(signature in text for signature in _NO_SUCH_INTERFACE):
                raise
            selected = False
        if selected is False:
            raise CapabilityUnsupported(
                Capability.ELEMENT_ACTION,
                _BACKEND_NAME,
                "this element would not select -- neither it nor its parent "
                "publishes an AT-SPI Selection interface; `selectable` is the "
                "question asked first",
            )

    def expand(self):
        """Open this tree item or similar disclosure control.

        A no-op where `expanded` already reads True: GTK (measured; likely
        every AT-SPI toolkit, since the interface has no separate verbs)
        publishes one action, "expand or contract", that toggles rather
        than opening -- calling it on an already-open row would close it.
        """
        if self.expanded is True:
            return
        self._toggle_expansion()

    def collapse(self):
        """Close this tree item or similar disclosure control. See `expand`."""
        if self.expanded is False:
            return
        self._toggle_expansion()

    def _toggle_expansion(self):
        """Invoke whichever published action opens or closes this node.

        Named by substring rather than the exact string "expand or
        contract" this was measured with, the same defensiveness `click`
        already has for "click"/"press": an AT-SPI action's wording is the
        toolkit's, not a contract this package can rely on staying fixed.
        """
        actions = _run_bounded(_DEFAULT_CALL_TIMEOUT, lambda: self.node.actions) or {}
        name = next((a for a in actions if "expand" in a.lower()), None)
        if name is None:
            raise ElementNotActionable(
                self.role,
                self.name,
                f"{self.role} {self.name!r} offers no action naming "
                f"'expand'; it offers {', '.join(sorted(actions)) or 'none'}",
            )
        _run_bounded(_DEFAULT_CALL_TIMEOUT, self.node.doActionNamed, name)

    def choose(self, option):
        """Pick `option` from this dropdown by its visible text.

        An editable combo box publishes its entry as a child, and it is
        found with the same matcher every other search in this module uses
        -- the one carrying `_is_entry_reported_as_text` -- rather than a
        raw `roleName` compare. The two disagree by construction: that shim
        is what makes an editable single-line field answer `entry` from
        `Element.role`, so a node this package itself calls an entry was
        being matched against `Role.TEXT`, and `choose` was the one place
        in the module comparing the raw spelling instead of asking the
        matcher. Measured on at-spi2-core 2.62.2 (Fedora 45), the raw role
        is `text` (ATSPI_ROLE_TEXT, 61) for Qt 6.12, GTK 3.24 and GTK 4.24
        alike, and nothing on that desktop publishes raw `entry` at all.

        **So this is not a no-op on the desktops measured; it narrows.** On
        every one of them the match now runs through the shim's own test --
        raw `text` *plus* the EDITABLE state and *not* MULTI_LINE -- where
        the old compare accepted any `text`-roled child whatever its states.
        That is deliberate and is the point of asking the matcher: the
        narrowed set is exactly the set `Element.role` calls an entry, so
        `choose` and `role` can no longer disagree about what the entry
        child is. The cost is the other direction: a `text` child that does
        not publish EDITABLE is no longer written to, and falls through to
        the `combovalue` path below. A real QLineEdit and a real GtkEntry
        both publish it, so no measured toolkit loses the path -- but a
        toolkit that omits the state would, and would get `combovalue`'s
        failure rather than this one. The entry is the only reliable
        selection path for such a box:
        Qt's popup items expose no `click` action and the box implements
        neither the Selection nor the Value interface, so dogtail's
        `combovalue` -- which finds the item and clicks it -- has nothing to
        click. Writing the entry's text is what a person would do, and it
        lands the same way. Non-editable boxes have no entry child and fall
        back to `combovalue`, which works where the toolkit publishes menu
        items with a `click` action (GTK).

        An option that is not there raises `ElementNotFound`, which is what
        the uia and macos backends already raise for it -- before, dogtail's
        own `SearchError` came out of `combovalue` unwrapped. That is not a
        `PyGUITestError`, so the one public call raised a catchable error on
        Windows and macOS and an uncatchable dogtail internal on Linux, and a
        caller following this method's own advice -- catch the failure, print
        `options()` -- could not catch it at all. Chained with `from`, so the
        dogtail traceback is still there for anyone who wants it.

        An option that *is* there and will not be taken raises
        `ElementNotActionable` for the same reason, with dogtail's own
        sentence as its reason: that is a non-editable Qt combo box, which
        publishes its items with the popup shut, so `combovalue` finds the
        item and then finds no `click` action on it. Both halves of the one
        public call are now this package's own error on every platform.
        """

        def _pick():
            # The matcher, not a raw `roleName == "text"` compare -- see the
            # docstring for why those two disagree by construction, and for
            # the narrowing this also brings. Where the matcher declines,
            # the fall-through is the combovalue path below, which on Qt has
            # nothing to click: driven into that path on a real editable Qt
            # combo, dogtail's `ActionNotSupported` comes out of it, because
            # Qt publishes its list-item children with the popup shut, so
            # `options()` finds the option and the "not there" branch is
            # never reached. That is translated below into
            # `ElementNotActionable`, keeping dogtail's sentence as the
            # reason. (No desktop measured publishes a raw `entry` role, so
            # that path was reached by injection rather than found in the
            # field.)
            is_entry = _build_predicate(Role.ENTRY, None, None, None, None, None)
            entry = next((c for c in self.node.children if is_entry(c)), None)
            if entry is None:
                return False
            # The entry takes any text, so a misspelled option was written in
            # as a new value here while Windows and macOS said it was missing.
            # Where the box publishes no options yet there is nothing to
            # check against.
            offered = [o.name for o in self.options()]
            if offered and option not in offered:
                raise ElementNotFound(
                    f"no option named {option!r} is in {self!r}; it offers "
                    f"{', '.join(repr(name) for name in offered)}. To type a "
                    "value of your own, use set_text() on the box's entry"
                )
            entry.text = option
            return True

        if not _run_bounded(_DEFAULT_CALL_TIMEOUT, _pick):
            try:
                _run_bounded(
                    _DEFAULT_CALL_TIMEOUT, setattr, self.node, "combovalue", option
                )
            except PyGUITestError:
                # A timeout or a capability refusal from _run_bounded is
                # already this package's own and says something different;
                # only dogtail's lookup failure is being translated here.
                raise
            except Exception as error:
                # `combovalue` does the lookup and the action as two steps
                # -- `childNamed`, then `doActionNamed("click")` -- so a
                # failure from it is not necessarily a missing option. Where
                # the option is demonstrably *there*, reporting "no option
                # named X" would be a wrong diagnosis pointing at the test's
                # own string instead of at the widget that refused, so the
                # original error is kept. Asked of `options()` rather than of
                # dogtail's exception class, which is not a contract and
                # cannot be consulted on a machine where dogtail is absent.
                offered = [o.name for o in self.options()]
                if option in offered:
                    # The option is there and the widget would not take it.
                    # That is `ElementNotActionable`'s exact meaning, and the
                    # reason carries dogtail's own sentence, so the diagnosis
                    # is unchanged and a caller can finally catch it: a
                    # non-editable Qt combo publishes its items with the popup
                    # shut, so `combovalue` finds the item and then raises
                    # dogtail's `ActionNotSupported` because the item has no
                    # `click` action to perform. Re-raising that bare leaked a
                    # dependency's class out of a public method, which no
                    # `except PyGUITestError` could hold -- the same defect
                    # this method's own docstring describes for `SearchError`.
                    raise ElementNotActionable(
                        self.role,
                        self.name,
                        f"{self.role} {self.name!r} offers {option!r} but "
                        f"would not take it: {error}",
                    ) from error
                raise ElementNotFound(
                    f"no option named {option!r} is in {self!r}; it offers "
                    f"{', '.join(repr(name) for name in offered) or 'none'}"
                ) from error

    def find(self, role=None, name=None):
        """Search this element's descendants by role and/or name.

        Built on `_build_predicate`, the same matcher `find_elements` uses, and
        that is the whole point of it rather than dogtail's own
        `GenericPredicate`: a GenericPredicate compares the role asked for
        against the single spelling this desktop's at-spi2 reports, so
        `find(role=Role.PUSH_BUTTON)` matched nothing at all on an at-spi2 that
        calls that role "button" -- silently, since no match is not an error.
        Measured live on at-spi2-core 2.62.1 (Fedora 45): `elements(role="push
        button")` found two buttons in a window where `window_element(...).find(
        role="push button")` found none, with `is_ancestor_of` confirming they
        were descendants. `_build_predicate` goes through `roles.spellings()`
        and so matches either name; see the alias group in roles.py.

        Keeping the two searches on one matcher is also what stops them
        drifting again -- `_build_predicate`'s entry-reported-as-text fallback
        now applies here too, where before it only applied to `find_elements`.

        It also narrows rather than widens what this asks of dogtail, which
        matters because several dogtail versions have to work here. Of the two
        things `find_all_descendants` accepts, the plain function is the stable
        one: dogtail checks `isinstance(pred, LambdaType)` and calls it, and has
        in every version. The predicate-*object* protocol is what moved -- the
        constructor keyword (`roleName` -> `role_name`, kept only by a
        compatibility shim), the method the walk calls on it (`matches` ->
        `satisfied_by_node`), and the role spelling it compares against -- so
        constructing one here meant depending on all three. Passing a function
        depends on none of them.
        """
        pred = _build_predicate(role, name, None, None, None, None)
        children = _run_bounded(_DEFAULT_CALL_TIMEOUT, self.node.findChildren, pred)
        return [Element(n, self._session) for n in children]

    def child(self, role=None, name=None):
        """Return the first descendant matching role and/or name, or None."""
        matches = self.find(role=role, name=name)
        return matches[0] if matches else None

    def is_ancestor_of(self, other):
        """Whether `other` sits somewhere inside this element."""
        node = other.node
        while node is not None:
            node = _run_bounded(_DEFAULT_CALL_TIMEOUT, lambda n=node: n.parent)
            if node == self.node:
                return True
        return False


if TYPE_CHECKING:
    from .base import Element as _ElementInterface

    def _conforms(element: Element) -> _ElementInterface:
        """Check, statically only, that this Element satisfies the protocol.

        Session.element and the widget finders are annotated with
        base.Element, so this class is what makes those annotations true.
        Renaming or dropping a member here would otherwise surface as a
        type error in whoever called it, a module away from the cause.
        """
        return element


_PRESSED_ROLES = (
    Role.PUSH_BUTTON,
    Role.TOGGLE_BUTTON,
    Role.CHECK_BOX,
    Role.RADIO_BUTTON,
    Role.SWITCH,
    Role.COMBO_BOX,
    *Role.MENU_ITEM_ROLES,
)
"""Roles whose missing input states mean "disabled" even with no action.

Other roles prove nothing by it: GNOME Shell publishes neither state on its
labels and panels, and clicking one of those by position is ordinary."""


def _reports_disabled(node):
    """Whether a live node positively says it does not accept input.

    Narrower than `not Element.enabled`, which is also False for a node whose
    widget is gone (it publishes DEFUNCT) and for a read-only control under
    AccessKit, the toolkit layer COSMIC's applications use, which publishes
    READ_ONLY *instead of* the two input states. Both of those have to be
    missing, because GTK 4 publishes only SENSITIVE on a usable control. A
    node whose states cannot be read says nothing either way.
    """
    states = _node_state_names(node)
    return bool(states) and not states & {
        "DEFUNCT",
        "ENABLED",
        "READ_ONLY",
        "SENSITIVE",
    }


def _node_state_names(node):
    """A raw dogtail node's AT-SPI states, by name -- `{"EXPANDABLE", ...}`.

    `state_set` is a GI enum-flag list; `.name` reads each member's own name
    on PyGObject builds where that attribute exists, without this module
    ever importing the enum type that defines it. It does not exist on
    every build, though -- confirmed live on PyGObject/at-spi2 2.56 (Debian
    13): each member there is a plain `int`-derived flag whose `dir()` has
    no `name`, only `value_name` ("ATSPI_STATE_EDITABLE", prefixed) -- so
    `getattr(state, "name", str(state))` silently falls through to the
    `str()` branch and returns the unusable `"<enum ATSPI_STATE_EDITABLE of
    type Atspi.StateType>"` repr instead, which contains the real name but
    not as its own token. Fedora 45's PyGObject does have `.name`, so this
    tries that first and only strips `value_name`'s prefix when it has to.

    A node that died since it was found answers with no states rather than
    raising: `tree_items()` reads this off every row it walks, and one row
    closing mid-walk should read as a leaf, not end the walk.
    """
    try:
        states = node.state_set or []
    except Exception:  # noqa: BLE001 - a reaped node has no states to read
        return set()
    names = set()
    for state in states:
        name = getattr(state, "name", None)
        if name is None:
            value_name = getattr(state, "value_name", "")
            name = value_name.removeprefix("ATSPI_STATE_") or str(state)
        names.add(name)
    return names


def _is_entry_reported_as_text(node, wanted, role_name=None):
    """Whether `node` is really an `entry` that this at-spi2 reports as `text`.

    `role_name`, when the caller already holds this node's `roleName`, is
    used instead of re-reading it off the node -- every read is an AT-SPI
    round trip, and both call sites (`Element.role` and the walk predicate)
    have just read it. Omitting it falls back to reading it here.

    Unlike the push-button/button case in roles.py's `_ALIASES`, this is not
    a renamed role with a stable integer underneath: at-spi2 2.56 (Debian 13,
    confirmed live) simply has no role for a single-line editable field --
    QLineEdit and QTextEdit both report `ATSPI_ROLE_TEXT`.

    **The claim that 2.61.1 (Fedora 45) assigns QLineEdit its own
    `ATSPI_ROLE_ENTRY` is withdrawn, pending measurement.** It is what this
    docstring said, and it is what justified the shim as a version bridge.
    Re-measured on at-spi2-core 2.62.2: the raw role is `text` (61) for Qt
    6.12, GTK 3.24 and GTK 4.24 alike, and *nothing* on that desktop
    publishes raw `entry` -- the `entry` that was taken for at-spi2's came
    from this shim's own read-back through `Element.role`. Whether 2.61.1
    specifically ever emitted it has not been re-checked (2.61.1 and 2.62.2
    are different releases, so a regression between them is not impossible),
    so treat the version story as unverified rather than as established in
    either direction. What is measured is that no desktop on this fleet
    reports raw `entry`, which makes the shim load-bearing on all of them
    and makes it the only thing that answers `entry` anywhere.

    The shim stands regardless, for a reason that needs no version drift: a
    context-free alias would be wrong here: it would make every
    `role="text"` search also match single-line fields, and vice versa.

    The one state at-spi2 keeps accurate regardless -- confirmed live on the
    same 2.56 desktop -- is MULTI_LINE, present on a QTextEdit and absent on
    a QLineEdit, which is exactly the distinction `entry` vs `text` is meant
    to carry. So this accepts a `text`-roled node for an `entry` search only
    when it lacks MULTI_LINE, and never does the reverse: a `text` search is
    left matching every editable field on this at-spi2 version, which is at
    least no narrower than what the desktop can actually tell apart.
    """
    raw = node.roleName if role_name is None else role_name
    if Role.ENTRY not in wanted or raw != Role.TEXT:
        return False
    names = _node_state_names(node)
    # EDITABLE as well as not MULTI_LINE: a read-only text display (e.g. a
    # label built on the Text interface rather than a real label role) is
    # also single-line and unreported by this at-spi2, but it is not an
    # entry either -- nothing to type into, so nothing a caller asking for
    # `entry` would want back.
    return "EDITABLE" in names and "MULTI_LINE" not in names


def _is_window_reported_as_filler(node, wanted, role_name):
    """Whether `node` is really a `frame` that this GTK reports as `filler`.

    GTK 4.22.1, which Fedora 44 ships, publishes `Gtk.Window`,
    `Gtk.ApplicationWindow` and `Gtk.Dialog` with the role it uses for a layout
    box. 4.14.5, 4.18.6, 4.22.4, 4.22.5 and 4.24.1 all say `frame` (`dialog`
    for `Gtk.Dialog`), so a window found on any of those was missing from
    `windows()` and `window_element()` there. Measured live on each.

    The place in the tree tells the two apart: an application's direct children
    are its toplevels, and a layout box is always inside one. The parent is
    read only for a filler, and only when a frame is wanted.
    """
    if Role.FRAME not in wanted or role_name != Role.FILLER:
        return False
    parent = node.parent
    return parent is not None and parent.roleName == _APPLICATION_ROLE


def _build_predicate(role, name, enabled, visible, description, predicate):
    """A `node -> bool` function for `Node.findChildren`.

    dogtail's find_all_descendants accepts a plain function exactly like a
    GenericPredicate instance (checked via isinstance(..., LambdaType), and
    an ordinary `def` satisfies that same check) -- this replaces the old
    GenericPredicate(roleName=role, name=name) call with one that also knows
    about state and arbitrary caller logic, without needing two code paths.
    """
    wanted = None if role is None else spellings(role)

    def matches(node):
        """Whether this node has the wanted role and matches the other filters."""
        # Compared against every spelling of the role, not just the one asked
        # for: at-spi2 renamed push button to button without changing the
        # integer, so the string a desktop reports depends on its version.
        if wanted is not None:
            # Read once and reuse for the two fallbacks, rather than letting
            # those helpers read roleName a second time -- each read is
            # an AT-SPI round trip. Only when a role filter is in force: a
            # name-only search must not pay for a roleName read per node.
            role_name = node.roleName
            if (
                role_name not in wanted
                and not _is_entry_reported_as_text(node, wanted, role_name)
                and not _is_window_reported_as_filler(node, wanted, role_name)
            ):
                return False
            # The same bridge run the other way: a toplevel GTK 4.22.1
            # publishes as `filler` reads back as `frame` from
            # `Element.role`, so a search FOR fillers must not return it --
            # the caller would hold an element whose role is not the one
            # they filtered on. Only the filler-wanted-without-frame case
            # pays the parent read; a window search took the node above,
            # and a frame-and-filler search keeps it either way.
            if (
                role_name == Role.FILLER
                and Role.FRAME not in wanted
                and _is_window_reported_as_filler(node, (Role.FRAME,), role_name)
            ):
                return False
        if name is not None and not _matches_text(node.name, name):
            return False
        if enabled is not None and bool(getattr(node, "sensitive", True)) != enabled:
            return False
        if visible is not None and bool(node.showing) != visible:
            return False
        if description is not None and not _matches_text(
            getattr(node, "description", "") or "", description
        ):
            return False
        if predicate is not None:
            return predicate(Element(node))
        return True

    return matches


_ALSO_REPORTED_AS = {
    Role.ENTRY: "TEXT",
    Role.FRAME: "FILLER",
    Role.PUSH_BUTTON: "PUSH_BUTTON_MENU",
}
"""The second `Atspi.Role` member a role's control can be published under.

ENTRY and FRAME are context checks of this backend's own (`
_is_entry_reported_as_text`, `_is_window_reported_as_filler`), but
PUSH_BUTTON restates a `roles._ALIASES` group: a spelling added there
without a row here would match on the tree walk and be missed by the
Collection fast path -- on exactly the desktops where Collection works, so
nothing visible would disagree. `test_atspi` pins the two tables together.
"""


def _atspi_role_ids(role, partial=False):
    """Map requested role name(s) to `Atspi.Role` values for a Collection query.

    Returns None if any cannot be mapped, so the caller falls back to the
    walk. That all-or-nothing default is deliberate, not caution: the walk
    compares role-name *strings*, so it can match a role this typelib has no
    enum member for (roles.py passes unknown roles through on purpose), and
    a rule built from a partial mapping would silently lose that role's
    matches with no fallback left to find them. `partial=True` flips the
    tradeoff for a caller with no walk behind it -- `_open_overlay_at`,
    where one unmappable role answering None would read as "no overlay" and
    disable popup detection wholesale rather than just for that role: the
    unmappable ones are skipped, the ids that do map are returned, and None
    only when none map at all. A single-role request behaves identically
    either way.
    Matching by the role's integer enum, not its string, is also more robust
    than the walk's string compare: at-spi2 renamed PUSH_BUTTON's *name* to
    "button" without changing the integer, so an enum query matches both
    spellings with no per-version special case. PUSH_BUTTON additionally pulls
    in PUSH_BUTTON_MENU, where this typelib has it: some builds of Qt report a
    button with a menu as that, which is a different integer (see
    `roles._ALIASES`). ENTRY likewise pulls in TEXT, because an at-spi2 with
    no ENTRY role reports a single-line field as TEXT; the predicate re-run on
    the candidates then keeps only the editable, non-multiline ones -- exactly
    what the tree walk does (see `_is_entry_reported_as_text`). FRAME pulls in
    FILLER the same way, for `_is_window_reported_as_filler` to narrow.
    """
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    names = [role] if isinstance(role, str) else list(role)
    ids = []
    for raw in names:
        canonical = canonical_role(raw)
        member = getattr(Atspi.Role, canonical.upper().replace(" ", "_"), None)
        if member is None:
            if not partial:
                return None
            continue
        ids.append(member)
        also = _ALSO_REPORTED_AS.get(canonical)
        if also is not None:
            member = getattr(Atspi.Role, also, None)
            if member is not None:
                ids.append(member)
    return ids or None


_COLLECTION_ROLES = 128
"""How many role numbers a Collection match rule has room for.

libatspi keeps a rule's roles in a mask of this many bits and drops a role past
it, so a rule naming `push button menu` (129) or `switch` (130) matches none of
them. All it does about it is print a warning on stderr. Measured on
at-spi2-core 2.60.4 against Qt 6.11.3.
"""


def _role_matches(node, ids, call_timeout):
    """`node`'s descendants whose role is one of `ids`, through Collection.

    Two queries when a wanted role is past what a rule can name (see
    `_COLLECTION_ROLES`). Those roles can still be reached by excluding every
    role that *can* be named, so the first asks whether the subtree holds any
    of them. Usually it does not, and the ordinary query follows. If it does,
    the second excludes all but the wanted roles, which keeps the answer in
    tree order; it may bring other high-numbered roles along, which the
    caller's predicate drops.

    None when only such roles are wanted and the first query finds nothing:
    an application that ignores an excluding rule would look the same, so the
    walk decides.
    """
    from gi.repository import Atspi

    every, none = Atspi.CollectionMatchType.ALL, Atspi.CollectionMatchType.NONE

    def ask(roles, how):
        """The nodes one rule matches."""
        rule = Atspi.MatchRule.new(
            Atspi.StateSet.new([]), none, {}, every, roles, how, [], none, False
        )
        return _run_bounded(
            call_timeout,
            node.get_matches,
            rule,
            Atspi.CollectionSortOrder.CANONICAL,
            0,
            True,
        )

    wanted = [r for r in ids if int(r) < _COLLECTION_ROLES]
    if len(wanted) < len(ids):
        members = (getattr(Atspi.Role, n) for n in dir(Atspi.Role))
        nameable = {
            r
            for r in members
            if isinstance(r, Atspi.Role) and int(r) < _COLLECTION_ROLES
        }
        if ask(list(nameable), none):
            return ask(list(nameable.difference(wanted)), none)
        if not wanted:
            return None
    return ask(wanted, Atspi.CollectionMatchType.ANY)


def _collection_candidates(
    node, role, call_timeout, propagate_timeout=False, partial_roles=False
):
    """Role-matched descendants of `node` via the AT-SPI Collection interface.

    Returns the candidate nodes, or None to signal "not available here, use
    the tree walk". One Collection query replaces dogtail's node-by-node
    descendant walk -- measured 119 matches in a single round trip where the
    walk made ~3500 (Qt/at-spi2 2.61, live). The candidates are the same
    kind of object the walk yields (dogtail patches `Atspi.Accessible` itself,
    so a match already answers `.roleName`/`.name`/`.showing`), so the caller
    runs them through the very same predicate the walk uses: every non-role
    filter and the entry-as-text nuance stay identical, and only the
    structural traversal changes.

    Collection is the standard at-spi2 query interface screen readers rely on,
    so an app that advertises it (checked here, never assumed) implements it;
    anything that raises falls back to the walk rather than risking a short
    read.

    `propagate_timeout` re-raises a `BackendCallTimeout` from the query
    instead of answering None. The default swallow is right for the walk
    caller (`find_elements`): a timed-out Collection query falls back to the
    walk, which is itself bounded and re-surfaces a genuinely wedged backend.
    A caller with no such second bounded step -- `_open_overlay_at`, whose
    None answer lets `element_at` return the widget behind an open popup --
    passes True so a wedge propagates rather than being read as "no overlay",
    the invariant the rest of this module keeps that a timeout never makes a
    wedged application look healthy.

    `partial_roles` is handed straight to `_atspi_role_ids` and splits along
    the same caller line: the walk-backed caller keeps the all-or-nothing
    mapping (the walk still finds what a partial rule would lose), while
    `_open_overlay_at` asks for whatever ids do map, one unmappable role
    being cheaper there than no overlay query at all.
    """
    if role is None:
        # No role filter: a Collection rule needs roles, and a name-only or
        # predicate-only search is rare enough that the walk is fine.
        return None
    # The interface gate comes first and needs no Atspi import: a node that
    # does not advertise Collection (or is a stand-in with no get_interfaces)
    # takes the walk without this module ever touching the typelib.
    try:
        if "Collection" not in node.get_interfaces():
            return None
    except Exception:  # noqa: BLE001 - no get_interfaces / any failure => use the walk
        return None
    try:
        ids = _atspi_role_ids(role, partial=partial_roles)
        if not ids:
            return None
        return _role_matches(node, ids, call_timeout)
    except BackendCallTimeout:
        if propagate_timeout:
            raise
        return None
    except Exception:  # noqa: BLE001 - a broken/absent Collection must not lose matches
        return None


_BACKEND_NAME = "atspi"
"""What this backend calls itself in an error.

A module constant because `Element` raises `CapabilityUnsupported` too and is
defined above `AtspiBackend`, so it cannot read the class attribute -- and
`Element.name` is the *element's* accessible name, which is what the
`ElementNotActionable` raises here deliberately report instead.
"""

_DEFAULT_CALL_TIMEOUT = 20.0
"""Default seconds a single AT-SPI call gets before `_run_bounded` treats it
as hung rather than merely slow.

Generous relative to this project's own documented AT-SPI costs elsewhere
(a few seconds per `find_elements` walk over a ~130-element window -- see
`spellings`'s docstring), so an ordinary slow call under load does not
misfire into a false timeout; see `AtspiBackend.__init__`'s `call_timeout`
for how to override it per session.
"""

_ACTIVATION_SETTLE = 1.0
"""Seconds `activate_window` waits for its own request to take effect.

A window becoming active is the compositor's or manager's answer to a
request, not the return of the call, so the read-back has to allow for the
round trip. One second is long enough for every session in the fleet's
matrix to have settled (the GNOME and MATE measurements that prompted this
showed no movement at all, not slow movement) and short enough that the one
verification a session pays is not felt.
"""

_ACTIVATION_POLL = 0.1
"""How often `activate_window` re-reads while waiting out the settle."""

_ACTIVATION_BURST = 10.0
"""Seconds within which repeat misses on one window count as one attempt.

`Session.focus_window` re-asks the same window up to five times, ~1.1s
apart, inside a single call -- deliberately, to out-wait a manager that
grants focus late. Each miss used to consume one of the withdrawal grace's
two strikes, so one transiently refused window (focus-stealing prevention
while another window held a grab) burned both ~2.2s into a single call and
withdrew WINDOW_ACTIVATE for the whole session, with no reset. Misses on
the *same* window inside this window of time are therefore the same
attempt re-observed, not new evidence; a miss on another window, or on the
same one after the burst has gone quiet, is independent and escalates.
Sized to cover focus_window's whole default retry loop (~6s) with room.
"""


_NO_REPLY_SIGNATURES = (
    "did not receive a reply",
    "message recipient disconnected",
    "timeout was reached",
)
"""Message fragments that mean the AT-SPI call was *dispatched* and no reply
came back -- as opposed to the application answering with a refusal.

Matched on the message rather than the exception type on purpose. The type
that arrives here is dogtail's, from a module path that is not part of its
public API (`dogtail.accessibles.accessible_actions.ActionNotSupported` on
the version measured), and dogtail is an optional extra: importing it at
module scope to name the class would make this file require it. The D-Bus
error texts, by contrast, come from libdbus/GLib and are stable.
"""

_LIVENESS_TIMEOUT = 5.0
"""Seconds an application gets to answer the liveness read below.

Measured (sway, Qt): while a `DoAction` is pending, reads on the same
connection *queue behind it* -- one took 11.7s, finishing only when the
action's own D-Bus timeout released it. Afterwards, which is when this read
happens, the same reads took 2.0-2.6s. Five seconds is comfortably above
that and still well short of `_DEFAULT_CALL_TIMEOUT`, so a genuinely wedged
application is reported promptly rather than after another full budget.
"""


def _is_no_reply(exc):
    """Whether `exc` says an AT-SPI call got no reply, rather than a refusal."""
    text = str(exc).lower()
    return any(signature in text for signature in _NO_REPLY_SIGNATURES)


_GONE_SIGNATURES = (
    "message recipient disconnected",
    "the application no longer exists",
)
"""Message fragments that mean the element's application has left the bus.

The first is GDBus's wording for a peer that closed its connection mid-call
-- measured live against a Qt fixture dying between two reads of a walk.
The second is libatspi's own, present verbatim in the library (checked
against libatspi 2.62), for a call on an accessible whose application the
registry no longer knows. Matched on the message rather than the exception
type for the reason `_NO_REPLY_SIGNATURES` gives: the type that arrives is
dogtail's or GLib's, neither importable here without making this file
require them, while the error texts come from GDBus/libatspi and are
stable.

A subset of what `_is_no_reply` matches on purpose: a disconnect IS a
no-reply, and the action route must keep treating it as one first (a
handler can legitimately block while its application lives on). These
signatures answer the narrower question asked only once that route has
established nobody is answering: did the call fail because the application
is *gone*, as against merely wedged (`BackendCallTimeout`'s territory)."""


def _is_gone(exc):
    """Whether `exc` says the application behind a node has left the bus."""
    text = str(exc).lower()
    return any(signature in text for signature in _GONE_SIGNATURES)


def _element_gone(what, exc):
    """A typed `ElementGone` for `what`, carrying the bus's own words.

    One composer so the read path (`_node_attr`) and the action routes
    raise the same sentence, and a caller grepping a failure sees the
    original D-Bus text without having to unwrap `__cause__`.
    """
    return ElementGone(
        f"{what}: this element's application has left the accessibility "
        f"bus -- it crashed, exited, or the bus dropped it for not "
        f"replying ({exc})"
    )


_UNANSWERED_SIGNATURES = (
    *_NO_REPLY_SIGNATURES,
    "timeout from dbind",
    "the process appears to be hung",
)
"""Message fragments that mean the application is there and did not answer.

The last two are libatspi's own, for a call it gave up on and for the calls
it then refuses to make until the application answers again. Measured on a
stopped GTK application (GNOME, KDE), where the first escaped
`Element.click()` as a raw `GLib.GError`."""


def _is_unanswered(exc):
    """Whether `exc` says the application did not answer in time."""
    text = str(exc).lower()
    return any(signature in text for signature in _UNANSWERED_SIGNATURES)


def _unanswered(what, exc):
    """A typed error for `what` put to an application that did not answer.

    A plain `PyGUITestError` rather than `BackendCallTimeout` on purpose:
    libatspi gives up after 0.8s, which a merely busy application can miss,
    and the tree walks abort on a `BackendCallTimeout` where they skip past
    any other failure. Typing this one as that would have let one slow
    application end a search for a control in another.
    """
    return PyGUITestError(
        f"{what}: this element's application did not answer on the "
        f"accessibility bus in time -- it is hung, or too busy to reply "
        f"({exc})"
    )


_ACTION_SETTLE = 1.5
"""Seconds an asynchronous action gets to reply before it is left running.

A handler that returns promptly replies in milliseconds, so an error it
reports -- an action the toolkit refuses outright -- still surfaces to the
caller. One that opens an application-modal dialog cannot reply until the
dialog closes, and waiting any longer for it would only reproduce the stall
this route exists to avoid.
"""

_A11Y_BUS_CACHE: dict = {}
"""Holds the one accessibility-bus connection, or None if none could be
opened, plus the main context its replies land on and when the last attempt
failed. Keyed so that "not tried yet" and "tried, no connection" stay
distinguishable; opening one costs a round trip and `click` is this module's
hottest path."""

_A11Y_BUS_LOCK = threading.RLock()
"""Makes the asynchronous action route one thread's at a time.

Two things in it are not safe to share. The cache: two threads finding it
empty would both dial, and the second to finish could read `failed_at`
before the first had written it. And the main context: GLib's
`push_thread_default` *acquires* the context, so a second thread pushing
while the first still owns it fails -- loudly, with a critical, and without
pushing -- and GDBus then delivers that thread's reply on whatever context
it was left with, while `_dispatch_action` polls the shared one and finds
nothing. That is an application's prompt refusal reported as "pending", and
then, after a liveness read that succeeds, as a click that worked.

Held across the whole dispatch -- dial, push, call, settle, pop -- so that a
second session on another thread waits for the first one's settle time
rather than racing it. Re-entrant because `_dispatch_action` takes it and
then calls `_a11y_connection`, which takes it too, and the latter is also
called on its own."""

_A11Y_RETRY_AFTER = 30.0
"""Seconds before a failed attempt to open the accessibility-bus connection
is made again.

A failure is cached, since a desktop with no bus must not pay for the
attempt on every click -- but not forever. The attempt can fail for reasons
that pass: a `GetAddress` that timed out under load, a bus launcher not yet
up when the session started. Cached permanently, one such failure would keep
every later action on the synchronous route for the life of the process,
including the file-chooser actions the asynchronous route exists to make
usable. So a failure is retried after this long; a success replaces it and
is never retried. Long enough that a desktop where the route genuinely does
not exist pays one fast-failing attempt every half minute at most, not one
per click."""


def _a11y_bus_address():
    """The accessibility bus's address, by libatspi's own source order.

    Deliberately *not* folded in with `a11y_bus_probe` and
    `_session_bus_verdict`, which walk the same sources: their job is a
    three-way verdict about whether to let dogtail load at all, with
    "could not ask" kept carefully distinct from "no", and nothing here
    should be able to perturb that. This only wants a string to dial.

    One distinction it does share with them: an X11 property that *could
    not be read* (`xprop` timed out) is not a property that is absent.
    libatspi read it, or will, and connected to whatever it names; falling
    through to the session bus here could dial a different bus -- a stale
    property beside a relaunched bus -- and the node's unique name and
    object path are only meaningful on the one its application is on. So a
    timeout answers None, which keeps the action on libatspi's own
    connection, and only a property that is genuinely absent goes on to
    `GetAddress`, as it does in `_bus_verdict`.
    """
    address = os.environ.get("AT_SPI_BUS_ADDRESS") or None
    if address is None and _x11_bus_applies():
        try:
            address = _x11_address()
        except _ProbeTimedOut:
            return None
    if address is not None:
        return address
    gdbus = shutil.which("gdbus")
    if gdbus is None:
        return None
    try:
        reply = subprocess.run(
            [
                gdbus,
                "call",
                "--session",
                "--dest",
                "org.a11y.Bus",
                "--object-path",
                "/org/a11y/bus",
                "--method",
                "org.a11y.Bus.GetAddress",
            ],
            capture_output=True,
            timeout=_A11Y_BUS_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if reply.returncode != 0:
        return None
    return _address_from(reply.stdout)


def _a11y_connection():
    """A `Gio.DBusConnection` to the accessibility bus, or None.

    Why a connection of our own, when every node already belongs to one:
    `node.app.bus` is a `gi.repository.DBus.Connection` -- the libdbus
    binding -- and it exposes no way to make a call from Python at all
    (`dir()` on it offers nothing matching call or send). It is the same
    bus, though, so the unique name `node.app.bus_name` is dialable from
    here.

    None for every reason this might not work -- PyGObject absent, no
    address to be had, the bus refusing the connection, or a handshake that
    does not finish -- because the only caller treats that as "use the
    synchronous route instead". A success is kept for the process; a
    failure is kept for `_A11Y_RETRY_AFTER` and then tried again, since the
    reasons it fails are not all permanent.

    The handshake is bounded (`_run_bounded`, `_A11Y_BUS_TIMEOUT`) rather
    than trusted to return: `new_for_address_sync` takes no timeout of its
    own, and an endpoint that accepts the socket and then stalls in
    authentication would otherwise hold the first `click` of the session
    indefinitely, before the settle clock in `_dispatch_action` had even
    started -- with the bounded synchronous route, the one that *can* bail
    out, never reached. The handshake gets a `Gio.Cancellable` that is
    cancelled when the bound fires, so the worker thread `_run_bounded`
    leaves behind is released rather than parked in authentication for the
    life of the process.

    A cached connection that has since closed -- the bus went away, or
    dropped this client -- is not handed out: every call on it would fail
    with Gio's closed-connection error, which is neither a no-reply nor a
    refusal the caller can act on, and the synchronous route would never be
    reached. It is dropped and the bus dialled again, which either yields a
    live connection or becomes an ordinary cached failure.
    """
    with _A11Y_BUS_LOCK:
        if "connection" in _A11Y_BUS_CACHE:
            connection = _A11Y_BUS_CACHE["connection"]
            if connection is not None:
                if not connection.is_closed():
                    return connection
            elif time.monotonic() - _A11Y_BUS_CACHE["failed_at"] < _A11Y_RETRY_AFTER:
                return None
        connection = None
        try:
            gio, _glib = _gi_dbus()
            address = _a11y_bus_address()
            if address:
                cancellable = gio.Cancellable.new()
                try:
                    connection = _run_bounded(
                        _A11Y_BUS_TIMEOUT,
                        gio.DBusConnection.new_for_address_sync,
                        address,
                        gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                        | gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                        None,
                        cancellable,
                    )
                except BackendCallTimeout:
                    cancellable.cancel()
                    raise
        except Exception:  # noqa: BLE001 - every failure means "fall back"
            connection = None
        # The failure clock goes in before the verdict is published, so a
        # reader that sees None always finds the timestamp beside it.
        if connection is None:
            _A11Y_BUS_CACHE["failed_at"] = time.monotonic()
        _A11Y_BUS_CACHE["connection"] = connection
        return connection


def _action_context(glib):
    """The one `GLib.MainContext` every dispatched action's reply lands on.

    Created on first use and kept in `_A11Y_BUS_CACHE` beside the
    connection, so that it lives as long as the route does -- across a
    connection that closed and was redialled too, since the closed
    connection's outstanding calls complete onto it with errors that the
    next dispatch drains like any other late reply.
    One context rather than one per dispatch because GDBus attaches both the
    reply and the reply *timeout* to whichever context was thread-default
    when the call was made, and a context nobody iterates again never
    processes either: an action whose handler never returned kept its
    pending entry on the connection past `_ACTION_REPLY_TIMEOUT_MS`, and a
    reply that arrived after the settle time kept its completion queued, one
    small leak per modal dialog opened. Shared, the next dispatch drains
    what the previous ones left (`_dispatch_action`) -- late replies
    complete into the outcome list of the call they belong to, which nobody
    reads any more, and expired timeouts release their entries.
    """
    context = _A11Y_BUS_CACHE.get("context")
    if context is None:
        context = glib.MainContext.new()
        _A11Y_BUS_CACHE["context"] = context
    return context


class _Dispatch(Enum):
    """What `_dispatch_action` managed to do with one action.

    Three answers, because the caller does three different things with
    them: a reply within the settle time is the whole story; an action
    still running when the settle time ran out needs the application asked
    whether it is still there; and a route that cannot be built at all
    needs the synchronous fallback. An enum rather than True/None/False so
    that "pending" can never be mistaken for either of the other two.
    """

    REPLIED = "replied"
    """The application answered within the settle time, without error."""

    PENDING = "pending"
    """Dispatched, and still unanswered when the settle time ran out."""

    UNUSABLE = "unusable"
    """This route cannot be built here; the synchronous one is the only one."""


def _dispatch_action(node, index, settle=_ACTION_SETTLE):
    """Fire `org.a11y.atspi.Action.DoAction` without holding the connection.

    The fix for a handler that does not return. A *synchronous* `DoAction`
    holds the AT-SPI connection until it replies, and a handler that opens
    an application-modal dialog cannot reply until the dialog closes --
    measured on sway: an uncached read issued meanwhile took 11.7s, landing
    only when the action's own timeout released the connection, and after
    that abandoned call *nothing* reached the dialog. Not Escape, not typing
    into its own filename field, not its own Cancel button's accessible
    action, while reads inside it kept working. The dialog the caller had
    just opened was unusable.

    Dispatched asynchronously it is a different picture, measured the same
    way and in the same place: the call returns in the settle time rather
    than ~12s, an enumeration issued while the handler is still running
    takes 2.6s rather than 11.7s, typing reaches the dialog's filename field
    (`untitled.txt` -> `z`), and its own Cancel button closes it. So the
    abandoned synchronous call was the thing wedging it, not the dialog and
    not the compositor.

    Returns `_Dispatch.REPLIED` when the application answered within
    `settle` without error, `_Dispatch.PENDING` when it had not answered by
    then -- the modal-dialog case, or a wedged application; the caller
    tells them apart -- and `_Dispatch.UNUSABLE` when this route cannot be
    built at all (no PyGObject, no bus, a node that cannot say where it
    lives) so the caller can fall back. Raises whatever the application
    answered, if it answered with an error within `settle` -- which is how
    an action the toolkit refuses still reaches the caller.

    The boolean in a successful reply is not consulted. That is parity
    rather than an omission: dogtail's `do_action_named` returns it and the
    synchronous route has always discarded it, and it cannot say what the
    handler did anyway -- measured live, Qt answers a button's `DoAction`
    *before* its handler runs, so the value is about the index being a
    known action, not about the outcome. What actually happened is read
    from the published state afterwards -- `wait_for_window`, `expect_*` --
    on either route.

    The reply is awaited on a main context pushed as thread-default for the
    duration rather than on the default one: GDBus dispatches the callback
    on whichever context was thread-default when the call was made, and
    iterating the *default* context here would also run whatever else is
    attached to it -- dogtail's own event listeners among them -- from
    inside a `click`. It is the one shared context `_action_context` keeps,
    drained before the call goes out, so that earlier dispatches' late
    replies and expired timeouts are processed rather than left behind.
    The whole of that -- push, call, settle, pop -- runs under
    `_A11Y_BUS_LOCK`, since a context has one owner at a time (see there).

    The settle loop drains the context *after* its last sleep and only then
    consults the clock: a reply that lands during the sleep that carries the
    clock past the deadline is already queued when the loop wakes, and
    testing the clock first would have reported it as pending -- a liveness
    read, and a 2s wait, for an answer that was already there.
    """
    outcome = []

    def replied(source, result, _data):
        try:
            outcome.append((True, source.call_finish(result)))
        except Exception as exc:  # noqa: BLE001 - re-raised below, not swallowed
            outcome.append((False, exc))

    with _A11Y_BUS_LOCK:
        connection = _a11y_connection()
        if connection is None:
            return _Dispatch.UNUSABLE
        try:
            gio, glib = _gi_dbus()
            atspi = _gi_atspi()
            bus_name = node.app.bus_name
            path = node.path
        except Exception:  # noqa: BLE001 - an unusable route, not a failed action
            return _Dispatch.UNUSABLE
        if not bus_name or not path:
            return _Dispatch.UNUSABLE

        context = _action_context(glib)
        context.push_thread_default()
        try:
            while context.pending():
                context.iteration(False)
            connection.call(
                bus_name,
                path,
                atspi.DBUS_INTERFACE_ACTION,
                "DoAction",
                glib.Variant("(i)", (index,)),
                glib.VariantType("(b)"),
                gio.DBusCallFlags.NONE,
                _ACTION_REPLY_TIMEOUT_MS,
                None,
                replied,
                None,
            )
            deadline = time.monotonic() + settle
            while True:
                while context.pending():
                    context.iteration(False)
                if outcome or time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
        finally:
            context.pop_thread_default()
    if not outcome:
        return _Dispatch.PENDING
    if not outcome[0][0]:
        raise outcome[0][1]
    return _Dispatch.REPLIED


_ACTION_REPLY_TIMEOUT_MS = 30_000
"""How long GDBus itself keeps the dispatched action's reply slot open.

Not a wait anyone does: `_dispatch_action` stops looking after `settle` and
leaves the call outstanding, so this only bounds how long the connection
holds the pending entry for a reply nobody is waiting for. Finite rather
than -1 so a handler that never returns -- an application that exits with
its dialog still up -- does not leave one behind for the life of the
session.

Measured in the *context's* time, not the clock's: GDBus arms this as a
timeout source on whichever context the call was made on, which is
`_action_context`, and nothing iterates that context between dispatches.
So an un-replied action's entry lives until the next `_dispatch_action`
drains the context on its way in -- which is exactly why that drain is
there -- and on a session that clicks once and then only reads, it outlives
the thirty seconds. One pending entry on the accessibility connection costs
a slot and the completion's own closure; the alternative is a thread of our
own driving that context for the life of the session, which is a larger
thing to own than the entry is to leak."""


def _run_bounded(seconds, fn, *args, **kwargs):
    """Run `fn(*args, **kwargs)` bounded to `seconds`, or raise `BackendCallTimeout`.

    Runs `fn` in a worker thread rather than calling it directly. Why:
    confirmed live (GhostBSD, the hang `BackendCallTimeout`'s own docstring
    describes) that `signal.alarm` does *not* reliably interrupt this
    specific failure -- the blocking call
    is stuck inside a native (GI/D-Bus) call that never hands control back
    to the interpreter loop, and CPython only delivers a pending signal
    between bytecode instructions, so a truly wedged native call defeats a
    signal-based timeout outright. A worker thread has the opposite
    tradeoff: it reliably lets the *caller* move on, but it cannot actually
    stop the stuck call either -- nothing in Python can force another
    thread to abort a blocking C/D-Bus call. The thread is left running,
    `daemon=True` so it cannot block interpreter exit, and whatever it
    eventually returns (if it ever does) is simply discarded -- a caller
    that got `BackendCallTimeout` has already moved on and has nothing to
    hand that late result to.
    """
    outcome: queue.Queue = queue.Queue(maxsize=1)

    def run():
        try:
            outcome.put((True, fn(*args, **kwargs)))
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller's side below, not swallowed
            outcome.put((False, exc))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise BackendCallTimeout(getattr(fn, "__name__", repr(fn)), seconds)
    ok, value = outcome.get()
    if ok:
        return value
    raise value


_UNRESOLVED = object()
"""`_top_window_at`'s answer when the geometry source cannot say which window
is on top at a point -- distinct from None, which is its answer when the
source can say and says none is."""

_UNPLACED = -1_000_000
"""Below this, an x or y is a "no position" marker rather than a coordinate.

AT-SPI's own marker is INT_MIN (-2147483648), which is what GTK reports for a
component that is not showing. The threshold is deliberately far looser than
that exact value, so a toolkit picking a different large negative is caught
too, and deliberately far below any real coordinate: a window dragged off the
left of a multi-monitor desktop lives in the thousands, not the millions.
"""


class AtspiBackend(GUIBackend):
    """Element automation over the accessibility bus."""

    name = _BACKEND_NAME

    def __init__(self, environment=None, call_timeout: float = _DEFAULT_CALL_TIMEOUT):
        """Connect to the accessibility bus through dogtail.

        `call_timeout` is the budget every method on *this backend* gives a
        single underlying AT-SPI call before treating it as hung rather than
        slow and raising `BackendCallTimeout` -- `find_elements`, `extents`,
        `element_at`, `windows`, `active_window`, `activate_window`,
        `is_window_viewable` and `geometry` all honor it. See that error's
        and `_run_bounded`'s own docstrings for why this exists and why it
        is a worker-thread join rather than a `signal.alarm`. Settable per
        session via `connect(backend_options={"atspi": {"call_timeout": ...}})`.

        Known limitation: `Element`'s own methods and properties are bounded
        too, but to the module-level `_DEFAULT_CALL_TIMEOUT` rather than to
        this value -- an `Element` wraps a bare dogtail node and holds no
        reference back to the backend that produced it, and elements are
        also built by `Element.parent`/`children`/`find` while walking, far
        from any backend. So overriding `call_timeout` changes the budget on
        backend calls only; element calls keep the default. Both defaults
        are the same number, so this only diverges for a caller that
        overrides it.
        """
        tree = _dogtail()
        if tree is None:
            if not a11y_bus_reachable():
                raise BackendUnavailable(
                    "the accessibility bus did not answer (the address "
                    "libatspi would connect to -- from "
                    "$AT_SPI_BUS_ADDRESS, the AT_SPI_BUS property on the X "
                    "root window, or org.a11y.Bus on the session bus -- was "
                    "not reachable). Install at-spi2-core, or start "
                    "at-spi-bus-launcher; a headless or container session "
                    "often has neither. Importing dogtail without it aborts "
                    "the process, so this refuses rather than trying"
                )
            raise BackendUnavailable(
                "dogtail is not installed; pip install 'pyguitest[atspi]'"
            )
        self._tree = tree
        self.environment = environment
        self._window_geometry_source: Any = None
        self._call_timeout = call_timeout
        # Verdicts from `_app_coords_trustworthy`, by pid. A fact about the
        # application, asked once per session and remembered -- see that
        # method.
        self._app_coords_verified: dict[int, bool] = {}
        self._activation_first_miss: tuple[Any, float] | None = None
        """The window and time of the activation miss on record, if any.

        The capability is withdrawn on a second *independent* miss, never
        the first: a slow manager or a one-off focus-stealing refusal
        should not take WINDOW_ACTIVATE down for the session off a single
        read, and the latch has no reset. Independent means another window,
        or the same window after the retry burst has gone quiet --
        `Session.focus_window` re-asks the same window every ~1.1s inside
        one call, and counting those retries as evidence burned the whole
        grace ~2.2s into a single transient refusal. See `activate_window`.
        """
        self._activation_verified = False
        """Whether `activate_window` has already been seen to work here.

        Set on the first activation that the window really took, so the
        read-back costs one call per session rather than one per
        activation. See `activate_window`.
        """
        self._activation_broken = False
        """Whether `activate_window` has been seen to do nothing here.

        `capabilities` withdraws WINDOW_ACTIVATE once set, so a composite
        re-routes to a member that can carry it out.
        """
        self._geometry_reader_broken = False
        """Whether `geometry()` has already failed in its reader.

        `capabilities` withdraws WINDOW_GEOMETRY once this is set, because
        the declaration rests on `_screen_coords_trustworthy` -- an
        X11-versus-Wayland question that says nothing about whether
        dogtail's reader runs here. It cannot be probed up front: dogtail
        needs a real accessible to read and `capabilities` is evaluated at
        composition, so the first failure is the probe. See `geometry`.
        """

    def set_window_geometry_source(self, backend):
        """Let `backend` correct this one's element coordinates on Wayland.

        Wired by `backends/__init__.py::_combine` when a sibling backend in
        the same session (gnomeshell, say) provides `Capability.
        WINDOW_GEOMETRY` -- never by a caller directly. `backend` needs
        `windows()` and `geometry(window)`; see `_placed_extents` for how
        they get used.
        """
        self._window_geometry_source = backend

    @property
    def _screen_coords_trustworthy(self):
        # A pure Wayland client is never told its position on screen, so the
        # extents it reports through AT-SPI cannot be trusted as screen
        # coordinates. Under X11 and XWayland they can.
        """Whether AT-SPI screen coordinates can be believed in this session."""
        return (
            self.environment is None
            or self.environment.session_type is not SessionType.WAYLAND
        )

    @property
    def _mixes_native_clients(self):
        """Whether X11 clients share this session with native Wayland ones."""
        return (
            self.environment is not None
            and self.environment.session_type is SessionType.XWAYLAND
        )

    @property
    def _element_coords_trustworthy(self):
        """Whether ELEMENT_GEOMETRY specifically can be trusted.

        Everything `_screen_coords_trustworthy` already covers, plus one
        more case: a pure Wayland client's AT-SPI rectangle is not garbage,
        it is *window-relative* reported as if it were screen-absolute
        (confirmed live, Debian 13 GNOME/Mutter: the toplevel frame's own
        extents come back `(0, 0, ...)`, and a child inside it comes back at
        its true offset *within* that frame). Add a window's real screen
        position -- known accurately only through something that is *told*
        it, like the gnomeshell extension's `ListWindows` -- and the
        element rectangle becomes correct. `set_window_geometry_source`
        is how one gets wired in; `_placed_extents` does the lookup and the
        add.
        """
        return (
            self._screen_coords_trustworthy or self._window_geometry_source is not None
        )

    @property
    def capabilities(self):
        """Element access, plus window listing and geometry where trustworthy."""
        caps = {
            Capability.ELEMENT_TREE,
            Capability.ELEMENT_ACTION,
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_ACTIVATE,
        }
        if self._screen_coords_trustworthy and not self._geometry_reader_broken:
            caps.add(Capability.WINDOW_GEOMETRY)
        if self._activation_broken:
            # Measured not to work on this session -- see `activate_window`.
            caps.discard(Capability.WINDOW_ACTIVATE)
        if self._element_coords_trustworthy:
            caps.add(Capability.ELEMENT_GEOMETRY)
        return CapabilitySet(caps)

    def _window_frame(self, node):
        """`node`'s toplevel alone; `_ascent` for the walk's other finding."""
        frame, _crossed = self._ascent(node)
        return frame

    def _ascent(self, node):
        """`node`'s toplevel, and whether the walk crossed an overlay.

        The toplevel is the node every rectangle of its window hangs off.

        The nearest ancestor with a window role, or -- where no ancestor
        carries one -- the application's direct child `node` sits under,
        whatever role that child publishes. None for a node outside any
        application (the desktop itself, an application node).

        The second stop is what makes the ascent complete rather than merely
        usual. `windows()` lists an application's direct children by role,
        and `Role.WINDOW_ROLES` now names every toplevel role GTK and Qt were
        measured publishing; but a toolkit is free to invent another, and a
        node under one of those still has a window -- the direct child is
        it, by construction, since AT-SPI hangs every toplevel straight off
        its application. Before this, a GTK3 `file chooser` or an `alert`
        was ascended straight *through*, the walk ran out at the application
        and every control in a Save or message dialog had no window to be
        placed in; measured live on all seven desktops.

        One bounded call for the whole ascent rather than one per level:
        `.roleName` and `.parent` are live bus round trips of exactly the
        shape `_run_bounded` exists for, and bounding each separately would
        pay for a worker thread per level of the tree.

        `crossed` is True where the walk met one of `_OVERLAY_ROLES`
        STRICTLY ABOVE `node` -- a menu, popup menu or tool tip the toolkit
        renders as its own surface while hanging it, accessibility-wise,
        under the control that opened it -- or where `node` itself is one
        of `_OVERLAY_SURFACE_ROLES`, the roles that ARE the floating
        surface. A role-`menu` node asked about directly is decided by its
        PARENT: under a menu bar it is GTK's slot that OPENS the popup, and
        the slot's own rectangle is in the window's plane -- measured live
        on GNOME, KDE and COSMIC, where the capture check clicks the
        opener's extents center and the menu opens; refusing it broke that
        check. Under anything else it is the floating surface itself -- GTK
        gives a context menu the same `menu` role while hanging it under
        the control it serves -- and counts. The slot's children still
        cross `menu` as an ancestor either way. The one walk answers both
        questions, because the second is only ever asked about geometry the
        first anchors: see `_placed_extents` for what a GTK overlay does to
        window-relative coordinates.
        """

        def ascend():
            frame = node
            crossed = False
            asked_node = True
            asked_menu = False
            for _ in range(_MAX_DEPTH + 1):
                role_name = frame.roleName
                if asked_menu:
                    # The asked node was a bare `menu`, and this level is
                    # its parent -- which is what tells the two apart: under
                    # a menu bar it is GTK's SLOT, whose own rectangle is in
                    # the window's plane; anywhere else it is the floating
                    # surface itself (a context menu attached to an ordinary
                    # control), as unplaceable as its items.
                    asked_menu = False
                    if role_name != "menu bar":
                        crossed = True
                if role_name in Role.WINDOW_ROLES:
                    return frame, crossed
                if role_name in _OVERLAY_ROLES and (
                    not asked_node or role_name in _OVERLAY_SURFACE_ROLES
                ):
                    # A popup menu or tool tip counts even as the asked
                    # node: its own rectangle is the overlay's box in the
                    # overlay's space, exactly as unplaceable as its
                    # items'. A `menu` asked about directly is decided one
                    # level up, by its parent (see `asked_menu`).
                    crossed = True
                elif asked_node and role_name == "menu":
                    asked_menu = True
                asked_node = False
                try:
                    parent = frame.parent
                except Exception:  # noqa: BLE001 - a reaped node has no parent
                    return None, crossed
                if parent is None:
                    return None, crossed
                if parent.roleName == _APPLICATION_ROLE:
                    # An asked `menu` hanging straight off the application
                    # has no menu bar above it: the surface case.
                    return frame, crossed or asked_menu
                frame = parent
            return None, crossed

        try:
            return _run_bounded(self._call_timeout, ascend)
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - a reaped node cannot be walked up from
            return None, False

    def _gtk_toolkit(self, node):
        """Whether `node`'s application says it is GTK, read bounded.

        The gate on the overlay refusal in `_placed_extents`, because the
        failure is GTK's: Qt translates an overlay's coordinates into the
        frame's space and composes correctly (measured on GNOME and KDE).
        Unreadable -- no application node, a toolkit that will not answer --
        is False: an unverifiable toolkit keeps the composed answer rather
        than refusing on a guess, which is this module's usual direction
        for "cannot tell".
        """

        def read():
            application = node.get_application()
            if application is None:
                return ""
            return application.get_toolkit_name() or ""

        try:
            toolkit = _run_bounded(self._call_timeout, read)
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - an unknowable toolkit is not GTK
            return False
        return toolkit.strip().lower().startswith("gtk")

    def _source_rects(self, frame, size=None):
        """Every rectangle the geometry source has for `frame`, best first.

        `_source_listings` without the windows: the `(x, y, width, height)`
        of each, for a caller that only compares positions
        (`_verify_app_coords`).
        """
        return [rect for _window, rect in self._source_listings(frame, size)]

    def _source_listings(self, frame, size=None, scoped=False):
        """Every listing the geometry source has for `frame`, best first.

        The windows carrying `frame`'s pid, or -- only when no window
        carries it at all -- the ones sharing its title; each as
        `(window, rect)`, the source's own `Window` and the
        `(x, y, width, height)` it reports for it, with any whose geometry
        cannot be read left out, so an application with one unreadable
        toplevel is still placed by its others. The window is kept beside
        the rectangle because it is the identity `_on_top` compares against
        the source's `window_at` answer: two listings can share a rectangle
        -- a dialog sized and placed exactly over its parent -- and only the
        window itself tells them apart.

        Pid is normally the only identity the two backends share -- their
        Window objects are never the same object -- and the title fallback
        is not a nicety for a frame missing its pid but a structural gap in
        one source: `zcosmic_toplevel_info_v1`, the protocol `cosmic.py`'s
        `windows()` is built on, has no pid-bearing event at all in its v3
        spec, confirmed against the protocol XML, so every Window that
        backend returns has `pid=None`, always. Title is a weaker identity
        (two windows could share one), but it is the only one that source
        can ever offer, and this project's own `windows()` matching
        elsewhere already accepts the same tradeoff.

        But pid names an *application*, not a window, and an application
        with a dialog up has two. Measured live on GNOME, KDE and COSMIC:
        the source listed the main window first, every control in the
        dialog was placed by the main window's position, and a dialog's
        OK button came back hundreds of pixels from where it was. So the
        list is ranked, not taken in listing order: a window whose title
        matches the frame's own name first, then by how closely its size
        matches `size` (the frame's own, in the toolkit's reckoning). And
        with `size` given, a window further from it than `_MAX_DECORATION`
        on either axis is not a candidate at all -- it is one of the
        application's other toplevels, and the caller is better told there
        is nothing to place against than placed in the wrong window.

        Two refinements to that, both from the same live measurement -- a
        GTK3 `GtkAssistant` the application never titled, on Debian and
        Ubuntu GNOME, placed by the application's main window and reported
        forty pixels off:

        An *empty* title matches an empty one. Within the pid-matched set
        the frame's name and the window's title are compared as they are,
        so a nameless frame ranks its application's untitled window above
        its titled main window the same way a named frame ranks the window
        carrying its name first. Only the fallback for a source that lists
        no pid at all still needs a non-empty title, since there an empty
        one would match every untitled window on the desktop.

        With `scoped` set -- a lookup the caller has narrowed to one process,
        `element_at(pid=)` -- the title fallback admits only windows whose
        pid the source does *not* know. The scope is a promise that the
        answer comes from that process, and a window the source positively
        attributes to another one, however its title reads, would place the
        process's widgets at another process's coordinates: process 42's
        untitled-by-the-compositor `Editor` placed by process 99's `Editor`.
        Unscoped the fallback stays as wide as it was, because there the
        differing pid can be the *same* process seen through two lenses --
        a sandboxed application whose accessibility connection goes through
        a proxy answers the bus's pid query with the proxy's pid, while the
        compositor lists the real one -- and the title is what still pairs
        them.

        On a source that knows *no* pids the floor this can promise is the
        title and the size filter, and that is worth stating plainly: a
        frame whose own window the compositor has not mapped yet, against
        another process's window of the same name and a plausible size, is
        a pairing nothing here can rule out -- the ranking separates two
        *listed* windows that tie (`_placement` refuses them), but a lone
        listing has nothing to tie with. The alternative is to refuse every
        scoped lookup on COSMIC and on kdotool's KDE, which is to withdraw
        `element_at(pid=)` from the two desktops it was added for; the
        tradeoff is taken deliberately, and `window_at` is what a caller
        checks an answer against when it must be certain.

        And a window whose size differs from `size` in *opposite directions*
        on the two axes -- wider but shorter, or narrower but taller -- is
        not a candidate either, whatever the magnitudes. Decoration can only
        make a window larger than its content on both axes (server-side
        titlebar and borders) or smaller than the toolkit's shadow-inclusive
        reckoning on both (client-side shadows), never one of each; a
        listing that is one of each is a different window that happened to
        fall within `_MAX_DECORATION`, which the assistant's main window did
        (41 narrower, 52 taller) with a smaller misfit than the assistant's
        own listing, 52 off on both axes for Mutter's shadow.
        """
        return [
            listing for _rank, listing in self._ranked_listings(frame, size, scoped)
        ]

    def _ranked_listings(self, frame, size=None, scoped=False):
        """`_source_listings` with each listing's rank, best first.

        `(rank, (window, rect))` pairs, where the rank is the
        `(title-mismatch, misfit)` tuple the ordering is by -- see
        `_source_listings`, which is this without the ranks and is what
        every caller comparing rectangles wants.

        The ranks are kept for the one caller that has to pick a *single*
        window and not merely a best-first order: two of an application's
        toplevels can rank equally -- same title, same size -- and the
        stable sort then hands both of that application's frames the same
        first listing, which places one of them by the other's window.
        `_placement` compares the first two ranks to tell that apart from a
        clear best.
        """
        if self._window_geometry_source is None:
            return []
        try:
            windows = self._window_geometry_source.windows()
        except Exception:  # noqa: BLE001 - a sibling backend's own failure is not ours
            return []
        pid = _frame_pid(frame)
        # Bounded like every other bus read in this module -- `_node_attr`'s
        # own helper rather than a bare attribute read, so a frame whose
        # name hangs cannot hang the geometry lookup that needed it.
        title = _node_attr(frame, "name", None) or ""
        matched = []
        if pid is not None:
            matched = [w for w in windows if getattr(w, "pid", None) == pid]
        if not matched and title:
            matched = [
                w
                for w in windows
                if getattr(w, "title", None) == title
                and (not scoped or getattr(w, "pid", None) is None)
            ]
        ranked = []
        for window in matched:
            rect = self._source_rect(window)
            if rect is None:
                continue
            misfit = 0
            if size is not None:
                dw = size[0] - rect[2]
                dh = size[1] - rect[3]
                if abs(dw) > _MAX_DECORATION or abs(dh) > _MAX_DECORATION:
                    continue
                if (dw > 0 and dh < 0) or (dw < 0 and dh > 0):
                    continue
                misfit = abs(dw) + abs(dh)
            same_title = (getattr(window, "title", None) or "") == title
            ranked.append(((0 if same_title else 1, misfit), (window, rect)))
        # A stable sort: windows the ranking cannot separate keep the
        # source's own order, which is all the old first-listed rule was.
        ranked.sort(key=lambda item: item[0])
        return ranked

    def _source_rect(self, window):
        """`(x, y, width, height)` the geometry source reports for `window`, or None."""
        try:
            geom = self._window_geometry_source.geometry(window)
        except Exception:  # noqa: BLE001 - a sibling backend's own failure is not ours
            return None
        if geom is None:
            return None
        return (geom[0], geom[1], geom[2], geom[3])

    def _shadow_margins(self, frame):
        """How far in from `frame`'s own top-left its content starts, per axis.

        `(left, top)` in the frame's WINDOW coordinates -- the smallest x
        and the smallest y among its first `_SHADOW_PROBE_CHILDREN` direct
        children that have a rectangle -- or None on an axis no child
        answers for.

        What a client-side-decorated GTK3 toplevel does not say about
        itself and its children do: the frame's own rectangle counts the
        drop shadow GTK draws around a CSD window, so it is bigger than the
        window the compositor places, and the content sits inset from its
        corner by the shadow's width. Measured live on GNOME (Adwaita): a
        472x289 frame for a 420x237 window, the titlebar at (26, 23); on
        COSMIC a 460x277 frame for 420x237, content at (20, 20); on KDE
        a GTK3 file chooser 1186x963 for 1096x873, content at (45, 45).
        No node reports the margin as such, but the children all start at
        it, which is why the minimum over them recovers it -- when one of
        the probed children is the titlebar. A `GtkAssistant`'s header
        panel reports no rectangle at all (niri, GTK 3.24), so the minimum
        there is the first page's content at (46, 80), which is why
        `_client_inset` bounds the answer by half the size difference
        rather than trusting it outright.
        """
        try:
            children = _run_bounded(
                self._call_timeout,
                lambda: list(frame.children)[:_SHADOW_PROBE_CHILDREN],
            )
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - a dead frame has no children
            return (None, None)
        left = top = None
        for child in children:
            rect = self._raw_extents(child, window=True)
            if rect is None:
                continue
            left = rect[0] if left is None else min(left, rect[0])
            top = rect[1] if top is None else min(top, rect[1])
        return (left, top)

    def _client_inset(self, frame, own, placed):
        """Where the compositor's rectangle sits in the toolkit's, per axis.

        `(dx, dy)` such that `placed`'s origin, minus it, is the screen
        position of `own`'s WINDOW-coordinate origin -- the point every
        WINDOW-coordinate rectangle in the frame is measured from. `own` is
        `frame`'s own rectangle in WINDOW coordinates, `placed` the geometry
        source's rectangle for the same window; the two differ by exactly
        the window's decorations, which is what this reads off them, one
        axis at a time from the size difference `d = own - placed`:

        * `d < 0`: the compositor's window is *bigger* -- server-side
          decorations, a titlebar and border the toolkit never sees (28px
          on KDE Breeze, 36 on COSMIC, 40 on Mutter, measured for both GTK3
          and Qt). The border is split evenly between the two sides and
          the rest is the titlebar, so the client's origin is that far
          *inside* the compositor's rectangle.
        * `d == 0`: nothing decorates either rectangle differently, and
          the frame's own WINDOW origin is the whole story -- (0, 0) for
          a native Wayland client or a GTK4 one (measured: the compositor
          and the toolkit agree on 420x200 exactly), or wherever a toolkit
          puts it.
        * `d > 0` with a non-zero origin: the toolkit's rectangle is the
          bigger one *and it says by how much* -- GTK3 under X11 reports
          its frame as (0, -37, 420, 237) in WINDOW coordinates against a
          (420, 200) client window, the 37 being the window manager's
          titlebar it was told about. The WINDOW origin already sits on
          the client's corner, so no inset is needed.
        * `d > 0` from (0, 0): the toolkit's rectangle is bigger and says
          nothing about why -- a client-side shadow, GTK3's CSD, which
          `_shadow_margins` reads off the children instead. Clamped to
          *half* the size difference: the top-left margin is the shadow's
          near side, and a shadow is drawn symmetric or offset downward
          (Adwaita's is 26 left of 52 and 23 top of 52), never toward the
          top-left, so a child starting further in than half the
          difference is content laid out with padding, not the shadow.
          The clamp was the whole difference until 2026-11-04, when a
          `GtkAssistant` on niri -- whose header reports no rectangle, so
          the first child with one was the page's content at (46, 80) --
          placed its button 30px too high, measured by a click sweep;
          half the difference puts it within 4px. Half the difference
          outright where no child answers at all.

        Every case was measured live before it was written down -- see
        `tests/test_atspi.py`'s placement tests for the numbers -- and the
        four together are what let one placement rule serve GTK3, GTK4 and
        Qt on five compositors and X11 alike.
        """
        inset = [0, 0]
        margins = None
        dw = own[2] - placed[2]
        dh = own[3] - placed[3]
        for axis, d in enumerate((dw, dh)):
            if d < 0:
                side = (-dw) // 2 if dw < 0 else 0
                inset[axis] = -side if axis == 0 else -max((-dh) - side, 0)
            elif d == 0:
                inset[axis] = own[axis]
            elif own[axis] != 0:
                inset[axis] = 0
            else:
                if margins is None:
                    margins = self._shadow_margins(frame)
                margin = margins[axis]
                inset[axis] = d // 2 if margin is None else max(0, min(margin, d // 2))
        return (inset[0], inset[1])

    def _window_origin(self, frame):
        """The screen position of `frame`'s WINDOW-coordinate origin, or None.

        What turns a WINDOW-coordinate rectangle anywhere in `frame` into a
        screen one by addition: the geometry source's best rectangle for
        the frame (`_source_rects`), corrected for the decorations the two
        sides count differently (`_client_inset`). None where the source
        lists nothing plausibly this window, lists two at different
        rectangles that it cannot tell apart (`_placement`), or the frame
        has no rectangle of its own to compare against.
        """
        placement = self._placement(frame)
        return None if placement is None else placement[0]

    def _placement(self, frame, scoped=False):
        """`_window_origin`'s answer paired with the listing it came from.

        `(origin, listing)`: the screen position of `frame`'s
        WINDOW-coordinate origin, and the `(window, rect)` the geometry
        source lists for the window the frame was placed by -- the source's
        own `Window` and the rectangle `_source_rect` reports for it -- so a
        caller can tell two of an application's toplevels apart by which
        listing each one landed on, and hold that listing against the
        source's `window_at` (`_hits_in` and `_on_top` do). `scoped` is
        `_source_listings`'. None exactly where `_window_origin` is, plus
        one case that list cannot express: two of the application's windows
        that rank *equally* for this frame and sit at different rectangles.
        Same title, same size -- two documents of one editor, a dialog
        shaped like the window it sits over -- and the ranking has nothing
        left to separate them with, so the stable sort gives each of the
        application's frames the same first listing: one frame is then
        placed by the other frame's window, hundreds of pixels out, and
        `_on_top` is handed two hits claiming the same listing, which it
        reads as one window and cannot arbitrate. Both the misplacement and
        the false agreement are a guess; None says so, and a caller gets no
        rectangle rather than another window's. A tie whose listings share
        one rectangle is not ambiguous *here* -- either choice places the
        frame identically -- and goes through as before, left for `_on_top`
        to hold against `window_at` as it always was.
        """
        own = self._raw_extents(frame, window=True)
        if own is None:
            return None
        ranked = self._ranked_listings(frame, size=own[2:], scoped=scoped)
        if not ranked:
            return None
        tied = [listing for rank, listing in ranked if rank == ranked[0][0]]
        if len({rect for _window, rect in tied}) > 1:
            return None
        _window, rect = ranked[0][1]
        inset = self._client_inset(frame, own, rect)
        return (rect[0] - inset[0], rect[1] - inset[1]), ranked[0][1]

    def _placed_extents(self, node):
        """`node`'s screen rectangle, placed by its window rather than reported.

        For an element whose toolkit does not know where it is on screen:
        its rectangle in WINDOW coordinates -- relative to its own toplevel,
        the one coordinate space every toolkit measured fills in truthfully
        -- plus the toplevel's real screen position from the geometry
        source, via `_window_origin`. None where the node has no rectangle
        at all; CapabilityUnsupported where it has one and the window
        cannot be placed, which is a different fact and must not read as
        the first.

        Not None in that case because None means "this element has no
        rectangle", which a caller reads as a fact about the element. Here
        the element has a perfectly good window-relative rectangle and the
        *window* has no position to add, so nothing can turn it into a
        screen one. Returning None conflates the two and lands in the
        caller as `TypeError: cannot unpack non-iterable NoneType object`
        from unpacking the result, which names neither cause. Confirmed
        live on niri 26.04, where `tile_pos_in_workspace_view` is null even
        for an on-screen tiled window (see NiriBackend._rect) and so every
        element in the tree hit this path.
        """
        rect = self._raw_extents(node, window=True)
        if rect is None:
            return None
        frame, crossed_overlay = self._ascent(node)
        if crossed_overlay and self._gtk_toolkit(node):
            # GTK renders a menu, popup menu or tool tip as its own surface
            # while hanging it, accessibility-wise, under the control that
            # opened it -- so the walk above anchors to the main frame while
            # GTK answers the node's "window" rectangle in the OVERLAY's
            # space. Composed, that is confidently wrong by the popup's
            # whole offset: measured on GNOME Wayland, a menu item placed
            # ABOVE its own window's top edge, and a harness click aimed by
            # it landed on nothing. The two spaces cannot be told apart
            # geometrically (the wrong answer still intersects the frame's
            # box, like any half-scrolled child), so GTK's overlays refuse
            # typed -- the same honesty COSMIC's two-window listing already
            # forces for its popups. Qt translates overlay coordinates into
            # the frame's own space (measured correct on GNOME, KDE), so
            # only GTK is refused.
            size = f"{rect[2]}x{rect[3]}"
            raise CapabilityUnsupported(
                Capability.ELEMENT_GEOMETRY,
                self.name,
                "this element sits in a GTK menu or tool tip, whose AT-SPI "
                "rectangle is reported in the overlay's own coordinates "
                "while the overlay hangs under the control that opened it "
                "-- composed against the window's origin the answer is "
                "wrong by the popup's whole offset (measured on GNOME "
                "Wayland: a menu item placed above its own window). The "
                f"element itself is fine: its size is {size}. Drive it "
                "through its accessible action or the keyboard instead of "
                "a coordinate",
            )
        origin = None if frame is None else self._window_origin(frame)
        if origin is None:
            size = f"{rect[2]}x{rect[3]}"
            if not self._screen_coords_trustworthy:
                raise CapabilityUnsupported(
                    Capability.ELEMENT_GEOMETRY,
                    self.name,
                    "this element's AT-SPI rectangle is window-relative on "
                    "a native Wayland session and the compositor reports no "
                    "position this window can be placed by -- none at all, "
                    "or two of the application's windows it cannot tell "
                    "apart -- so it cannot be made "
                    "screen-absolute. The element itself is fine: its size "
                    f"is {size}. Ask "
                    "is_window_viewable whether the window is on screen, and "
                    "drive the element through its accessible action rather "
                    "than a coordinate",
                )
            if self._window_geometry_source is None:
                raise CapabilityUnsupported(
                    Capability.ELEMENT_GEOMETRY,
                    self.name,
                    "this element's application reports its window at the "
                    "screen's corner in both coordinate types, which is what "
                    "a client never told where its window is reports wherever "
                    "it sits -- and this connection has no backend that could "
                    "say where that is. An X11 client genuinely at (0, 0) "
                    "reads the same from here, so this refuses rather than "
                    "risk a coordinate that is wrong for the other kind. The "
                    f"element itself is fine: its size is {size}. Connect "
                    "without naming backends, or name one that reports window "
                    "geometry beside this one, or drive the element through "
                    "its accessible action rather than a coordinate",
                )
            raise CapabilityUnsupported(
                Capability.ELEMENT_GEOMETRY,
                self.name,
                "this element's application reports AT-SPI Component "
                "extents that do not agree with its real window position "
                "from a sibling backend -- a toolkit that is never told "
                "where its window is (GTK4 answers (0, 0) for every element "
                "it owns, on X11 as on Wayland) -- and that backend lists no "
                "window the element's own, window-relative rectangle can be "
                "placed against: none of a plausible size, or two the "
                "ranking cannot tell apart. The element itself is "
                f"fine: its size is {size}. Wait for the window to be "
                "mapped, or drive the element through its accessible action "
                "or keyboard focus instead of a coordinate",
            )
        return (rect[0] + origin[0], rect[1] + origin[1], rect[2], rect[3])

    # -- elements ----------------------------------------------------------

    def root_element(self):
        """The root of the accessible tree."""
        self.require(Capability.ELEMENT_TREE)
        return Element(self._tree.root)

    def find_elements(
        self,
        role=None,
        name=None,
        within=None,
        enabled=None,
        visible=None,
        description=None,
        predicate=None,
    ):
        """Search the accessible tree.

        `name`/`description` take a plain string (exact match) or a compiled
        regex (`.search()`). `enabled`/`visible` filter on element state.
        `predicate` is an arbitrary `Element -> bool` for anything else --
        combined with `Element.parent`/`.children`/`.is_ancestor_of`, it
        covers ancestor/descendant queries without a dedicated relation API.
        """
        self.require(Capability.ELEMENT_TREE)
        node = within.node if within is not None else self._tree.root
        pred = _build_predicate(role, name, enabled, visible, description, predicate)
        candidates = _collection_candidates(node, role, self._call_timeout)
        if candidates is None:
            children = _run_bounded(self._call_timeout, node.findChildren, pred)
            return [Element(n) for n in children]
        # Collection already applied the role filter server-side; the same
        # predicate the walk uses still runs, so name/enabled/visible/
        # description/the caller's own predicate/entry-as-text are byte-for-byte
        # identical -- only the traversal changed. Bounded as one step, the way
        # the walk's findChildren is, rather than per candidate.
        try:
            kept = _run_bounded(
                self._call_timeout, lambda: [n for n in candidates if pred(n)]
            )
        except AttributeError:
            # The fast path runs the predicate over raw `get_matches` nodes.
            # Dogtail patches `Atspi.Accessible` so `.roleName`/`.name`/
            # `.showing`/`.sensitive` answer on them (that is what makes this
            # path valid -- see _collection_candidates), but a caller's own
            # predicate could still reach for something only dogtail's Node
            # wrapper provides, which a raw match would not carry. Rather than
            # fail a search the walk would have answered, fall back to the walk
            # -- keeping this path a pure optimization that never diverges from
            # the tree walk, which is exactly what its result is validated to be.
            children = _run_bounded(self._call_timeout, node.findChildren, pred)
            return [Element(n) for n in children]
        return [Element(n) for n in kept]

    def find_element(
        self,
        role=None,
        name=None,
        within=None,
        enabled=None,
        visible=None,
        description=None,
        predicate=None,
    ):
        """The first match, or None."""
        matches = self.find_elements(
            role=role,
            name=name,
            within=within,
            enabled=enabled,
            visible=visible,
            description=description,
            predicate=predicate,
        )
        return matches[0] if matches else None

    def extents(self, element):
        """An element's (x, y, width, height) in screen coordinates, or None."""
        self.require(Capability.ELEMENT_GEOMETRY, _WAYLAND_COORDS)
        return self._extents(element.node)

    def same_element(self, a, b):
        """True where the two wrappers name one accessible; None otherwise.

        None rather than False for a mismatch, deliberately: an application
        registered twice on the accessibility bus has two objects for each
        of its widgets, equal by nothing this can read, and
        `Session.pointer_reaches`'s field-by-field comparison exists exactly
        for that pair -- a False from here would forbid it. So this only
        ever short-circuits the match it is sure of; the mismatch judgement
        stays the caller's.
        """
        try:
            return True if a.node == b.node else None
        except Exception:  # noqa: BLE001 - an unreadable identity is no answer
            return None

    def element_at(self, x, y, *, pid=None):
        """The most specific element at a screen point, or None.

        `pid` scopes the hit-test to one process's applications. It is the one
        way this answers on a pure Wayland session (see the closing paragraph):
        a caller that has already placed the window a point landed in -- the
        recorder does, through a window backend that resolves stacking -- names
        its process here, and only that process's toplevels are placed and
        asked. The sweep that is refused unscoped is affordable scoped to one
        application, and the stacking the unscoped sweep could not resolve was
        resolved by whatever chose the pid.

        Every application is asked, because the accessible tree has no root
        that hit-tests: `get_accessible_at_point` answers about one
        component's own children, so the walk has to start at each frame
        and descend from whichever claim the point.

        The *smallest* of those answers wins, not the first. The tree
        carries no stacking order -- AT-SPI's z-order is optional and
        almost never implemented -- and application order is arbitrary, so
        specificity is the only signal available. It matters live: on GNOME
        the shell publishes a full-screen `panel`, so first-wins returned
        that same panel for every point on the desktop, whatever window was
        actually there. A caller needing certainty about which window it
        landed in should check the answer against `window_at`.

        Every answer along the way must survive its own extents: a node is
        only accepted where the rectangle it reports contains the point it
        was looked up at. A toolkit that reports widgets in *window*
        coordinates -- a native Wayland GTK4 client cannot do otherwise,
        since it is never told where it sits -- otherwise claims points
        hundreds of pixels away and answers them with a real, named widget.
        Seen live: a terminal's "New Terminal" button, extents (0, 0, 34,
        34), returned for a point at (49, 83). An application publishing no
        extents at all drops out for the same reason, since nothing it says
        can be checked.

        A toplevel whose application cannot be believed about its screen
        position (`_app_coords_trustworthy` -- GTK4 on X11, a native
        Wayland client in an XWayland session) is not skipped but asked in
        its own terms: the point is moved into the toplevel's WINDOW
        coordinates by `_window_origin` and the whole descent, hit test and
        containment check alike, runs in that space, where the toolkit's
        answers are good. Measured for the caller that needs it: the
        recorder's X11 capture resolving a click on a GTK4 window, which
        before this found nothing under the pointer at all. A toplevel
        the geometry source cannot place is left out, not believed.

        A whole application is skipped rather than believed if it raises --
        an application that exits mid-walk is ordinary, and taking the hit
        test down with it would make this fail for reasons having nothing
        to do with the point asked about.

        Refused on a pure Wayland session **unless scoped by `pid`**: unscoped,
        every toplevel on the desktop would need placing before any could be
        asked, the answer would be the compositor's to give, and the result
        would still carry no stacking order -- so `extents()` places one
        element at a time there instead, which is what the drivers use. A `pid`
        removes both objections at once: only that process's toplevels are
        placed (and a process with a geometry source to place them), and the
        caller that chose the pid already resolved which window was on top. With
        no geometry source to place window-relative rectangles onto the screen,
        even a scoped answer cannot be trusted, so that too is refused.

        Where screen coordinates are trustworthy on their own -- X11 -- the
        pid is accepted and ignored, as the `Session` contract says: every
        application is asked and the answer is whatever is really at the
        point, which is what a caller that resolved the window itself wants
        to check against, not a sweep that excludes everything but its own
        guess. The scope earns its keep on Wayland, where it is what makes the
        lookup possible at all.

        A pid names a process, though, and a process with a dialog up has two
        toplevels, both admitted by the scope. Where two *placed* toplevels
        both claim the point, the smallest-answer rule above would let a
        small control in the rear window beat a large one in the front, so
        the geometry source is asked which window is on top there
        (`_on_top`) and only that window's answer stands; if it cannot say,
        the lookup answers None rather than guess. A scoped lookup holds even
        a lone placed hit against that answer: the one toplevel that could be
        hit-tested is not thereby the one on top -- a dialog whose extents
        AT-SPI cannot read is skipped, and the main window beneath it would
        otherwise answer for a point the dialog covers. A toplevel
        hit-tested in screen coordinates has no listing to compare, so
        overlapping same-process windows there are still settled by
        specificity alone, as they always were unscoped.
        """
        scoped = pid is not None and not self._screen_coords_trustworthy
        if not self._screen_coords_trustworthy and not (
            scoped and self._window_geometry_source is not None
        ):
            raise CapabilityUnsupported(
                Capability.ELEMENT_GEOMETRY, self.name, _WAYLAND_COORDS
            )
        best = None
        best_area = None
        applications = _run_bounded(
            self._call_timeout, lambda: list(self._tree.root.applications())
        )
        hits: list[tuple[Any, bool, tuple | None, Any, bool]] = []
        for app in applications:
            if scoped and self._app_pid(app) != pid:
                continue
            hits.extend(self._hits_in(app, x, y, scoped=scoped))
        if len(hits) > 1:
            hits = self._resolve_placements(hits, scoped=scoped)
        for node, window, _placed_by, _frame, _overlay in self._on_top(
            hits, x, y, scoped=scoped
        ):
            area = self._area(node, window)
            if best is None or area < best_area:
                best, best_area = node, area
        return Element(best) if best is not None else None

    def _resolve_placements(self, hits, scoped):
        """Fill in `placed_by` where the trustworthy fast path skipped it.

        Only called once more than one toplevel has genuinely claimed the
        same point. `_hits_in` skips `_placement` entirely where screen coordinates are
        already trustworthy (the ordinary X11 case): the hit position needs
        no offset, so `placed_by` stays `None` and `_on_top` can never tell
        two such toplevels apart -- smallest-wins decides instead, however
        little that says about which one a pointer would actually reach.
        The macOS backend had this exact bug for its own stacking (see the
        CHANGELOG's "element_at now respects stacking order"), and the
        GTK4-shaped untrustworthy path here already ranks two placed
        toplevels -- this closes the same gap for the toplevels whose
        coordinates were good enough to skip placement, a Qt dialog over
        its own main window being the everyday shape of it.

        Resolving every hit's listing unconditionally would pay
        `_placement`'s ranking and inset work on every single-hit call, the
        overwhelmingly common case -- this runs only when `element_at`
        already found more than one toplevel claiming the point, so the
        common path's cost is unchanged and this is paid only where
        `_on_top` already had something to arbitrate for the scoped path.
        """
        resolved = []
        for node, window, placed_by, frame, overlay in hits:
            if placed_by is None and frame is not None:
                try:
                    placement = self._placement(frame, scoped=scoped)
                except BackendCallTimeout:
                    raise
                except Exception:  # noqa: BLE001 - a frame gone mid-walk is not an error
                    placement = None
                if placement is not None:
                    placed_by = placement[1]
            resolved.append((node, window, placed_by, frame, overlay))
        return resolved

    def _on_top(self, hits, x, y, scoped=False):
        """`hits` narrowed to the toplevel the geometry source puts on top.

        Where there is something to hold against the source: hits placed by
        two or more *different* listings both cover the point -- one
        process's overlapping windows, a dialog over its main window most
        often -- or, `scoped`, any placed hit at all, since a scoped caller
        was promised the window on top and the one toplevel that could be
        hit-tested is not thereby it. The source's `window_at` resolves
        stacking the way `windows()` is ordered, and the hit whose listing
        *is* that window -- the same `Window`, still at the same rectangle,
        so a dialog sized and placed exactly over its parent is told from it
        and a window that moved since it was placed is not mistaken for
        itself -- is the one a pointer there would reach. Hits with no
        listing (a toplevel hit-tested in screen coordinates) are not
        comparable and pass through untouched.

        Empty when the source names a window on top that none of the hits
        was placed by -- the window the caller placed has been covered by
        another process's since, say -- or names none at all there. Either
        way the hits are wrong about the point, and a wrong answer records a
        locator from the rear window, so none is the better answer.

        A source that *cannot* say (`_UNRESOLVED`) leaves a scoped lookup
        with a guess between windows, which it refuses: empty. Unscoped, the
        hits stand as they are -- that is the specificity rule the unscoped
        lookup has always applied, and a source that cannot resolve stacking
        is no reason to answer less than before it was wired in. One placed
        listing with nothing to hold it against stands on either path.

        A hit reached through an open overlay wins outright, ahead of all of
        that. A popup menu, menu or tooltip is drawn above every window the
        geometry source can rank -- it is an override-redirect native window
        the window manager does not list, so `window_at` structurally cannot
        report it on top and would otherwise name a managed window stacked
        over the popup's *owner*, dropping the visible popup for a widget
        behind it. UIA's `ElementFromPoint` and the macOS backend's
        front-most hit test already return the overlay for the same point;
        this is what brings the AT-SPI screen path to the same answer. Where
        two overlays somehow cover the point, specificity decides between
        them back in `element_at`, as for any other surviving hits.
        """
        overlays = [hit for hit in hits if hit[4]]
        if overlays:
            return overlays
        listings = {hit[2] for hit in hits if hit[2]}
        if not listings or (len(listings) < 2 and not scoped):
            return hits
        top = self._top_window_at(x, y)
        if top is _UNRESOLVED:
            return hits if len(listings) < 2 or not scoped else []
        top_listing = None if top is None else (top, self._source_rect(top))
        return [hit for hit in hits if hit[2] is None or hit[2] == top_listing]

    def _top_window_at(self, x, y):
        """The geometry source's topmost window at a point.

        The source's own `Window`, which compares equal to the one its
        `windows()` listed -- backends define window equality by handle --
        so it can be held against the listing a frame was placed by. None
        where the source lists no window there. `_UNRESOLVED` where it
        cannot say: no `window_at`, or one that fails -- a sibling backend's
        own failure is not ours, same as `_source_listings`.
        """
        source = self._window_geometry_source
        if source is None:
            return _UNRESOLVED
        try:
            if not source.supports(Capability.WINDOW_AT_POINT):
                return _UNRESOLVED
            return source.window_at(x, y)
        except Exception:  # noqa: BLE001 - a sibling backend's own failure is not ours
            return _UNRESOLVED

    def _app_pid(self, app):
        """The process id of one AT-SPI application.

        None where it will not say -- except a read that *times out*, which
        is re-raised; see below.

        Read the way `windows()` and `Element.pid` read it -- bounded, since
        nothing read off the bus goes unbounded in this module -- so an
        application that honestly cannot answer is simply not the one scoped
        for, rather than an error. One that will not answer at all is an
        error, which is the distinction the re-raise draws.

        The bound is belt and braces here rather than
        the thing that keeps a scan moving: libatspi answers
        `get_process_id` by asking the *bus daemon*
        (`GetConnectionUnixProcessID` for the application's unique name) and
        caches the result on the application, so a stalled application
        cannot stall its own pid read, and a scan past several stalled ones
        does not pay a timeout each.
        """
        try:
            return int(_run_bounded(self._call_timeout, app.get_process_id))
        except BackendCallTimeout:
            # Re-raised, the way `_frame_pid` and `Element.pid` already do.
            # Folded into None instead, a wedged application was exactly the
            # one a scoped `element_at` then silently skipped as "not the pid
            # asked for", answering None as if nothing were at the point --
            # and a timeout never makes a wedged application look healthy.
            raise
        except Exception:  # noqa: BLE001 - an app that will not answer is not it
            return None

    def _hits_in(self, app, x, y, scoped=False):
        """The deepest believable node under each of one app's toplevels.

        Each paired with whether it was found in WINDOW coordinates, which
        `_area` needs to read its rectangle in the same space; with the
        geometry source's listing the toplevel was placed by (None for one
        hit-tested in screen coordinates), which `_on_top` needs to tell
        two placed toplevels of one process apart; with the frame
        itself, which `_resolve_placements` needs to retroactively resolve
        a listing for a hit that skipped it here; and with whether the node
        was reached through an open overlay (a popup menu the frame's own
        point query could not see into), which `_on_top` needs because such
        a hit is drawn above every window the geometry source can rank and
        must not be dropped for one stacked over its owner. The overlay is
        looked for whether or not the frame's own rectangle covers the
        point -- a popup overhanging its owner is the owner's to answer for
        in a region the owner does not cover -- so a toplevel the point
        lies outside of can still contribute a hit, through its popup
        alone. `scoped` is
        `_source_listings`': a lookup narrowed to one process does not let
        a toplevel be placed by another process's window. The point is
        moved into that space once per toplevel, up front, and every step
        below -- `_descend`, `_past_a_container`, `_covers` -- then compares
        like with like without knowing which space it is in.

        Which space is decided the way `_extents` decides it, in the same
        order: a pure Wayland session is placed without asking
        `_app_coords_trustworthy` at all -- its contract is that it is only
        consulted where screen coordinates are already trustworthy, and a
        toolkit whose frame answers SCREEN and WINDOW extents differently
        would otherwise be *trusted* there and hit-tested in a screen space
        it was never told about. Reached on Wayland only through a `pid`
        scope, so a geometry source is wired by the time this runs.

        A toplevel that raises is skipped on its own rather than taking its
        application's others with it: a dead application fails at the
        child listing and contributes nothing either way, but a popup the
        geometry source does not list, or a frame reaped mid-walk, must not
        cost the main window beside it its answer.
        """
        found: list[tuple[Any, bool, tuple | None, Any, bool]] = []
        try:
            frames = _run_bounded(self._call_timeout, lambda: list(app.children))
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - a dead application is not an error
            return found
        for frame in frames:
            try:
                placed_by = None
                if self._screen_coords_trustworthy and self._app_coords_trustworthy(
                    frame
                ):
                    window, px, py = False, x, y
                else:
                    placement = self._placement(frame, scoped=scoped)
                    if placement is None:
                        continue
                    (ox, oy), placed_by = placement
                    window, px, py = True, x - ox, y - oy
                descended = None
                if self._covers(frame, px, py, window):
                    descended = self._descend(frame, px, py, window)
                    if window:
                        descended = self._out_of_overlay(descended, px, py)
                overlay_hit = False
                if not window:
                    # Asked whether or not the frame itself covers the
                    # point: a popup is a separate native window placed in
                    # global coordinates, which the owner's own rectangle
                    # does not bound -- a long menu overhangs a short
                    # window's bottom edge, a submenu flips outward at a
                    # screen edge -- so gating this on the owner's coverage
                    # lost every hit in the overhang to whatever sat behind
                    # the popup there. The lookup and its descent are
                    # guarded together: a popup that closes between being
                    # found and being descended raises an ordinary read, and
                    # that must fall back to the frame's own answer, not
                    # lose the whole frame to the outer `continue` and
                    # leave a single-frame lookup with nothing. A
                    # `BackendCallTimeout` still propagates -- a wedge is
                    # not a closed popup.
                    try:
                        overlay = self._open_overlay_at(frame, px, py)
                        if overlay is not None:
                            descended = self._descend(overlay, px, py)
                            overlay_hit = True
                    except BackendCallTimeout:
                        raise
                    except Exception:  # noqa: BLE001 - popup gone: keep the frame hit
                        overlay_hit = False
                if descended is not None:
                    found.append((descended, window, placed_by, frame, overlay_hit))
            except BackendCallTimeout:
                raise
            except Exception:  # noqa: BLE001,S112 - a frame gone mid-walk is not an error
                continue
        return found

    def _descend(self, node, x, y, window=False):
        """Follow the point down to the deepest node that really covers it.

        `x`/`y` are in the space `window` names -- screen, or `node`'s
        toplevel's WINDOW coordinates -- and so is every rectangle read on
        the way down.
        """
        coords = self._coord_type(window)
        for _ in range(_MAX_DEPTH):
            hit = child = _at_point(coords, node, x, y)
            if child is None or not self._covers(child, x, y, window):
                child = self._past_a_container(coords, node, x, y, window)
                if child is None and hit is not None:
                    child = self._covering_ancestor(hit, node, x, y, window)
            if child is None:
                return self._button_over_a_tab(node, x, y, window) or node
            node = child
        return node

    def _button_over_a_tab(self, node, x, y, window=False):
        """The button drawn over the tab `node` at the point, or None.

        A Qt tab bar too narrow for its tabs draws its two scroll buttons on
        top of them and publishes the buttons as the tabs' siblings, listed
        after them, so the hit test names the tab underneath. A click there
        scrolls the bar: measured on a `QTabWidget` at 1024x768, where the
        center of a tab lay under "Scroll Right" and clicking it selected
        nothing.

        SHOWING is what says a button is there to be hit. A bar whose tabs all
        fit still publishes both -- which is why this copy checks it and the
        other two need not: on Windows and macOS a bar whose tabs fit
        publishes neither button. One of three hand-synchronized copies of
        the quirk's rule, with `UiaBackend._button_over_a_tab` and
        `MacosBackend._hit`; a refinement here almost certainly belongs in
        them too.
        """
        ask = functools.partial(_run_bounded, self._call_timeout)
        try:
            if ask(lambda: node.roleName) != Role.PAGE_TAB:
                return None
            for sibling in ask(lambda: list(node.parent.children)):
                role_name = ask(lambda n=sibling: n.roleName)
                if (
                    canonical_role(role_name) == Role.PUSH_BUTTON
                    and "SHOWING" in ask(_node_state_names, sibling)
                    and self._covers(sibling, x, y, window)
                ):
                    return sibling
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - a tab bar gone mid-check has no buttons
            return None
        return None

    def _covering_ancestor(self, hit, node, x, y, window=False):
        """The nearest ancestor of `hit`, below `node`, that covers the point.

        For a toolkit that names a control for a point just outside the
        rectangle it publishes. Qt does it on every table with grid lines: the
        pixel between two cells belongs to the cell before it, whose rectangle
        stops short of it. The cell is rightly refused, but Qt's answer is the
        deepest node rather than the next one down, so refusing it with nothing
        in its place left `element_at` answering the window. Measured on a
        `QTableWidget` whose own center fell on such a line.

        None where no ancestor below `node` covers the point, or the chain
        never reaches `node`: a hit from some other part of the tree.
        """
        found = None
        for _ in range(_MAX_DEPTH):
            try:
                hit = _run_bounded(self._call_timeout, lambda n=hit: n.parent)
            except BackendCallTimeout:
                raise
            except Exception:  # noqa: BLE001 - a dead ancestor is no ancestor
                # A stale hit whose application died between the hit test
                # and this walk raises an ordinary GError here. That is the
                # same no-answer the docstring's last line already covers --
                # but raised, it escaped to `_hits_in`, which threw away the
                # whole frame, where `_descend`'s fallback still had a valid
                # answer to give.
                return None
            if hit is None:
                return None
            if hit == node:
                return found
            if found is None and self._covers(hit, x, y, window):
                found = hit
        return None

    def _out_of_overlay(self, node, x, y):
        """`node`, or the control under the point where `node` is a GTK popup's.

        The hit test's half of the refusal in `_placed_extents`: a GTK menu
        hangs under its opener while its rectangles are in its own space, so
        a WINDOW-coordinate descent compares the point with them as if they
        were in the frame's. Measured with an eight-item File menu open, the
        center of "File" itself answered "Item number 2" on GNOME and COSMIC
        and "Item number 0" on Hyprland. What is really under the point is
        the nearest ancestor outside the popup that covers it. GTK4 never
        answered with an item that was there either, so nothing right is lost.
        """
        _frame, crossed = self._ascent(node)
        if not crossed or not self._gtk_toolkit(node):
            return node

        def parent_and_role(node):
            parent = node.parent
            return parent, None if parent is None else parent.roleName

        for _ in range(_MAX_DEPTH):
            node, role_name = _run_bounded(
                self._call_timeout, lambda node=node: parent_and_role(node)
            )
            if node is None or role_name == _APPLICATION_ROLE:
                return None
            if self._covers(node, x, y, window=True) and not self._ascent(node)[1]:
                return node
        return None

    def _open_overlay_at(self, frame, x, y):
        """A currently-open popup/menu/tooltip covering the point, if any.

        `_descend` trusts the toolkit's own `getAccessibleAtPoint`, which
        only ever walks the surface it was asked about. A Qt popup menu is
        a genuinely separate native window -- AT-SPI nests its items under
        the menu item that opened it, logically, but the frame's own point
        query cannot see into it -- so an open menu covering the same point
        as something on the frame's own surface loses to it every time,
        even though the menu is what is actually drawn on top. Measured
        live: a "Tools" menu, open over the toolbar's own "100%" combo
        box, both covering one point -- the frame answered the combo box,
        and the menu, being the thing actually on screen there, has to win
        instead. Being its own native window, placed in global
        coordinates, the popup is not bounded by its owner's rectangle
        either -- a long menu overhangs a short window's bottom edge, a
        submenu flips outward at a screen edge -- which is why `_hits_in`
        asks this of every frame and not just the ones covering the point:
        gated on the owner's coverage, every hit in the overhang went to
        whatever sat behind the popup there, the same wrong answer this
        exists to correct.

        Screen coordinates only, which is why there is no `window`
        parameter: a popup is its own surface, so its WINDOW extents are
        relative to *itself*, not to the frame whose space `_hits_in`
        moved the point into -- comparing those would mix two spaces. The
        trustworthy screen path is also where the gap lives: a toolkit
        drawing its popups client-side inside the window surface (GTK4's
        popovers) is one the frame's own point query can already see into.

        Collection-gated like `_collection_candidates`, which this calls:
        an app that does not advertise Collection is asked nothing, rather
        than walked node by node on every single `element_at` call -- this
        runs on every frame of every application the lookup sweeps,
        covering or not, not just once ambiguity is already known to
        exist, so it must stay a single bounded round trip or skip itself
        entirely. `propagate_timeout=True` because a wedge
        during that query must raise, not read as "no overlay" and let
        `element_at` answer the widget behind the popup -- `_hits_in`'s own
        `BackendCallTimeout` re-raise then carries it out, as for every
        other bounded call here. `partial_roles=True` guards the same
        answer from the other side: with no walk to fall back to, one
        overlay role this typelib cannot map must cost only that role --
        bailing to None for it would read as "no overlay" and switch popup
        detection off wholesale.

        Only a *shown* match counts -- an unopened menu reports the same
        role with no SHOWING state and a zero-size rectangle, which
        `_covers` already excludes, but SHOWING is checked explicitly
        rather than relying on that alone. Smallest covering match wins
        where more than one somehow does, the same specificity rule
        `element_at` uses everywhere else.
        """
        candidates = _collection_candidates(
            frame,
            list(_OVERLAY_ROLES),
            self._call_timeout,
            propagate_timeout=True,
            partial_roles=True,
        )
        if not candidates:
            return None
        best, best_area = None, None
        for candidate in candidates:
            try:
                names = _run_bounded(self._call_timeout, _node_state_names, candidate)
                if "SHOWING" not in names:
                    continue
                if not self._covers(candidate, x, y):
                    continue
                area = self._area(candidate)
            except BackendCallTimeout:
                raise
            except Exception:  # noqa: BLE001,S112 - a popup gone mid-check is not an error
                continue
            if best is None or area < best_area:
                best, best_area = candidate, area
        return best

    def _past_a_container(self, coords, node, x, y, window=False):
        """A covering node one level further down, where the walk dead-ends.

        The descent assumes the tree nests geometrically: that a node
        covering the point has a child covering it too, which is what
        `getAccessibleAtPoint` is asked for. GtkNotebook breaks that, and
        it is not an exotic toolkit corner -- it is every application with
        tabs. A notebook publishes its page *contents* as children of the
        `page tab`, whose own rectangle is the little tab label at the top;
        so the page tab does not contain its own children, and the `page
        tab list` above it answers `getAccessibleAtPoint` with nothing at
        all for any point in the page body -- the point is in no tab's
        label. The walk stopped there and `element_at` answered with the
        tab list for every widget on the page.

        Measured on a GTK3 notebook: the page tab reports (133, 141, 54,
        30), its content filler (113, 175, 494, 312), and the `Save` button
        inside that (113, 217, 494, 34). Asked about the button's own
        center, the tab list answered `None` and the page tab answered the
        filler correctly -- so one step through the tab is all that is
        missing.

        Only taken where the ordinary descent has already failed, so it
        costs nothing on the common path, and it asks each child rather
        than searching the subtree, so it adds one level of fan-out and not
        a walk. The node it returns still has to cover the point, which is
        the invariant `element_at` rests on: a toolkit reporting widgets in
        window coordinates while being asked in screen ones is refused
        here exactly as it was before.
        """
        try:
            children = _run_bounded(self._call_timeout, lambda: list(node))
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - a dead node has no children
            return None
        for child in children:
            # One unanswerable child -- no Component interface, or gone since
            # `list(node)` -- must not abandon the rest: uncaught, it escaped
            # to `_hits_in`, which drops the whole application, a worse
            # answer than the coarse node this step exists to refine.
            # `_at_point` bounds its own call; only its own BackendCallTimeout
            # is let through here, same as everywhere else in this module.
            try:
                found = _at_point(coords, child, x, y)
            except BackendCallTimeout:
                raise
            except Exception:  # noqa: BLE001,S112 - try the next child instead
                continue
            if found is not None and self._covers(found, x, y, window):
                return found
        return None

    def _covers(self, node, x, y, window=False):
        """Whether the node's own rectangle contains the point, in one space.

        `base.rect_contains`, so the half-open edge-ownership rule every
        hit test shares lives once.
        """
        return rect_contains(self._raw_extents(node, window=window), x, y)

    def _area(self, node, window=False):
        """How much screen the node covers. Only asked of a node that does."""
        rect = self._raw_extents(node, window=window)
        return 0 if rect is None else rect[2] * rect[3]

    def _coord_type(self, window=False):
        """The AT-SPI constant naming a coordinate space: SCREEN, or WINDOW.

        From pyatspi where it imports, from `Atspi.CoordType` where it does
        not: python3-pyatspi 2.46.1 against a newer PyGObject (Debian 13,
        confirmed live) fails inside its own `import pyatspi` -- see
        `_pyatspi` -- which would make ELEMENT_GEOMETRY entirely
        unavailable there if anything here actually needed the module. All
        it ever wanted was one integer constant, and the GI enum is the
        same value from the same underlying C enum, so there is no real
        dependency on the broken import to route around.
        """
        try:
            pyatspi = self._pyatspi(Capability.ELEMENT_GEOMETRY)
        except CapabilityUnsupported:
            return _gi_window_coords() if window else _gi_screen_coords()
        return pyatspi.WINDOW_COORDS if window else pyatspi.DESKTOP_COORDS

    def _raw_extents(self, node, window=False):
        """One node's own reported rectangle, uncorrected.

        `(x, y, width, height)`, or None where it has no useful one -- see
        `_extents` for what "uncorrected" leaves open. In screen
        coordinates, or with `window=True` in WINDOW coordinates: relative
        to the node's own toplevel, the space `_placed_extents` reads in
        and `_gi_window_coords` describes.

        Goes to the Component interface rather than dogtail's own
        `Node.extents`, which retries in *window* coordinates whenever the
        screen ones come back at the origin. That heuristic rescues a
        Wayland client, which reports (0, 0) for everything -- but it hands
        back a rectangle in a different coordinate space with nothing to
        say so, and a caller comparing element rectangles against
        `geometry()`'s window one cannot tell the two apart. Here the
        caller names the space it wants and gets that one or nothing.

        What "no useful one" means is purely about *this node*: a dead
        node, an unplaced one, one with no Component interface at all.
        Whether the number this returns can be *believed* as a screen
        position is `_extents`'s question, asked once this has answered;
        keeping that question out of here is what lets `_app_coords_
        trustworthy` call this on a frame to get its raw, uncorrected
        position to check against ground truth, without it looping back
        into the same correction it is trying to verify.
        """
        coords = self._coord_type(window)

        def _get_extents():
            return node.queryComponent().getExtents(coords)

        try:
            # Bounded, not called directly: confirmed live (GhostBSD, a
            # QTreeView) that this specific call can hang completely rather
            # than raise or return -- see BackendCallTimeout's and
            # _run_bounded's own docstrings. BackendCallTimeout is let
            # through both `except Exception` clauses below rather than
            # being swallowed into "no extents" like an ordinary failure,
            # since a hang is not the same fact as an element genuinely
            # having no rectangle and callers need to tell the two apart.
            rect = _run_bounded(self._call_timeout, _get_extents)
        except AttributeError:
            # `queryComponent` is a camelCase alias PyGObject adds to
            # `Atspi.Accessible` on some builds, not a GI-native method --
            # confirmed live on PyGObject/at-spi2 2.56 (Debian 13), where it
            # does not exist at all ("'Accessible' object has no attribute
            # 'queryComponent'. Did you mean: 'get_component'?"), and
            # `get_component()` is itself deprecated there in favor of the
            # interface-cast call below. `node.get_extents()` looked like
            # the fix -- dogtail wraps it down to zero arguments and it does
            # return a rectangle -- but that wrapper cannot take an explicit
            # coord_type, which is the entire reason this method does not
            # just use it (see the class docstring above). Falling to the
            # GI-native interface call keeps that coordinate guarantee on
            # every PyGObject build instead of only the ones with the alias.
            try:
                rect = _run_bounded(
                    self._call_timeout, _gi_component().get_extents, node, coords
                )
            except BackendCallTimeout:
                raise
            except Exception:  # noqa: BLE001 - no Component interface, or a dead node
                return None
        except BackendCallTimeout:
            raise
        except Exception:  # noqa: BLE001 - no Component interface, or a dead node
            return None
        if rect is None or rect.width <= 0 or rect.height <= 0:
            return None
        # A component that is not currently shown has no position to report,
        # and AT-SPI says so by answering INT_MIN for x and y rather than by
        # failing -- usually with a 1x1 size, which slips past the check
        # above. That is not a rectangle a caller can do anything with: a
        # click point derived from it is nowhere, a containment test against
        # it is always false, and `_area` scores it 1, the *smallest*
        # possible, which is what element_at treats as most specific.
        #
        # Not rare, and not confined to odd toolkits: 177 of the 207 nodes in
        # an ordinary gedit window report it, every one of them the contents
        # of a popover or menu that has not been opened. Measured on GNOME
        # Shell 51.rc; see docs/validation.md.
        if rect.x <= _UNPLACED or rect.y <= _UNPLACED:
            return None
        return (rect.x, rect.y, rect.width, rect.height)

    def _extents(self, node):
        """One node's screen rectangle, or None where it has no useful one.

        Gets the raw, uncorrected rectangle from `_raw_extents` and then
        decides whether it means what it says -- two ways it might not,
        with one fix between them:

        **Wayland.** The rectangle is window-relative, not screen-absolute
        -- see `_element_coords_trustworthy` -- because a pure Wayland
        client is never told its own screen position. The *relative*
        numbers underneath are themselves good: a child really is offset
        from its window's top-left by what it reports, so adding the
        window's real position recovers it.

        **A toolkit that does not know where its window is, on a session
        where others do.** GTK4 answers `(0, 0)` in screen coordinates for
        every element it owns -- frame and deeply nested child alike, with
        correct sizes throughout -- on X11 exactly as on Wayland, measured
        on 4.24.1 across seven desktops; and any native Wayland client
        does the same in a session this backend classifies as XWayland
        (both `DISPLAY` and `WAYLAND_DISPLAY` set -- KDE Plasma, a GNOME
        terminal), where Qt and GTK3 X11 clients in the same session
        report real positions. Neither is a session-wide fact the way
        Wayland's is, so `_app_coords_trustworthy` decides per
        application, by checking the frame's own reported position against
        a sibling backend's independently-known real one -- cheaply
        wrong-looking (zero) is not evidence on its own, since a window
        legitimately sitting at (0, 0) must not be "corrected" into being
        wrong.

        Both are then the same problem with the same fix, which is why
        there is one: the element's rectangle in *WINDOW* coordinates --
        the space every toolkit measured fills in truthfully, GTK4
        included -- placed by its toplevel's real screen position from the
        geometry source. `_placed_extents` does that; the earlier belief
        that GTK4's answer was unrecoverable rested on reading only screen
        coordinates, where it is.
        """
        if not self._screen_coords_trustworthy:
            # Only reached at all when ELEMENT_GEOMETRY was granted, which
            # only happens with a geometry source wired in, so the placement
            # is never silently skipped for a session that actually needed it.
            return self._placed_extents(node)
        if self._app_coords_trustworthy(node):
            return self._raw_extents(node)
        return self._placed_extents(node)

    def _app_coords_trustworthy(self, node):
        """Whether `node`'s application can be believed about its own position.

        Verified against a sibling backend's independent answer rather
        than guessed from the value.

        Only ever asked when `_screen_coords_trustworthy` already says yes
        -- this narrows a session that is not Wayland but whose particular
        application still cannot be believed; see `_extents` for the full
        reasoning and the measurement behind it. False does not refuse the
        element: it sends it down the same placement path a Wayland
        session uses, `_placed_extents`.

        Deliberately not a per-value heuristic ("it's zero, so it must be
        wrong"): a window can legitimately sit at (0, 0), and dogtail's own
        retry-at-origin trick is rejected elsewhere in this module for
        exactly that reason -- it cannot tell a genuine (0, 0) from a wrong
        one. This checks the one thing that actually can: the window's own
        reported position against ground truth from a backend that never
        goes through the same, possibly-broken Component call at all.

        Cached per pid -- a fact about the application, asked once per
        session and remembered, not re-verified on every element inside it.
        Only a real verdict is cached, though: a frame the sibling backend
        does not list yet (an application still mapping its first window
        when `element_at` swept past it) is trusted *for now*, not for the
        rest of the session, or one sweep's timing would decide every
        later `extents()` on that application.

        The pid is read off `node` itself rather than off its frame -- it
        is the application's, so any of its nodes answers it, and the read
        goes to the bus daemon, not the application. That keeps the cached
        path at one bounded call per `extents()`; the walk up to the frame
        is paid only on a miss.

        Without a geometry source there is no listing to check against, so
        on X11 that path costs nothing at all and stays exactly as it was.
        An XWayland session is still asked, because the frame's own two
        rectangles settle it for the clients that are wrong there: with
        `backend="atspi"` alone, a native Wayland client's window-relative
        numbers went out as screen coordinates.
        """
        if self._window_geometry_source is None and not self._mixes_native_clients:
            return True
        pid = _frame_pid(node)
        if pid is None:
            return True
        verdict = self._app_coords_verified.get(pid)
        if verdict is None:
            frame = self._window_frame(node)
            if frame is None:
                return True
            verdict = self._verify_app_coords(frame)
            if verdict is None:
                return True
            if verdict is False and self._window_geometry_source is None:
                # An XWayland session with no compositor listing decides
                # False from the frame's two rectangles alone, and the one
                # signature it has -- SCREEN and WINDOW identical -- is
                # position-dependent: an honest undecorated X11 window AT
                # the origin carries it too, and sheds it the moment it
                # moves. A verdict a move can overturn is an answer about
                # now, not about the process, so it is re-asked per call
                # rather than latched for the session. True still latches
                # (differing rectangles are proof no move takes back), and
                # so does any verdict a geometry source stands behind.
                return verdict
            self._app_coords_verified[pid] = verdict
        return verdict

    def _verify_app_coords(self, frame):
        """The one-time check behind `_app_coords_trustworthy`.

        True or False where there was something to decide on, None where
        there was not -- no geometry source, nothing plausibly this window
        listed for the application, no readable rectangle on the frame
        itself -- so the caller can tell "verified fine" from "could not
        be checked" and cache only the former.

        The frame's two rectangles decide it on their own where they can,
        before any listing is consulted. A frame at (0, 0) in screen
        coordinates whose WINDOW-coordinate rectangle is the very same is
        False: that is the signature of a toolkit that has never been told
        where its window is, and it is complete in itself -- a toolkit
        that *has* been told puts the WINDOW origin on its client window
        and the screen origin on the screen, and the two agree only for an
        undecorated window actually at the screen's corner -- which the
        placement path answers identically **where a geometry source is
        wired in**. Where none is, such a window is condemned with the
        broken toolkits, and that is deliberate rather than overlooked:
        nothing here can tell an X11 client genuinely at (0, 0) from a
        native Wayland client that reports (0, 0) wherever it is, so the
        choice is a refusal that names the missing source or a coordinate
        that is silently wrong for the second kind. This package refuses.
        GTK4 shows it on every
        desktop; a native Wayland GTK3 or Qt client shows it in an
        XWayland-classified session. Measured on every box, and the one
        verdict the listing could never reach: a window still unmapped is
        unlisted, and before this the broken toolkit was trusted *for now*
        and every `extents()` on it answered its window's corner.

        And two rectangles that *differ* are True, by the same reasoning
        run forwards: a toolkit can only answer the two coordinate types
        differently by subtracting an origin it knows, so the screen answer
        is one it was told, not one it made up. GTK3 on X11 puts its frame
        at (0, -titlebar) in WINDOW coordinates and at its real position in
        SCREEN; Qt on X11 subtracts the toplevel's origin. Measured live on
        GhostBSD's marco, where the listing check below condemned exactly
        such an application: a GTK3 `GtkAssistant` the application never
        titled was absent from the compositor's listing (the x11 backend
        then dropped untitled windows), so the only plausibly-sized
        toplevel left for its pid was the main window, 337 pixels to its
        left -- and the whole application was placed by that main window
        from then on, the assistant's button reported at (139, 113) where
        it sat at (401, 359).

        Only a frame whose rectangles agree *away* from (0, 0) -- a
        toolkit answering the screen rectangle for both types -- is left
        for the listing: compared against every toplevel the source lists
        for the application that is plausibly this one, `_source_rects`
        with the frame's own size, since pid alone cannot say which of an
        application's windows `frame` is. A dialog checked against its own
        main window's position would disagree by the dialog's whole offset
        and condemn an application whose coordinates are perfectly good;
        with the main window filtered out by size, a dialog the source has
        not listed yet is "could not be checked", not "wrong".
        """
        raw = self._raw_extents(frame)
        if raw is None:
            return None
        own = self._raw_extents(frame, window=True)
        if own is not None and own != raw:
            return True
        if raw[0] == 0 and raw[1] == 0 and own == raw:
            return False
        rects = self._source_rects(frame, size=raw[2:])
        if not rects:
            return None
        # Decoration offsets between what AT-SPI calls the frame and what a
        # window manager calls the window are real but small; 50px is
        # comfortably past any of those while still catching the measured
        # case, which is wrong by the application's *entire* screen
        # position, not by a titlebar's height.
        tolerance = 50
        return any(
            abs(raw[0] - x) <= tolerance and abs(raw[1] - y) <= tolerance
            for x, y, _, _ in rects
        )

    # -- windows -----------------------------------------------------------

    def windows(self):
        """Toplevel frames, gathered per application, the active one last.

        Works on GNOME, where no foreign-toplevel protocol exists -- the
        accessibility bus knows the frames even though the compositor will not
        say. That is the practical reason this backend leads.
        """
        self.require(Capability.WINDOW_LIST)
        found = []
        applications = _run_bounded(
            self._call_timeout, lambda: list(self._tree.root.applications())
        )
        for app in applications:
            try:
                frames = _run_bounded(
                    self._call_timeout, lambda a=app: list(a.children)
                )
            except BackendCallTimeout:
                raise
            except Exception:  # noqa: BLE001,S112 - a dead application is not an error
                # Mirrors _hits_in's own guard: an application exiting
                # between the app list and this read is ordinary, and
                # taking the whole listing down with it would make every
                # other caller (find_windows, wait_for_window, is_window_
                # open, wait_window_close) fail for reasons having nothing
                # to do with the window they actually asked about.
                continue

            # `app.name`, `frame.roleName` and `frame.name` are the same
            # shape of read as `_frame_pid` below and every `Element`
            # property: ordinarily instant but confirmed able to hang
            # outright on GhostBSD (see `_run_bounded`). Bound by
            # `self._call_timeout`, exactly like the `applications()` and
            # `list(a.children)` reads above, so a wedged native read raises
            # `BackendCallTimeout` (re-raised, same as those) instead of
            # hanging `windows()` -- and with it `active_window`,
            # `find_windows`, `wait_for_window`, `is_window_open` and
            # `refresh_window`, which all funnel through here -- with no
            # timeout and no recovery. The whole per-application harvest
            # runs in ONE bounded worker rather than one per attribute:
            # `windows()` sits on the polling hot path, `_run_bounded`
            # costs a thread per call, and a desktop has a couple of orders
            # of magnitude more children than applications. A hang anywhere
            # in the harvest still times the worker out; a frame dying
            # mid-walk still degrades (role unreadable -> skipped, name
            # unreadable -> ""), same as the per-read form did.
            def harvest(app=app, frames=frames):
                try:
                    app_id = getattr(app, "name", "") or ""
                except Exception:  # noqa: BLE001 - an unnamed application
                    app_id = ""
                kept = []
                for frame in frames:
                    try:
                        role = getattr(frame, "roleName", "")
                    except Exception:  # noqa: BLE001,S112 - died mid-enumeration
                        continue
                    # An application's direct children are its toplevels, so
                    # a filler here is one GTK 4.22.1 gave the wrong role; see
                    # `_is_window_reported_as_filler`.
                    if role not in Role.WINDOW_ROLES and role != Role.FILLER:
                        continue
                    try:
                        title = getattr(frame, "name", "") or ""
                    except Exception:  # noqa: BLE001 - an unnamed frame
                        title = ""
                    # The ACTIVE read lives inside this same bounded worker
                    # rather than as one more `_run_bounded` per window --
                    # windows() sits on the polling hot path and a worker
                    # costs a thread, the economy the harvest comment above
                    # already explains. Degrades per frame like the reads
                    # above: a state set that cannot be read sorts as
                    # inactive rather than failing the listing.
                    try:
                        active = "ACTIVE" in _node_state_names(frame)
                    except Exception:  # noqa: BLE001 - died mid-enumeration
                        active = False
                    kept.append((frame, title, active))
                return app_id, kept

            app_id, kept = _run_bounded(self._call_timeout, harvest)
            for frame, title, active in kept:
                found.append(
                    (
                        active,
                        Window(
                            handle=frame,
                            backend=self,
                            title=title,
                            app_id=app_id,
                            pid=_frame_pid(frame),
                        ),
                    )
                )
        # Active frame last, stably -- the order `find_window` reads off the
        # tail as "topmost", which X11, Windows, macOS, COSMIC and niri
        # already answer in. The per-application harvest order says nothing
        # about stacking, and AT-SPI publishes no stacking at all; what it
        # does publish is the ACTIVE state, the same signal active_window()
        # reads, so the focused frame is moved to the end and the rest keep
        # harvest order -- the stable move SwayBackend and NiriBackend
        # document for the same reason.
        return [window for _, window in focused_last(found, lambda entry: entry[0])]

    def active_window(self):
        """The focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        # Topmost first, which is where the focused one is.
        for window in reversed(self.windows()):
            # `get_state_set` first, `getState` second: dogtail 2.1.0 no
            # longer carries the camelCase alias this used to call, and the
            # handle is a dogtail-extended `Atspi.Accessible` rather than a
            # Node -- confirmed live on Debian 13 (dogtail 2.1.0, backend
            # `atspi+uinput`), where `getState` raised AttributeError and
            # took `active_window`, and so `wait_window_focus` and
            # `focus_window` above it, down with it. Both spellings are
            # tried because the older one is all a pre-2.1 dogtail has.
            # Read the state *names* rather than comparing against
            # pyatspi's STATE_ACTIVE constant, for the same reason
            # `expanded`/`expandable` do it this way: it keeps the check
            # working where pyatspi is absent or broken. Confirmed live on
            # Debian 13 and Pop!_OS/COSMIC that both were needed. First,
            # dogtail 2.1.0 no longer carries the camelCase `getState` this
            # used to call, so it raised AttributeError. Fixing that
            # surfaced the real blocker underneath: `import pyatspi` fails
            # with AttributeError there -- not ImportError, a broken
            # install rather than a missing one -- so the constant lookup
            # raised CapabilityUnsupported from inside a capability the
            # backend had already advertised. `state_set` is on every
            # dogtail generation and needs neither.
            try:
                names = _run_bounded(
                    self._call_timeout, _node_state_names, window.handle
                )
            except BackendCallTimeout:
                raise
            except Exception:
                if self._node_still_answers(window.handle):
                    raise
                continue  # closed since the list was read
            if "ACTIVE" in names:
                return window
        return None

    def is_window_viewable(self, window):
        """Whether `window`'s frame is currently showing.

        Same accessible-tree state Element.visible already reads (dogtail's
        Node.showing, backed by AT-SPI's STATE_SHOWING) -- a window's frame is
        an accessible node like any other here.
        """
        self.require(Capability.WINDOW_STATE)
        # `window` is a Window (its .handle is the dogtail node, typed as
        # plain `object` since Window.handle is deliberately backend-private)
        # or already an Element's own dogtail node -- both branches are
        # really the same dogtail Node, which nothing here has a static type
        # for since dogtail is an optional runtime import.
        node: Any = window.handle if isinstance(window, Window) else window.node
        with self._closed_window_is_not_found(node):
            return bool(_run_bounded(self._call_timeout, lambda: node.showing))

    @contextlib.contextmanager
    def _closed_window_is_not_found(self, node):
        """Turn whatever a closed window's node raises into `WindowNotFound`."""
        try:
            yield
        except BackendCallTimeout:
            raise
        except Exception as exc:
            if self._node_still_answers(node):
                raise
            raise WindowNotFound(f"window is gone: {exc}") from exc

    def _pyatspi(self, capability):
        """The pyatspi module, or a typed error naming what wanted it.

        pyatspi is not in this package's dependency declarations at all --
        the atspi extra only pulls in dogtail, and pyatspi is meant to come
        from the distro (see README). available() checks only dogtail, so a
        box with dogtail installed but not the distro's pyatspi package
        would otherwise get a bare ImportError here, on a backend that
        looked fully constructed. Routed through the same typed-error
        pattern as every other unsupported operation instead.

        Catches more than `ImportError`: confirmed live on python3-pyatspi
        2.46.1 against a newer PyGObject (Debian 13) -- the package is
        present and `import pyatspi` reaches its own top-level code, which
        does `del Atspi.Accessible.children` to clear a default GI property
        it means to replace with its own; that attribute does not exist on
        this PyGObject, so the `del` itself raises `AttributeError`, not
        anything import-shaped, and reaches here wrapped in nothing. A
        caller only wanting to know "do I have the real pyatspi module"
        should not need to know its init code can fail this way too.
        """
        try:
            import pyatspi
        except Exception as exc:
            raise CapabilityUnsupported(
                capability,
                self.name,
                "pyatspi is not installed, or failed to import; install it "
                "via your distribution (see README)",
            ) from exc
        return pyatspi

    def activate_window(self, window):
        """Give a window keyboard focus, and check that it took.

        `grabFocus` on a window's own accessible is the only lever AT-SPI
        has here, and on two sessions measured it moves nothing: on Debian
        13 GNOME/Mutter and on GhostBSD MATE/X11 the call raised nothing,
        returned, and left the active window exactly where it was. The
        reason is structural rather than per-desktop -- a frame is not a
        focusable widget, and AT-SPI has no window-manager authority to
        raise one with, which is also why it is *not* a Wayland-only
        condition the way this backend's coordinate questions are.

        So the result is read back, once per session, through this
        backend's own `active_window`. A session where it works pays one
        extra read on the first activation and nothing after it; a session
        where it does nothing gets a **loud refusal** in place of a silent
        no-op, and `capabilities` withdraws WINDOW_ACTIVATE from then on --
        so a composite re-routes to a member that can really do it, which
        on every desktop in the fleet's matrix is the compositor backend or
        `x11`. Verified rather than withheld outright because the lever is
        the toolkit's, and a toolkit and manager this has not met may well
        honor it; withholding everywhere would be a claim about desktops
        nobody has measured.
        """
        self.require(Capability.WINDOW_ACTIVATE)
        # Asked *before* the request, because a target that is already
        # active cannot evidence anything: a grabFocus that does nothing
        # passes the read-back just as a working one does, and latching
        # `_activation_verified` off that would stop every later activation
        # being checked at all.
        # `None` is "could not tell", and it is deliberately not folded in
        # with "not active": a target that *is* already active whose
        # pre-read timed out would otherwise be treated as a transition,
        # and a recovered post-read would then latch the mechanism as
        # verified on a grabFocus that changed nothing.
        was_active = None if self._activation_verified else self._already_active(window)
        establishes_a_transition = was_active is False
        with self._closed_window_is_not_found(window.handle):
            _run_bounded(self._call_timeout, window.handle.grabFocus)
        if self._activation_verified or not establishes_a_transition:
            return
        deadline = time.monotonic() + _ACTIVATION_SETTLE
        while True:
            try:
                active = self.active_window()
            except BackendCallTimeout:
                # The reader stopped answering, which is not evidence that
                # activation works -- and latching `_activation_verified`
                # here would skip the check for the rest of the session even
                # after it recovers. Propagated like every other bounded
                # call in this file, leaving the verification pending.
                raise
            except PyGUITestError:
                # The reader failed mid-poll. This is demonstrably
                # *transient*: reaching this loop at all required
                # `_already_active` to have just read `active_window()`
                # successfully (that is what made `was_active` a definite
                # False), so a refusal now -- an application accessible
                # reaped mid-listing, a wrapped D-Bus hiccup -- describes
                # this read, not the mechanism. This used to latch
                # `_activation_verified = True` on the reasoning that
                # WINDOW_STATE "will not change later", which disabled the
                # read-back forever on wrong evidence: a grabFocus that
                # moves nothing became a silent no-op for the rest of the
                # session with WINDOW_ACTIVATE still declared -- the exact
                # pre-0.37.0 defect the verification exists to refuse. Not
                # evidence either way, so the claim is left exactly as it
                # was, verification pending for the next activation.
                return
            if self._is_same_window(active, window):
                self._activation_verified = True
                # A verified success is also proof the mechanism works, so
                # any miss on record describes a window that refused, not a
                # broken lever -- the grace starts over.
                self._activation_first_miss = None
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(_ACTIVATION_POLL)
        # Not latched on the first miss, nor on a repeat of the *same* miss.
        # A manager that is merely slow, or one refusing this activation
        # under focus-stealing prevention, would otherwise withdraw the
        # capability for the session off a single one-second read -- and the
        # latch has no reset. The measured desktops answer this way every
        # time, so a condition that is real shows up again on the next
        # *independent* attempt: another window, or this one after the
        # retry burst has gone quiet (see _ACTIVATION_BURST -- counting
        # focus_window's own same-window retries burned both strikes inside
        # one call).
        now = time.monotonic()
        first = self._activation_first_miss
        same_burst = (
            first is not None
            and self._is_same_window(first[0], window)
            and now - first[1] < _ACTIVATION_BURST
        )
        if first is None or same_burst:
            # The burst clock restarts on every same-window miss, so a long
            # focus_window(attempts=...) loop stays one attempt however
            # long it runs.
            self._activation_first_miss = (window, now)
            # A plain `PyGUITestError`, deliberately not `CapabilityUnsupported`:
            # `Session.focus_window` reads that type as "asking is impossible"
            # and returns False without spending its remaining `attempts`,
            # while it retries anything else -- which is exactly right for a
            # request a compositor may simply have dropped. Raising the typed
            # refusal on the first miss therefore took away the retry loop
            # that used to cover a transient one.
            raise PyGUITestError(
                "AT-SPI's grabFocus returned without raising and the window "
                f"did not become active within {_ACTIVATION_SETTLE:g}s. A "
                "frame is not a focusable widget and AT-SPI has no "
                "window-manager authority, so this may be the desktop "
                "refusing outright -- retryable, and the capability is only "
                "withdrawn after an independent attempt misses too"
            )
        self._activation_broken = True
        raise CapabilityUnsupported(
            Capability.WINDOW_ACTIVATE,
            self.name,
            "AT-SPI's grabFocus returned without raising and the window did "
            f"not become active within {_ACTIVATION_SETTLE:g}s -- a frame is "
            "not a focusable widget and AT-SPI has no window-manager "
            "authority, so this desktop needs its compositor backend or x11 "
            "to activate a window",
        )

    def _already_active(self, window):
        """Whether `window` is the active one *now*: True, False, or None.

        None is "could not tell", and it is a third answer rather than a
        pessimistic False because the two license different things. Only a
        definite False says the request will establish a transition, and
        only a transition makes the read-back after it evidence about the
        mechanism. An unknown pre-state leaves the verification pending.
        """
        try:
            return self._is_same_window(self.active_window(), window)
        except Exception:  # noqa: BLE001 - every failure reads as unknown
            # None, not False. False claims the window was inactive, which
            # is what licenses the read-back below to mean anything; an
            # unknown pre-state cannot license it, so the caller does the
            # request and leaves the verification pending.
            return None

    @staticmethod
    def _is_same_window(active, wanted):
        """Whether `active` is the window `wanted`, by identity alone.

        Identity and *not* the title, which was the first shape of this and
        was wrong in the direction that matters: two windows can share a
        title, so a title comparison passes for an activation that moved
        focus to the other one -- and a false pass is worse than a false
        miss here, because it marks the check verified and nothing looks
        again for the rest of the session. A false miss only costs a second
        attempt, since the withdrawal needs two.

        `Window` compares by handle, which is what makes this meaningful;
        the `is` check behind it covers a backend whose `Window` wrapper is
        rebuilt per listing around the same underlying accessible.
        """
        if active is None:
            return False
        return active == wanted or getattr(active, "handle", None) is getattr(
            wanted, "handle", object()
        )

    def _node_still_answers(self, node):
        """Whether `node` is still a live accessible, asked cheaply.

        A read that failed against a node which has since gone is a stale
        handle; one that failed against a node still answering is the
        reader itself. `geometry` tells those apart with this before it
        latches `_geometry_reader_broken`. Any failure here reads as
        "gone", which is the conservative direction: it declines to latch
        rather than withdrawing a capability on a second failed read.
        """
        try:
            _run_bounded(self._call_timeout, lambda: node.name)
        except Exception:  # noqa: BLE001 - a node that cannot answer is gone
            return False
        return True

    def geometry(self, window):
        """A window's (x, y, width, height), where coordinates are reliable."""
        self.require(Capability.WINDOW_GEOMETRY, _WAYLAND_COORDS)
        node: Any = window.handle if isinstance(window, Window) else window.node
        try:
            x, y = _run_bounded(self._call_timeout, lambda: node.position)
            width, height = _run_bounded(self._call_timeout, lambda: node.size)
        except BackendCallTimeout:
            raise
        except Exception as exc:
            # dogtail's Component.get_size/get_position route through its own
            # ponytail helper on GNOME -- a real system daemon and D-Bus call,
            # not a Python dependency, so _dogtail()'s import guard never sees
            # this coming. It can fail several distinct ways in the wild: the
            # daemon missing entirely (RuntimeError), or present but denied by
            # GNOME Shell's Introspect policy (dbus.exceptions.DBusException,
            # e.g. "GetWindows is not allowed") -- neither is a subclass of
            # the other, and there is no reasonably closed list to match
            # against. X11/XWayland still trust these coordinates (that is
            # what _screen_coords_trustworthy already decided); any failure
            # actually reading them is an availability problem, not a
            # Wayland-honesty one, so *every* exception from this pair of
            # calls gets the same typed treatment `_pyatspi` gives a
            # missing or broken pyatspi, with the original error kept in
            # the message since which of ponytail's failure modes this is
            # matters for fixing it.
            # Stop claiming it. `_screen_coords_trustworthy` answers the
            # X11-versus-Wayland question and nothing about whether this
            # reader runs, so the declaration was made on the wrong
            # evidence -- and a declaration is what a composite routes on,
            # so until this is withdrawn `atspi` keeps winning
            # WINDOW_GEOMETRY from a sibling that can actually answer
            # (priority 90 against `x11`'s 40). It cannot be probed before
            # the first call: dogtail needs a real accessible to read, and
            # `capabilities` is evaluated at composition when there may be
            # no window at all. So the first failure is the probe, and from
            # here on `supports(WINDOW_GEOMETRY)` tells the truth about
            # this session.
            # Latched only where the *reader* is what failed. This `except`
            # covers every exception, a dead node and a window that closed
            # between the listing and the read included, and one stale handle
            # must not withdraw WINDOW_GEOMETRY for the session -- the latch
            # has no reset. Liveness is asked rather than the message
            # matched, because ponytail's failure modes have no closed list
            # to match against (see above) while "does this node still answer
            # at all" is one cheap question.
            if self._node_still_answers(node):
                self._geometry_reader_broken = True
            raise CapabilityUnsupported(
                Capability.WINDOW_GEOMETRY,
                self.name,
                "dogtail could not read component geometry via "
                f"gnome-ponytail-daemon ({exc}); this needs the daemon "
                "installed and running, and GNOME Shell's window "
                "introspection permitted for it -- the exact requirement "
                "varies by GNOME version",
            ) from exc
        return (x, y, width, height)
