"""Window control via a GNOME Shell extension's D-Bus interface.

The gap this fills: Mutter implements no foreign-toplevel protocol, so a pure
Wayland GNOME session (no XWayland at all) has no window placement, minimize,
pid lookup or hit-testing from anywhere in this package -- X11Backend covers
XWayland, AT-SPI covers element automation and window *listing*, but neither
can move, resize or minimize a window without XWayland. A GNOME Shell
extension is the only remaining path: it runs inside the shell process, which
already has direct Meta.Window access, and exposes what it needs over D-Bus.

Written but not run against a live GNOME Shell -- see the extension's own
file for exactly what is and is not verified. This backend's own D-Bus calls
are ordinary PyGObject/Gio, the same mechanism the atspi extra's PyGObject
dependency already provides; nothing new to install for this specifically,
but the extension itself needs installing and enabling by hand -- see
gnome-shell-extension/README.md.
"""

from __future__ import annotations

import math
import os
import tempfile
import time

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    PyGUITestError,
    WindowNotFound,
)
from . import displayconfig
from . import portalrequest as _portalrequest
from .base import GUIBackend, Screen, Window, focused_last
from .windows import WindowEvent

__all__ = ["GnomeShellBackend", "available"]

_BUS_NAME = "org.gnome.Shell"
_OBJECT_PATH = "/org/gnome/Shell/Extensions/Pyguitest"
_INTERFACE = "org.gnome.Shell.Extensions.Pyguitest"

# A call to this extension never leaves the local session bus, so it should
# always be near-instant -- but "always" assumed a shell whose compositor had
# finished starting. Caught live on an underpowered VM (software-rendered
# vmwgfx, Ubuntu 24.04): the extension's D-Bus name and object can become
# reachable, and even a `gdbus call` against it can then hang indefinitely,
# while Mutter's own display/compositor state is still settling -- reproduced
# outside Python entirely, so this is not a PyGObject-side issue. `call_sync`
# with -1 ("wait forever") turned that race into an unrecoverable hang inside
# GnomeShellBackend's constructor. A bounded timeout instead raises a GLib
# timeout error, which every caller here already turns into a normal
# BackendUnavailable/"cannot capture" result -- see __init__ and
# _probe_capture -- rather than one slow compositor start hanging connect().
_CALL_TIMEOUT_MS = 5000


def available():
    """Whether the library this backend needs is importable."""
    return _portalrequest.available()


class _EventSubscription:
    """One live WindowEvent subscription, and the machinery it feeds.

    What `GnomeShellBackend._subscribe_window_events` builds and
    `_window_event_stream` consumes: the D-Bus match, the queue its signals
    land in, and the loop and context they are dispatched on. Held together
    in one object rather than passed as four arguments because the two
    halves only exist apart so that `wait_for_window` can subscribe before
    it scans -- see `GnomeShellBackend.window_events`. The shape mirrors
    `win32._WindowEventSubscription`, which carries that backend's hook and
    pump thread for the same reason.
    """

    __slots__ = ("connection", "context", "loop", "match", "queue")

    def __init__(self, connection, match, context, loop, queue):
        """Record the match and everything the stream reads it through."""
        self.connection = connection
        self.match = match
        self.context = context
        self.loop = loop
        self.queue = queue

    def close(self):
        """Drop the signal match; the loop and queue go with the call."""
        self.connection.signal_unsubscribe(self.match)


class GnomeShellBackend(GUIBackend):
    """Window control through the pyguitest-window-control shell extension."""

    name = "gnomeshell"

    def __init__(self, proxy=None):
        """Connect to the extension's D-Bus object, or an injected proxy.

        Probes with a real call at construction time rather than waiting for
        the first real use: a DBusProxy for a path nobody exports still
        constructs successfully in PyGObject, so without this a missing or
        disabled extension would surface confusingly late, on whatever the
        caller's first real operation happened to be, instead of here.
        """
        modules = _portalrequest.gio()
        if modules is None:
            raise BackendUnavailable(
                "PyGObject is not installed; pip install 'pyguitest[atspi]' "
                "pulls in the same dependency this needs (see README)"
            )
        self._Gio, self._GLib = modules
        self._stacking_listed = None
        """Whether the loaded extension lists windows in stacking order.

        None until `_lists_by_stacking` asks the running instance, then
        its cached answer: the loaded code cannot change mid-session (a
        replaced extension loads at the next login), so one probe holds."""
        self._display_proxy = None
        """Mutter's DisplayConfig, built on first screens() call.

        Lazily, unlike the extension proxy above: construction already
        pays two round trips (the extension probe and the capture probe),
        and unlike WINDOW_CAPTURE there is nothing here to *discover* --
        DisplayConfig is core Mutter, so any session that got far enough
        to build this backend has it. A caller who never asks for outputs
        never pays for the proxy."""
        if proxy is not None:
            self._proxy = proxy
        else:
            try:
                self._proxy = self._Gio.DBusProxy.new_for_bus_sync(
                    self._Gio.BusType.SESSION,
                    self._Gio.DBusProxyFlags.NONE,
                    None,
                    _BUS_NAME,
                    _OBJECT_PATH,
                    _INTERFACE,
                    None,
                )
            except Exception as exc:
                raise BackendUnavailable(
                    f"cannot reach the session bus: {exc}"
                ) from exc
        try:
            self._list_windows()
        except Exception as exc:
            raise BackendUnavailable(
                "the pyguitest-window-control GNOME Shell extension is not "
                "installed, not enabled, or installed-and-enabled but not yet "
                "loaded in this session (GNOME activates extensions only at "
                "login, so one just enabled stays inactive until you log out "
                "and back in -- `gnome-extensions info "
                "pyguitest-window-control@pyguitest.local` shows which, and "
                f"`pyguitest doctor` spells out the fix): {exc}"
            ) from exc
        self._can_capture, self._capture_note = self._probe_capture()
        self._can_close, self._close_note = self._probe_close()
        # Chained on the close probe rather than run unconditionally:
        # CloseWindow and the maximize pair shipped in the same extension
        # revision, so an extension without the one has not got the other,
        # and the skip keeps connect() on an old install at two bounded
        # round trips instead of three -- the 5s _CALL_TIMEOUT_MS exists
        # because a wedged shell makes each one cost its whole bound.
        if self._can_close:
            self._can_maximize, self._maximize_note = self._probe_maximize()
        else:
            self._can_maximize = False
            self._maximize_note = (
                "the running extension predates MaximizeWindow (it has no "
                "CloseWindow either, and the two ship in the same revision). "
                "If you have just installed or updated the extension, "
                "gnome-shell is still running the old copy -- on Wayland it "
                "cannot reload in place, so log out and back in"
            )

    def _probe_capture(self):
        """Whether this extension and shell can capture, and why not.

        Asked once, at construction, by calling CaptureWindow with id 0 --
        a value the extension reserves as a probe because 0 is never a
        real stable_sequence. Two things can be absent independently: an
        older extension has no CaptureWindow method at all, and a shell
        may lack the Mutter APIs it needs. Both answer here.

        Discovering either at the moment a screenshot was wanted, rather
        than when the backend is built, is exactly the late and confusing
        failure this package's capability negotiation exists to prevent.
        """
        try:
            ok, note = self._call("CaptureWindow", "(us)", (0, ""))
        except Exception as exc:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            # Overwhelmingly the commonest cause is a shell still running
            # an older copy of the extension: on Wayland gnome-shell
            # cannot be restarted in place, so copying the files and
            # running `gnome-extensions enable` changes nothing until the
            # session is logged out and back in. Saying so here saves
            # someone concluding the feature is broken when it has simply
            # not been loaded yet.
            return False, (
                f"the running extension has no CaptureWindow method ({exc}). "
                "If you have just installed or updated the extension, "
                "gnome-shell is still running the old copy -- on Wayland it "
                "cannot reload in place, so log out and back in"
            )
        if not ok:
            return False, (
                note or "the extension reported that this GNOME Shell cannot capture"
            )
        return True, ""

    def _probe_close(self):
        """Whether the running extension has CloseWindow, and why not.

        The same probe-at-construction contract as `_probe_capture`, with
        the same reserved id: 0 is never a real stable_sequence, so the
        extension answers False without touching any window -- what is
        being tested is that the method exists at all, since CloseWindow
        postdates the window-control methods an older installed copy
        already has, and `capabilities` must not advertise what the
        *running* copy cannot do.
        """
        try:
            self._call("CloseWindow", "(u)", (0,))
        except Exception as exc:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return False, (
                f"the running extension has no CloseWindow method ({exc}). "
                "If you have just installed or updated the extension, "
                "gnome-shell is still running the old copy -- on Wayland it "
                "cannot reload in place, so log out and back in"
            )
        return True, ""

    def _probe_maximize(self):
        """Whether the running extension has MaximizeWindow, and why not.

        The `_probe_close` contract again, with the same reserved id 0.
        One probe covers both MaximizeWindow and IsWindowMaximized: the two
        ship in the same extension revision, so an extension with one has
        the other.
        """
        try:
            self._call("MaximizeWindow", "(ub)", (0, False))
        except Exception as exc:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return False, (
                f"the running extension has no MaximizeWindow method ({exc}). "
                "If you have just installed or updated the extension, "
                "gnome-shell is still running the old copy -- on Wayland it "
                "cannot reload in place, so log out and back in"
            )
        return True, ""

    @property
    def capabilities(self):
        """Window control the extension can provide.

        WINDOW_CAPTURE appears only when the running extension and shell
        actually support it -- see _probe_capture. Not SCREEN_CAPTURE:
        the extension captures a window's own actor and has no
        whole-screen method, so claiming it would promise something
        nothing here can deliver.

        SCREEN_INFO is unconditional for the reason WINDOW_CAPTURE is
        not: it reads Mutter's own DisplayConfig rather than the
        extension, and that interface is part of the compositor, so a
        session that got far enough to construct this backend has it.
        There is nothing to probe for.

        WINDOW_EVENTS, unlike WINDOW_CAPTURE, is not behind its own probe:
        it rides on Meta.Display's `window-created` and Meta.Window's
        `unmanaging`/`notify::title` signals, which have been stable
        Mutter API for far longer than REQUIRED_WINDOW_METHODS' own list.
        The extension logs (not raises) if connecting them ever fails, the
        same as a genuinely incompatible shell would for any other API --
        see PyguitestService.startWatching in extension.js.
        """
        capabilities = {
            Capability.SCREEN_INFO,
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_ACTIVATE,
            Capability.WINDOW_MINIMIZE,
            Capability.WINDOW_PID,
            Capability.WINDOW_AT_POINT,
            Capability.WINDOW_EVENTS,
        }
        if self._can_capture:
            capabilities.add(Capability.WINDOW_CAPTURE)
        # Gated like WINDOW_CAPTURE and for the same reason: CloseWindow
        # and MaximizeWindow postdate the other window methods, so an older
        # installed copy of the extension serves everything above and not
        # these.
        if self._can_close:
            capabilities.add(Capability.WINDOW_CLOSE)
        if self._can_maximize:
            capabilities.add(Capability.WINDOW_MAXIMIZE)
        return CapabilitySet(capabilities)

    def _handle(self, window):
        """The extension's window id, for a Window or a raw id."""
        return window.handle if isinstance(window, Window) else window

    def _call(self, method, signature=None, args=None, timeout_ms=None):
        """Call `method` on the extension, unpacking its GVariant reply.

        Only `__init__`'s own probe call used to be wrapped -- every later
        call through this method could still let a raw `GLib.Error` escape
        (the extension disabled, or GNOME Shell restarted, mid-session),
        unlike the rest of this package's D-Bus-backed backends. Wrapped
        here so every caller (`windows()`, `geometry()`, `move_window()`,
        etc.) gets the same typed failure without repeating the try/except
        at each call site.

        `timeout_ms` lowers `_CALL_TIMEOUT_MS` for one call, for a caller
        working to a deadline of its own that is shorter than it -- see
        `_still_open`. It only ever shortens: a caller cannot buy more
        patience than the module-wide ceiling.
        """
        parameters = self._GLib.Variant(signature, args) if signature else None
        if timeout_ms is None:
            timeout_ms = _CALL_TIMEOUT_MS
        else:
            timeout_ms = min(timeout_ms, _CALL_TIMEOUT_MS)
        try:
            reply = self._proxy.call_sync(
                method, parameters, self._Gio.DBusCallFlags.NONE, timeout_ms, None
            )
        except Exception as exc:
            raise BackendUnavailable(
                f"the pyguitest-window-control GNOME Shell extension call "
                f"{method} failed: {exc}"
            ) from exc
        return reply.unpack()

    # -- outputs -----------------------------------------------------------

    def _display_config(self):
        """A proxy for Mutter's DisplayConfig, built once on first use."""
        if self._display_proxy is None:
            try:
                self._display_proxy = displayconfig.new_proxy()
            except Exception as exc:
                raise CapabilityUnsupported(
                    Capability.SCREEN_INFO,
                    self.name,
                    f"cannot reach {displayconfig.BUS_NAME}: {exc}",
                ) from exc
        return self._display_proxy

    def screens(self):
        """Every enabled output, in the order Mutter lists them.

        Read from Mutter's own `DisplayConfig.GetCurrentState` -- see the
        displayconfig module, which owns the call and the arithmetic behind
        it -- so this is the one method here that needs nothing from the
        extension, and the only source in this package that reports a
        *scale*. X11 has no notion of one, which is why an XWayland
        session's outputs come back at 1.0 however the desktop is actually
        scaled.

        Logical monitors, not physical ones, so a mirrored pair is one
        Screen and a disabled output is none at all; sizes are derived
        from the panel's mode, the scale and the transform. Both are the
        shared function's business, and its docstring is where the reasons
        are written down.

        The extension is still what gets this backend *constructed* (see
        `__init__`), so a GNOME session without it gets no SCREEN_INFO
        here either -- an artifact of where this method lives rather than
        of what Mutter allows. A caller who wants outputs without window
        control can call the module directly, which is what `_screen_size`
        does.
        """
        self.require(Capability.SCREEN_INFO)
        try:
            state = displayconfig.read(self._display_config())
        except Exception as exc:
            raise CapabilityUnsupported(
                Capability.SCREEN_INFO,
                self.name,
                f"DisplayConfig.GetCurrentState failed: {exc}",
            ) from exc
        return [
            Screen(index=index, width=width, height=height, scale=scale, name=name)
            for index, (_x, _y, width, height, scale, name) in enumerate(
                displayconfig.logical_monitors(state)
            )
        ]

    def desktop_region(self):
        """The whole logical layout, which a desktop capture covers at `scale`.

        See `GUIBackend.desktop_region`, whose default -- None, meaning
        "capture starts at (0, 0) at one pixel per logical unit" -- is wrong
        on a scaled session and was named there as owed. A whole-desktop
        capture here is the layout in *device* pixels, so `locate_image`
        reading that identity brought a match back off by the output's
        scale. Answering the layout's own logical rectangle is what lets it
        derive the real ratio: the image's size against this width and
        height.

        Origin (0, 0) rather than the smallest monitor corner, because
        Mutter normalises the layout to that corner -- the same property
        `displayconfig.layout_size`, which owns this arithmetic, measures
        from. None wherever that cannot be read (no PyGObject, no session
        bus, a reply this cannot unpack), which leaves the identity reading
        in place rather than guessing a rectangle.

        Unscaled sessions answer their own size here and are unaffected: at
        scale 1 the logical rectangle and the captured image agree, which is
        the identity the default already gave.
        """
        size = displayconfig.layout_size()
        if size is None:
            return None
        return (0, 0, size[0], size[1])

    def _list_windows(self, timeout_ms=None):
        """The extension's raw window tuples.

        Each is (id, pid, title, x, y, width, height, minimized, focused,
        wm_class) against an extension carrying the app_id field (see
        metadata.json's "0.4.0-appid"), or the same minus wm_class against
        an older one -- see _window for how the two are told apart.

        `timeout_ms` caps this one call, for `_still_open`'s recheck.
        """
        (raw,) = self._call("ListWindows", timeout_ms=timeout_ms)
        return raw

    def _window(self, raw):
        """Build a Window from one ListWindows tuple.

        wm_class -- the tenth field -- is appended, not inserted, exactly so
        this can tell an old extension from a new one by tuple length
        instead of breaking on a signature it does not recognise: a Python
        built for the wm_class field still reads title/pid/geometry
        correctly from an extension that predates it, just with app_id
        empty, the same "unknown" every other backend reports for a window
        with no WM_CLASS at all.
        """
        wid, pid, title, *rest = raw
        wm_class = rest[6] if len(rest) > 6 else ""
        return Window(
            handle=wid, backend=self, title=title, pid=pid or None, app_id=wm_class
        )

    def windows(self):
        """Every open window, bottom-to-top where the extension can say.

        The order is load-bearing: `find_window` returns the *last* match as
        the topmost (see `find_windows`), and `list_all_windows()` inside the
        extension answers in Mutter's internal order, which says nothing
        about stacking -- so two same-titled windows resolved to an arbitrary
        one here while X11, Windows, macOS, COSMIC and niri resolved to the
        front one. The extension's own `ListWindows` now answers in stacking
        order (bottom-to-top, the same `sort_windows_by_stacking` its
        `WindowAtPoint` already relies on), and where the running instance
        confirms that (`_lists_by_stacking`) the answer is kept exactly as
        given: moving the focused window last over a real stacking order
        *broke* it in the one corner it differed -- an always-on-top window
        rightly lists after a focused one below it, and the move put the
        focused one on top, so `find_window` and `window_at` named two
        different windows for one title. The `focused` field, which every
        extension vintage carries at the same tuple index (it sits *before*
        the appended wm_class, see `_window`), is the cover for everything
        that cannot confirm: an already-deployed extension predating the
        sort, and a Mutter too old for `sort_windows_by_stacking`, where
        the new extension itself falls back to internal order and answers
        False. The move is stable, so nothing else reorders.
        """
        self.require(Capability.WINDOW_LIST)
        raws = self._list_windows()
        if not self._lists_by_stacking():
            raws = focused_last(raws, lambda raw: bool(raw[8]))
        return [self._window(raw) for raw in raws]

    def _lists_by_stacking(self):
        """Whether the loaded extension's ListWindows is in stacking order.

        Asked of the running instance, once, because nothing else can say:
        the files on disk are not the loaded code (a replaced extension
        loads at the next login), and the sort landed without a
        version-name change. An extension without the `ListsByStacking`
        method is one without the sort -- both arrived together -- and its
        refusal answers the question the same way a False does.
        """
        if self._stacking_listed is None:
            try:
                (answer,) = self._call("ListsByStacking")
            except (BackendUnavailable, ValueError):
                answer = False
            self._stacking_listed = bool(answer)
        return self._stacking_listed

    def window_events(self, timeout=None):
        """Yield WindowEvents as the extension reports them.

        The extension emits a `WindowEvent(change, id, title)` D-Bus signal
        off Meta.Display's `window-created` and Meta.Window's `unmanaging`/
        `notify::title` (see PyguitestService.startWatching in
        extension.js); `change` is one of "new", "close", "title" -- the
        same vocabulary Session.wait_for_window/wait_window_close already
        consume from the sway/niri backends, so nothing above this needed
        to change to gain GNOME support.

        `title` travels with every event, "close" included, because by the
        time a "close" signal reaches Python the window is already gone
        from ListWindows -- there is nothing left here to look it up
        against, unlike geometry() or is_window_viewable(), which can
        always ask the extension fresh.

        `timeout`, in seconds, bounds the whole subscription; the generator
        simply ends once it expires rather than raising. None waits
        indefinitely. Repeatedly runs a fresh iteration of a shared
        GLib.MainLoop rather than a single blocking run(), so a `timeout`
        can still cut the wait short between events -- the same reason
        portalrequest.py's `request()` needs a loop per call, just several
        of them here instead of one.

        A generator function, so the signal match is added on the first
        `next()` -- the same point every other backend's `window_events`
        opens its own subscription, which is what lets
        `Session.window_events` document one behaviour without naming a
        platform. Deliberately *not* eager: a D-Bus match and a GLib loop
        are real resources, so an iterator a caller took and abandoned
        would hold them until it was collected, and the capability refusal
        would move from the first read to the call.

        The setup is split out all the same, into
        `_subscribe_window_events` and `_window_event_stream`, because
        `wait_for_window` needs the match to exist *before* it reads
        `windows()` -- a window that opened between those two was in
        neither answer. That ordering belongs to the one method that scans;
        see `wait_for_window`, and `SwayBackend`/`win32.Win32Backend` for
        the same pair.

        The loop and its deadline are put on the context the *subscription
        dispatches on* -- whatever was thread-default when
        `signal_subscribe` was called -- rather than on the global default
        one. Gio decides that at subscribe time, so where a caller has
        pushed its own context (this package pushes one around every
        asynchronous AT-SPI action, and portalrequest does the same) a loop
        on the default context dispatched none of these signals: a bounded
        wait returned no events and an unbounded one never returned. The
        deadline is a source attached to that same context for the same
        reason -- `GLib.timeout_add` adds it to the global default one,
        where nothing here is iterating. `KWinEventsBackend.window_events`
        carries the identical fix.
        """
        subscription = self._subscribe_window_events()
        yield from self._window_event_stream(subscription, timeout)

    def _subscribe_window_events(self):
        """A live WindowEvent signal match, with what it feeds.

        Everything that must be in place before a caller looks at the
        desktop: the match itself, the queue the signal lands in, and the
        loop on the context Gio will dispatch it on -- which is fixed here,
        at subscribe time, rather than when someone starts reading.

        The capability check lives here, which is where the public
        `window_events` reaches it on its first `next()`.
        """
        self.require(Capability.WINDOW_EVENTS)
        connection = self._proxy.get_connection()
        context = (
            self._GLib.MainContext.get_thread_default()
            or self._GLib.MainContext.default()
        )
        loop = self._GLib.MainLoop.new(context, False)
        queue: list = []

        def on_signal(_conn, _sender, _path, _iface, _signal, params, *_args):
            """Queue one WindowEvent and stop the loop, if it is running."""
            queue.append(params.unpack())
            if loop.is_running():
                loop.quit()

        return _EventSubscription(
            connection=connection,
            match=connection.signal_subscribe(
                _BUS_NAME,
                _INTERFACE,
                "WindowEvent",
                _OBJECT_PATH,
                None,
                self._Gio.DBusSignalFlags.NONE,
                on_signal,
                None,
            ),
            context=context,
            loop=loop,
            queue=queue,
        )

    def _window_event_stream(self, subscription, timeout):
        """A started generator of WindowEvents over `subscription`.

        Primed one step before it is returned, which is what arms its
        cleanup: a generator that has never started runs no `finally` when
        it is closed or collected, so the signal match would outlive a
        caller that took the iterator and dropped it unread. The public
        `window_events` never has that problem -- it subscribes nothing
        until it is iterated -- but `wait_for_window` does, since it
        subscribes before it knows whether it will read a single event.

        The deadline is taken here rather than in
        `_subscribe_window_events`, so that `timeout` bounds the waiting
        and not the (immediate) subscribing.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        loop, context, queue = (
            subscription.loop,
            subscription.context,
            subscription.queue,
        )

        def stream():
            """Yield queued events, waiting on `context` for the next one."""
            try:
                yield None  # the priming sentinel, consumed below
                while True:
                    if not queue:
                        waker = None

                        def on_timeout(*_args):
                            """Stop the loop; one shot, so GLib drops it."""
                            loop.quit()
                            return False

                        if deadline is not None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                return
                            waker = self._GLib.timeout_source_new(
                                max(0, int(remaining * 1000))
                            )
                            waker.set_callback(on_timeout)
                            waker.attach(context)
                        loop.run()
                        if waker is not None:
                            # Safe whether or not it fired: destroying an
                            # already-dispatched one-shot source is a no-op.
                            waker.destroy()
                        if not queue:
                            return
                    change, wid, title = queue.pop(0)
                    yield WindowEvent(
                        change=change,
                        window=Window(handle=wid, backend=self, title=title),
                    )
            finally:
                subscription.close()

        events = stream()
        next(events)
        return events

    def wait_for_window(self, title, timeout=None):
        """Block until a window whose title matches `title` (regex) appears.

        `GUIBackend._wait_for_window_via_events` is the whole algorithm --
        subscribe before scanning, last existing match first, a stale
        backlog event rechecked against the live list -- shared with the
        sway, KWin and COSMIC event backends: the deadline cap on the
        recheck was fixed here first and took two review rounds to reach
        the sway copy, which is what a hand-synchronized algorithm costs.
        What stays this backend's own is in the hooks: `_still_open`, with
        the GDBus millisecond-cap arithmetic. `timeout`, in seconds,
        bounds the total wait; None blocks indefinitely.
        """
        return self._wait_for_window_via_events(title, timeout)

    def _opened_window_events(self, timeout=None):
        """The eager subscription `_wait_for_window_via_events` scans under."""
        return self._window_event_stream(self._subscribe_window_events(), timeout)

    def _still_open(self, window, deadline=None):
        """Whether the shell still lists `window`, asked by handle.

        The same check `SwayBackend.wait_for_window` applies, and for the
        same reason: an event can describe a window that has already
        gone. A dialog that takes a matching title and then closes before
        the scan above still has its `title` signal queued ahead of its
        `close`, so the scan correctly omits it and the stream then hands
        it back -- and `geometry()` on what was returned raises
        `WindowNotFound`. Asked by handle rather than by title, and
        against the list the caller's own next call will be resolved
        against, so a True here is a window that can be acted on.
        """
        timeout_ms = None
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # The caller's budget is already spent, so there is no time
                # to ask. Unverified is not "gone" -- the event said the
                # window was there -- so it is taken at its word rather
                # than discarded on the way out.
                return True
            # Cap the call at what is left. Skipping the check once the
            # budget was spent was not enough on its own: with any budget
            # left at all, however little, the call went out carrying the
            # module-wide `_CALL_TIMEOUT_MS`, so a shell slow to answer
            # could overrun the timeout this wait documents by most of
            # five seconds. Rounded up, not down: GDBus reads special
            # values out of this argument (-1 for the proxy default,
            # G_MAXINT for none), so a computed cap has to stay a positive
            # millisecond count, and `ceil` keeps any remainder above zero
            # at 1 or more.
            timeout_ms = math.ceil(remaining * 1000)
        handle = self._handle(window)
        try:
            raw_windows = self._list_windows(timeout_ms=timeout_ms)
        except BackendUnavailable:
            # The capped call did not answer in time. Unverified again, and
            # treated the same way: a shell that is genuinely gone has
            # already failed the scan above, or will fail the caller's own
            # next call -- which is where this stood before the recheck
            # existed. Returning the window is no worse than that; raising
            # out of a wait documented to answer within its timeout would
            # be.
            return True
        return any(raw[0] == handle for raw in raw_windows)

    def _find(self, window):
        """This window's full raw tuple, or raise WindowNotFound."""
        handle = self._handle(window)
        for raw in self._list_windows():
            if raw[0] == handle:
                return raw
        raise WindowNotFound(f"no window with id {handle!r}")

    def geometry(self, window):
        """A window's (x, y, width, height) in screen coordinates."""
        self.require(Capability.WINDOW_GEOMETRY)
        # Trailing *_rest rather than an exact 9-tuple unpack: an extension
        # carrying wm_class (see _window) sends a tenth field, and this must
        # not break just because it does not need to read it.
        _id, _pid, _title, x, y, width, height, _minimized, _focused, *_rest = (
            self._find(window)
        )
        return (x, y, width, height)

    def is_window_viewable(self, window):
        """Whether `window` is currently mapped and showing.

        Approximated as "not minimized": Mutter has no separate scratchpad-
        style hidden state the way sway does, so minimized is the closest
        available signal, not a literal viewability check the way X11's
        map_state is.
        """
        self.require(Capability.WINDOW_STATE)
        raw = self._find(window)
        return not raw[7]

    def active_window(self):
        """The currently focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        for raw in self._list_windows():
            if raw[8]:
                return self._window(raw)
        return None

    def move_window(self, window, x, y):
        """Move a window's top-left corner to (x, y).

        Returns once the request has been *sent*, not once it has been
        *applied*. On Wayland this is inherently asynchronous: the
        compositor proposes the new geometry via an xdg_toplevel configure
        event, and the window's own client decides when to ack it and
        commit a buffer at the new size. A `geometry()` read immediately
        after this call can still return the old value, and firing several
        move/resize calls back-to-back with no gap can outrun that round
        trip entirely -- observed losing 3-4 of 4 rounds at zero delay,
        against 4/4 once each call was given ~200ms to settle (varies by
        client and system load). Poll `geometry()` until it matches if you
        need to know the change has landed before doing anything else.
        """
        self.require(Capability.WINDOW_PLACEMENT)
        self._moveresize(window, x=x, y=y)

    def resize_window(self, window, width, height):
        """Resize a window to `width` by `height`.

        Same asynchronous-application caveat as :meth:`move_window`.
        """
        self.require(Capability.WINDOW_RESIZE)
        self._moveresize(window, width=width, height=height)

    def _moveresize(self, window, x=None, y=None, width=None, height=None):
        """Move and/or resize, touching only the axes actually given."""
        handle = self._handle(window)
        args = (
            handle,
            x or 0,
            y or 0,
            width or 0,
            height or 0,
            x is not None,
            y is not None,
            width is not None,
            height is not None,
        )
        (ok,) = self._call("MoveResizeWindow", "(uiiiibbbb)", args)
        if not ok:
            raise WindowNotFound(f"no window with id {handle!r}")

    def activate_window(self, window):
        """Raise and focus a window."""
        self.require(Capability.WINDOW_ACTIVATE)
        handle = self._handle(window)
        (ok,) = self._call("ActivateWindow", "(u)", (handle,))
        if not ok:
            raise WindowNotFound(f"no window with id {handle!r}")

    def minimize_window(self, window, minimized=True):
        """Minimize a window, or restore it when `minimized` is False."""
        self.require(Capability.WINDOW_MINIMIZE)
        handle = self._handle(window)
        (ok,) = self._call("MinimizeWindow", "(ub)", (handle, minimized))
        if not ok:
            raise WindowNotFound(f"no window with id {handle!r}")

    def maximize_window(self, window, maximized=True):
        """Maximize a window, or restore it when `maximized` is False.

        Declared only when the running extension has the method -- see
        `_probe_maximize`, the same contract CloseWindow has.
        """
        self.require(Capability.WINDOW_MAXIMIZE, self._maximize_note or None)
        handle = self._handle(window)
        (ok,) = self._call("MaximizeWindow", "(ub)", (handle, maximized))
        if not ok:
            raise WindowNotFound(f"no window with id {handle!r}")

    def is_window_maximized(self, window):
        """Whether Mutter reports the window fully maximized.

        The extension reads the `maximized-horizontally`/`-vertically`
        GObject properties, which exist in every Mutter era, so the read
        needs no era handling anywhere -- the era bridge (the maximize API
        changed shape in Mutter 49) lives only on the write side, inside
        the extension.
        """
        self.require(Capability.WINDOW_MAXIMIZE, self._maximize_note or None)
        handle = self._handle(window)
        ok, maximized = self._call("IsWindowMaximized", "(u)", (handle,))
        if not ok:
            raise WindowNotFound(f"no window with id {handle!r}")
        return bool(maximized)

    def close_window(self, window):
        """Ask Mutter to close a window gracefully, through the extension.

        `Meta.Window.delete` is the compositor's ordinary close request, so
        the application keeps its "Save changes?" say. Declared only when
        the *running* extension has the method -- see `_probe_close`; an
        older installed copy simply never advertises WINDOW_CLOSE, and
        `require` refuses here the way every missing capability refuses.
        """
        self.require(Capability.WINDOW_CLOSE, self._close_note or None)
        handle = self._handle(window)
        (ok,) = self._call("CloseWindow", "(u)", (handle,))
        if not ok:
            raise WindowNotFound(f"no window with id {handle!r}")

    def capture(self, window=None, path=None, region=None):
        """Screenshot one window, through the extension.

        The reason this exists. On GNOME under Wayland every other route
        is closed: gnome-screenshot has not been on the allowlist for the
        Shell's own screenshot interface since GNOME 42, XWayland refuses
        to read the X root, and the Screenshot portal raises a consent
        dialog. This code runs *inside* gnome-shell, so it needs no
        portal and prompts for nothing.

        It reads the window's own actor, so the image is the window's
        content rather than whatever is stacked over those screen
        coordinates -- and an occluded window still comes back whole.

        Only per-window: there is no whole-screen method, hence no
        SCREEN_CAPTURE. `region` is refused rather than silently ignored,
        since cropping here would return a rectangle of the *window*
        while every other backend reads a region as screen-absolute.

        The path is made absolute before it is sent. gnome-shell's
        working directory is not the caller's, so a relative path would
        be written somewhere neither intended; the extension refuses one
        outright, and this makes sure a caller never trips over that.
        """
        # The probe already learned why, at construction; passing it on
        # is the difference between "WINDOW_CAPTURE is unsupported" and a
        # message naming which half is missing -- an extension too old to
        # have CaptureWindow, or a shell without the Mutter APIs. Those
        # need opposite fixes, and the bare form points at neither.
        self.require(Capability.WINDOW_CAPTURE, self._capture_note or None)
        if window is None:
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE,
                self.name,
                "the extension captures a window's own actor and has no "
                "whole-screen method; on GNOME Wayland use "
                'connect(backend="portalcapture") for the desktop',
            )
        if region is not None:
            raise ValueError(
                "the GNOME Shell extension captures a whole window; a "
                "region here would be window-relative, while every other "
                "backend reads one as screen-absolute"
            )
        if path is None:
            descriptor, path = tempfile.mkstemp(suffix=".png")
            os.close(descriptor)
        path = os.path.abspath(path)
        handle = self._handle(window)
        ok, note = self._call("CaptureWindow", "(us)", (handle, path))
        if not ok:
            raise PyGUITestError(f"capturing window {handle!r} failed: {note}")
        return path

    def window_at(self, x, y, screen=0):
        """The topmost window covering a screen coordinate, or None."""
        self.require(Capability.WINDOW_AT_POINT)
        (wid,) = self._call("WindowAtPoint", "(ii)", (x, y))
        if wid == 0:
            return None
        for raw in self._list_windows():
            if raw[0] == wid:
                return self._window(raw)
        return None
