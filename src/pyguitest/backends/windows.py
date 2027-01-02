"""Window control through compositor IPC.

The audit's largest gap: 19 legacy functions need per-desktop code because no
Wayland protocol carries window geometry or placement. Compositors that expose
an IPC socket answer all of it.

These backends take a *transport* rather than shelling out. For sway and
Hyprland that is a unix socket speaking the documented protocol (see ipc.py),
which needs no tool installed, spawns no process per query, and can hold a
connection open to stream events. The CLI transports remain as fallbacks.

kdotool is the exception: KWin has no simple socket protocol, and driving its
scripting API over D-Bus is real work that kdotool already does.
"""

import contextlib
import re
import subprocess
import time
from collections import namedtuple

from ..capabilities import Capability, CapabilitySet
from ..errors import CapabilityUnsupported, PyGUITestError, WindowNotFound
from ..ipc import DEFAULT_TIMEOUT
from .base import (
    GUIBackend,
    Screen,
    Window,
    focused_last,
    layout_region,
    rect_contains,
)

__all__ = [
    "SwayBackend",
    "HyprlandBackend",
    "NiriBackend",
    "KdotoolBackend",
    "WindowEvent",
    "for_compositor",
    "for_tool",
]

WindowEvent = namedtuple("WindowEvent", "change window")
"""A window lifecycle event. `change` is the compositor's own verb --
"new", "close", "focus", "title" -- and `window` is the affected Window."""


def _logical(size, scale):
    """`size` in logical units: a physical pixel count over the scale.

    The conversion `base.Screen` needs from a compositor that reports a
    panel's pixel count while answering every coordinate in its own scaled
    layout space -- Hyprland here, and `kscreen` on KWin, which imports
    this rather than keeping the copy it used to: two bodies pledged
    identical by hand are two bodies that drift, and a divergence here is
    KDE and Hyprland reporting different logical sizes for the same panel.

    Rounded rather than truncated, since a fractional scale rarely divides
    exactly and `int()` on a value a hair under the integer loses a pixel
    off the edge a caller is aiming at. KWin rounds in both orientations,
    measured; the ceiling `kscreen-doctor -o` prints is the tool's own
    display and not the space windows are laid out in.

    A scale of zero, None, or anything that is not a number is a
    compositor saying nothing rather than a 1:1 output, so the size is
    passed through instead of being divided by a guess.
    """
    try:
        factor = float(scale)
    except (TypeError, ValueError):
        return int(size)
    if factor <= 0:
        return int(size)
    return round(size / factor)


def _quarter_turned(transform):
    """Whether a Hyprland `transform` exchanges an output's axes.

    Hyprland numbers them the way Wayland does -- 0 normal, 1/2/3 the
    turns, 4-7 the same four flipped -- so the odd values are the quarter
    turns and the only ones that swap, which is the split
    `displayconfig.logical_monitors` applies to Mutter's transforms too.
    Anything that is not an integer is a compositor saying nothing rather
    than a turn, and leaves the axes alone: inventing a rotation would be
    worse than reporting the mode.
    """
    return (
        isinstance(transform, int)
        and not isinstance(transform, bool)
        and (transform % 2 == 1)
    )


_COMMON = {
    Capability.WINDOW_LIST,
    Capability.WINDOW_STATE,
    Capability.WINDOW_GEOMETRY,
    Capability.WINDOW_PLACEMENT,
    Capability.WINDOW_RESIZE,
    Capability.WINDOW_ACTIVATE,
    Capability.WINDOW_PID,
    Capability.WINDOW_AT_POINT,
    Capability.WINDOW_MINIMIZE,
    Capability.WINDOW_CLOSE,
    Capability.SCREEN_INFO,
}


class _WindowBackend(GUIBackend):
    """Shared hit-testing and handle resolution."""

    def _handle(self, window):
        """The backend-native handle for a Window or raw handle."""
        return window.handle if isinstance(window, Window) else window

    def _windows_with_geometry(self):
        """(Window, (x, y, width, height)) for every window.

        The default calls geometry() once per window -- one IPC round trip
        and one tree walk each. A subclass whose transport can hand back
        every rectangle from a single fetch overrides this so window_at
        does not pay for n round trips and O(n^2) parsing on one hit-test.
        """
        return [(w, self.geometry(w)) for w in self.windows()]

    def window_at(self, x, y, screen=0):
        """Hit-test a coordinate.

        Computed from geometry rather than asked of the compositor: the last
        match wins, matching X11::GUITest's convention that windows arrive in
        stacking order and the topmost is last.
        """
        self.require(Capability.WINDOW_AT_POINT)
        match = None
        for window, geometry in self._windows_with_geometry():
            if rect_contains(geometry, x, y):
                match = window
        return match


class SwayBackend(_WindowBackend):
    """sway, and other compositors speaking the i3 IPC protocol."""

    name = "sway"

    def __init__(self, transport):
        """Drive sway through `transport`, a socket or CLI adapter."""
        self.transport = transport

    def close(self):
        """Close the transport."""
        self.transport.close()

    @property
    def capabilities(self):
        # The only backend here with an event subscription, so the only one
        # that can replace polling.
        """Full window control, plus the event subscription only sway offers."""
        return CapabilitySet(_COMMON | {Capability.WINDOW_EVENTS})

    def _views(self, node):
        """Every view in the tree. Layout containers have no pid.

        Filtered on pid alone: a window that has not yet set its title is
        exactly the one a wait_for_window caller is racing against, and
        requiring a name too made it invisible to windows() until then.
        """
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            yield from self._views(child)
        if node.get("pid") is not None:
            yield node

    def _window(self, node):
        """Build a Window from a sway tree node."""
        return Window(
            handle=node.get("id"),
            backend=self,
            title=node.get("name") or "",
            app_id=node.get("app_id")
            or (node.get("window_properties") or {}).get("class")
            or "",
            pid=node.get("pid"),
        )

    def windows(self):
        """Every open window, the focused one last.

        `Session.find_window` returns the *last* match as the topmost, and
        the tree walk answers in layout order, which says nothing about
        that. Sway publishes no stacking order, so the focused view goes to
        the end and the rest keep tree order, as `NiriBackend` and
        `CosmicBackend` do.
        """
        self.require(Capability.WINDOW_LIST)
        views = self._views(self.transport.get_tree())
        ordered = focused_last(views, lambda node: bool(node.get("focused")))
        return [self._window(n) for n in ordered]

    def geometry(self, window):
        """A window's (x, y, width, height) in screen coordinates."""
        self.require(Capability.WINDOW_GEOMETRY)
        handle = self._handle(window)
        for node in self._views(self.transport.get_tree()):
            if node["id"] == handle:
                rect = node["rect"]
                return (rect["x"], rect["y"], rect["width"], rect["height"])
        raise WindowNotFound(f"no window with id {handle!r}")

    def is_window_viewable(self, window):
        """Whether `window` is currently visible.

        sway's own tree field, documented in sway-ipc(7): "visible" is
        present only on window nodes and means exactly this.
        """
        self.require(Capability.WINDOW_STATE)
        handle = self._handle(window)
        for node in self._views(self.transport.get_tree()):
            if node["id"] == handle:
                return bool(node.get("visible", True))
        raise WindowNotFound(f"no window with id {handle!r}")

    def _windows_with_geometry(self):
        """One get_tree() call, reused for the whole window list and rects.

        window_at's default calls geometry() once per window, and each of
        those re-fetches and re-walks the entire tree -- n round trips and
        O(n^2) parsing for one hit-test.

        Visible views only, which `windows()` deliberately is not: `_views`
        yields every view in the tree, and a window on an *inactive*
        workspace of the same output -- or parked in the scratchpad --
        keeps a rect in the same output coordinates as the visible one
        under the pointer. window_at takes the last match, so for a point
        inside both it could answer a window a click there cannot hit,
        breaking the documented "what will a click here actually hit"
        contract. The same line HyprlandBackend's `_viewable` draws, read
        off the same per-view `visible` field `is_window_viewable` trusts.
        """
        result = []
        for node in self._views(self.transport.get_tree()):
            if not node.get("visible", True):
                continue
            rect = node["rect"]
            geometry = (rect["x"], rect["y"], rect["width"], rect["height"])
            result.append((self._window(node), geometry))
        return result

    def active_window(self):
        """The focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        for node in self._views(self.transport.get_tree()):
            if node.get("focused"):
                return self._window(node)
        return None

    def _command(self, window, command):
        """Run a sway command scoped to one window, refusing a rejected reply.

        sway answers every command with a per-command success flag, and a
        command aimed at a window that has since gone answers
        `success: false` with `"No matching node."` -- a reply the socket
        transport hands back unexamined. Discarded, every operation here
        reported normal completion while nothing had happened: a
        `close_window` on a vanished window looked like a close, which is
        the one outcome a caller cannot afford to misread.

        The CLI transport reports the same refusals a different way: it
        runs `swaymsg`, which exits non-zero and prints the complaint, and
        `SwayCLI._run` raises that as a plain `OSError` -- so its reply is
        text rather than a list, and the refusal arrives as an exception
        instead. Both paths are classified here, through the same
        `_error_for`: a close on a vanished window was `WindowNotFound` on
        the socket and an untyped `OSError` on the fallback, which is a
        difference no caller should have to know about.
        """
        try:
            reply = self.transport.run_command(
                f"[con_id={self._handle(window)}] {command}"
            )
        except OSError as exc:
            raise self._error_for(window, command, str(exc), ran=False) from exc
        refusal = self._refusal(reply)
        if refusal is not None:
            raise self._error_for(window, command, refusal, ran=True)
        return reply

    def _error_for(self, window, command, detail, ran):
        """The typed error for a command sway would not carry out.

        A stale handle is the common case and the one every other lookup in
        this module spells `WindowNotFound`; anything else is a refusal of a
        command sway understood, or -- `ran=False` -- a transport that never
        got the command to sway at all, which must not be reported as the
        compositor's answer.
        """
        if "no matching node" in detail.lower():
            return WindowNotFound(
                f"no window with id {self._handle(window)!r} to {command}"
            )
        if ran:
            return PyGUITestError(f"sway refused {command!r}: {detail}")
        return PyGUITestError(f"sway could not run {command!r}: {detail}")

    @staticmethod
    def _refusal(reply):
        """The error sway reported for a refused command, or None."""
        if not isinstance(reply, list):
            return None
        for item in reply:
            if isinstance(item, dict) and not item.get("success", True):
                return str(item.get("error") or "sway refused the command")
        return None

    def activate_window(self, window):
        """Raise and focus a window."""
        self.require(Capability.WINDOW_ACTIVATE)
        return self._command(window, "focus")

    def move_window(self, window, x, y):
        """Move a window's top-left corner to (x, y).

        `floating enable` first, chained via "," so it shares this call's
        `[con_id=]` criteria: confirmed live that a freshly opened window is
        tiled by default, where `move absolute position` silently no-ops
        against the tiling layout instead of placing it. Already-floating
        windows are unaffected -- sway's own `floating enable` is a no-op
        once a container is floating.
        """
        self.require(Capability.WINDOW_PLACEMENT)
        return self._command(window, f"floating enable, move absolute position {x} {y}")

    def resize_window(self, window, width, height):
        """Resize a window to `width` by `height`.

        `floating enable` first -- see `move_window`; a tiled window's
        `resize set` is constrained by its siblings rather than by this
        call's request.
        """
        self.require(Capability.WINDOW_RESIZE)
        return self._command(window, f"floating enable, resize set {width} {height}")

    def minimize_window(self, window, minimized=True):
        """Minimize via the scratchpad.

        sway has no minimize state -- the scratchpad is its equivalent, a
        hidden holding area. Restoring raises the window on the current
        workspace, which is close to but not identical to un-minimizing in
        place.

        Restore checks the window's state first, because sway's own
        `scratchpad show` is a *toggle* for a criteria-matched scratchpad
        window: shown-and-focused, it is hidden back into the scratchpad.
        `Session` presents restore as a plain state request, so a suite
        calling it defensively to ensure visibility got the exact opposite
        -- the second restore vanished the window under a success reply and
        the clicks that followed landed on whatever was underneath. A
        window that is already visible is therefore left alone, which also
        covers one that was never minimized: sway refuses `scratchpad show`
        for those ("not in the scratchpad"), and a state request that is
        already satisfied is not an error.
        """
        self.require(Capability.WINDOW_MINIMIZE)
        if minimized:
            return self._command(window, "move scratchpad")
        if self.is_window_viewable(window):
            return None
        return self._command(window, "scratchpad show")

    def close_window(self, window):
        """Ask sway to close a window, via `kill`.

        Despite the name, sway's `kill` is the graceful route: it sends the
        surface an xdg toplevel close event rather than touching the
        process, so an application with unsaved work answers with its own
        "Save changes?" dialog -- the behavior `close_window` promises.
        """
        self.require(Capability.WINDOW_CLOSE)
        return self._command(window, "kill")

    def _subscription_transport(self):
        """A transport dedicated to this one subscription.

        The socket transport carries both directions on one connection, so
        a subscription's event frames arrive interleaved with replies: a
        `windows()` or `geometry()` call made on the connection that is
        streaming reads whatever frame is next. A CLI transport already
        spawns its own `swaymsg -t subscribe` process per call, so only the
        socket needs a second connection; opening one fails back to sharing
        the original rather than breaking the subscription outright.

        **Sharing is safe, not merely survivable**, which is why there is a
        fallback at all: `ipc.SwaySocket.request` matches the frame type
        instead of trusting whatever arrives, and keeps any event it reads
        on the way for the subscription to yield -- so a scan made under a
        subscription on one socket gets the tree, and the events it
        overtook are still delivered, in order. Measured live on headless
        sway 1.12 (2026-12-07): subscribe, open a window, then `get_tree()`
        on that same socket -- the reply has `nodes` and no `change`, the
        scan listed the new window, three event frames were held, and the
        first one out of the subscription afterwards was its `new`.
        Scanning *before* subscribing on this path would be the worse
        trade: it would reopen the gap -- a window opening between the scan
        and the subscription is in neither answer -- to avoid a mixing
        problem the transport already solves.
        """
        path = getattr(self.transport, "path", None)
        if path is not None:
            from .. import ipc

            try:
                return ipc.SwaySocket(path=path)
            except OSError:
                pass
        return self.transport

    def window_events(self, timeout=None):
        """Yield WindowEvents as the compositor reports them.

        Replaces the polling behind WaitWindowLike and WaitWindowClose. The
        audit called this the one window capability Wayland does better than
        X11: the compositor pushes, so there is no interval to tune and no
        race between polls.

        `timeout`, in seconds, bounds the whole subscription; the generator
        simply ends (rather than raising) once it expires. None waits
        indefinitely.

        A generator function, so the subscription opens on the first
        `next()` -- the same point every other backend's `window_events`
        opens its own, which is what lets `Session.window_events` document
        one behavior without naming a platform. Deliberately *not* eager:
        the subscription is a real resource (a second IPC socket, see
        `_subscription_transport`), so an iterator a caller took and
        abandoned would hold one until it was collected, and the capability
        refusal would move from the first read to the call.

        The setup is split out all the same, into
        `_subscribe_window_events` and `_window_event_stream`, because
        `wait_for_window` needs the subscription to exist *before* it reads
        `windows()` -- a window that opened between those two was in
        neither answer. That ordering belongs to the one method that scans;
        see `wait_for_window`. `win32.Win32Backend.window_events` is the
        same shape for the same reasons.
        """
        subscriber, payloads = self._subscribe_window_events(timeout)
        yield from self._window_event_stream(subscriber, payloads)

    def _subscribe_window_events(self, timeout=None):
        """A live subscription: its transport, and its event payloads.

        Really subscribed by the time this returns, not merely arranged:
        `ipc.SwaySocket.subscribe` sends SUBSCRIBE and reads its
        acknowledgement before handing back the reader, and
        `ipc.SwayCLI.subscribe` spawns `swaymsg -t subscribe` and then
        waits for the `tick` the i3 IPC sends the moment a subscription is
        registered -- a spawned child is not yet a registered subscription,
        and that event is the only acknowledgement this transport has. The
        one case it cannot be had is a server too old to carry `tick` at
        all, which falls back to an unconfirmed spawn. That is what makes
        "subscribe, then look" worth doing in `wait_for_window` -- sway
        sends events only to a connection that has already subscribed, so
        an arrangement that had not yet gone out on the wire would leave
        the same gap it is meant to close.

        The capability check lives here, which is where the public
        `window_events` reaches it on its first `next()`.
        """
        self.require(Capability.WINDOW_EVENTS)
        subscriber = self._subscription_transport()
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            return subscriber, subscriber.subscribe(["window"], deadline=deadline)
        except BaseException:
            self._release(subscriber)
            raise

    def _release(self, subscriber):
        """Close a transport opened for one subscription, if it is one.

        A CLI transport spawns its own process per subscribe call and the
        shared socket is still needed by every other call, so only the
        second connection `_subscription_transport` may have opened is
        ours to close.
        """
        if subscriber is not self.transport:
            subscriber.close()

    def _window_event_stream(self, subscriber, payloads):
        """A started generator of WindowEvents over `payloads`.

        Primed one step before it is returned, which is what arms its
        cleanup: a generator that has never started runs no `finally` when
        it is closed or collected, so the subscription would outlive a
        caller that took the iterator and dropped it unread. The public
        `window_events` never has that problem -- it opens nothing until it
        is iterated -- but `wait_for_window` does, since it subscribes
        before it knows whether it will read a single event.
        """

        def stream():
            """Yield one WindowEvent per payload, releasing the subscriber."""
            try:
                yield None  # the priming sentinel, consumed below
                for payload in payloads:
                    container = payload.get("container") or {}
                    yield WindowEvent(
                        change=payload.get("change", ""),
                        window=self._window(container),
                    )
            finally:
                # The payloads first, and explicitly: they own the
                # subscription's real resource -- the `swaymsg -t
                # subscribe` child on `ipc.SwayCLI`, the socket's
                # streaming mode on `ipc.SwaySocket` -- and `ipc` primes
                # that generator so this close runs the `finally` which
                # releases them. Abandoning the frame instead left the
                # child to reference-counting finalisation, which is the
                # one thing `ipc.SwayCLI._payloads` says it is not relying
                # on, and left a shared socket carrying the subscription's
                # own read timeout. `NiriBackend._changes` closes its
                # stream the same way and for the same reason.
                close = getattr(payloads, "close", None)
                if close is not None:
                    close()
                self._release(subscriber)

        events = stream()
        next(events)
        return events

    def wait_for_window(self, title, timeout=None):
        """Block until a window whose title matches `title` appears.

        `GUIBackend._wait_for_window_via_events` is the whole algorithm --
        subscribe before scanning, last existing match first, a stale
        backlog event rechecked against the live list -- shared with the
        GNOME, KWin and COSMIC event backends, because the hand copies of
        it drifted fix by fix (the sway 1.12 stale-backlog measurement and
        the deadline-capped recheck both landed here at different times
        than on the siblings). What stays sway's own is in the hooks:
        `_subscribe_window_events` on why the subscription really is on
        the wire when it returns, and `_still_open` on the capped
        `get_tree` recheck. `timeout`, in seconds, bounds the total wait;
        None (the default) blocks indefinitely -- previously accepted and
        silently ignored, so an editor that never launched hung the caller
        forever with no way out.
        """
        return self._wait_for_window_via_events(title, timeout)

    def _opened_window_events(self, timeout=None):
        """The eager subscription `_wait_for_window_via_events` scans under."""
        subscriber, payloads = self._subscribe_window_events(timeout)
        return self._window_event_stream(subscriber, payloads)

    def _still_open(self, window, deadline=None):
        """Whether sway still lists `window`, asked by handle.

        By handle rather than by title, and against `windows()` rather
        than the raw tree: that is exactly the list the caller's next call
        -- `geometry`, `activate_window`, `is_window_viewable` -- will be
        resolved against, so a window this answers True for is one the
        caller can act on.

        Skipped once the caller's budget is spent, as
        `GnomeShellBackend._still_open` and
        `KWinEventsBackend._still_open` skip theirs, and **capped at what
        is left of it** otherwise. The skip alone was not enough, which is
        the same thing that was true of the GNOME call and was fixed there
        first: with any budget left at all, however little, the `get_tree`
        went out under `ipc.DEFAULT_TIMEOUT`, so a sway slow to answer
        could spend ten seconds inside a wait documented as lasting a
        hundred milliseconds. CodeRabbit raised it twice on PR #91; an
        earlier version of this docstring declined it on the grounds that
        no transport here took a per-call timeout, and the socket one now
        does.

        A bound that expires is a check that did not run, and unverified
        is not "gone" -- the event said the window was there -- so it is
        taken at its word rather than discarded on the way out, which is
        the answer every sibling backend gives for an unverified scan.
        The `swaymsg` fallback keeps its own ceiling; see
        `ipc.SwayCLI.get_tree` for why its bound cannot come from here.
        """
        if deadline is not None and deadline - time.monotonic() <= 0:
            return True
        handle = self._handle(window)
        try:
            tree = self.transport.get_tree(deadline=deadline)
        except (OSError, TimeoutError):
            # The same reading as a spent budget: the compositor did not
            # answer inside the caller's own timeout, so this check has no
            # opinion and must not be the reason a live match is dropped.
            return True
        return any(self._window(n).handle == handle for n in self._views(tree))

    def screens(self):
        """Every active output, with its logical size and scale.

        `rect` is logical on both axes and in both halves, which is
        measured rather than assumed: on a two-output headless session,
        scaling one output to 2 took its `rect` from 1280x720 to 640x360
        and left its neighbor's origin at the neighbor's own logical
        width. So nothing is divided here, unlike `kscreen` and
        `hyprland`, whose sizes arrive in physical pixels.

        **Inactive outputs are skipped.** sway keeps reporting a
        switched-off output and reports it as nothing: measured,
        `swaymsg output <name> disable` leaves it `active: false` with
        `rect` all zeros and `scale` *null*. Reported straight through,
        that was a zero-sized `Screen` with `scale=None` in the list --
        a shape every arithmetic caller of `screens()` would divide by --
        and it would have pulled `desktop_region`'s corner to (0, 0) from
        wherever the live outputs actually sit. `niri` and `kscreen`
        already skipped theirs; this is the backend that did not.
        """
        self.require(Capability.SCREEN_INFO)
        return [
            Screen(
                index=index,
                width=rect["width"],
                height=rect["height"],
                scale=output.get("scale", 1.0),
                name=output.get("name", ""),
            )
            for index, (output, rect) in enumerate(self._active_outputs())
        ]

    def desktop_region(self):
        """Every active output's logical rectangle, as one bounding box.

        See `GUIBackend.desktop_region`, where sway was named as owed on
        the reasoning that it reports a size but no origin. `rect` is
        `x, y, width, height` -- "the bounds for the output",
        `sway-ipc(7)`'s own words -- so the origin was never missing, and
        this backend's own `geometry()` has always read window rectangles
        out of the same space.

        **sway does not normalize its layout to the corner**, which is why
        `layout_region` takes the smallest origin rather than assuming
        (0, 0). Measured on a two-output headless session: moving one
        output to `position -1000 -50` reported `x: -1000, y: -50` and
        sway re-packed the other to `(280, -50)` instead of shifting the
        layout back. A whole-desktop capture there starts at (-1000, -50),
        and the default's identity reading would have placed every
        `locate_image` match 1000px to its right.
        """
        self.require(Capability.SCREEN_INFO)
        return layout_region(
            (rect["x"], rect["y"], rect["width"], rect["height"])
            for _, rect in self._active_outputs()
        )

    def _active_outputs(self):
        """Every output sway is driving, paired with its own `rect`.

        One reader for both public methods so the active filter cannot
        drift between them. An output with no usable rectangle is dropped
        here rather than guarded for twice: sway publishes zeros for a
        disabled one, and `active` is the field that says so.
        """
        found = []
        for output in self.transport.get_outputs() or ():
            if not output.get("active", True):
                continue
            rect = output.get("rect") or {}
            if not all(isinstance(rect.get(k), int) for k in ("x", "y")):
                continue
            if not (rect.get("width") and rect.get("height")):
                continue
            found.append((output, rect))
        return found


_LUA_DISPATCH_REFUSALS = (
    "hl.dispatch",
    "non-legacy parsers",
    "expected near",
    "syntax might need to be updated",
)
"""Fragments of Hyprland's reply when it parsed a dispatch as Lua and failed.

Matched as substrings of the daemon's own error text rather than against a
version number: the two syntaxes are told apart by asking, which keeps
working across whatever the next Hyprland does to its parser.
"""


def _refused_as_lua(reply):
    """Whether `reply` is Hyprland complaining that a dispatch was not Lua."""
    text = str(reply or "").lower()
    return any(marker in text for marker in _LUA_DISPATCH_REFUSALS)


class HyprlandBackend(_WindowBackend):
    """Hyprland, over its request socket."""

    name = "hyprland"

    def __init__(self, transport):
        """Drive Hyprland through `transport`, a socket or CLI adapter."""
        self.transport = transport
        self._lua_dispatch = None
        """Whether this daemon wants dispatches as Lua: None until asked.

        Set by the first `_dispatch`, from the daemon's own answer rather
        than a version check. See `_dispatch`.
        """

    def close(self):
        """Close the transport."""
        self.transport.close()

    @property
    def capabilities(self):
        # No event subscription yet: Hyprland streams events on a second
        # socket, which this does not speak.
        """Full window control; no event subscription yet."""
        return CapabilitySet(_COMMON)

    def _window(self, client):
        """Build a Window from a Hyprland client record."""
        return Window(
            handle=client["address"],
            backend=self,
            title=client.get("title") or "",
            app_id=client.get("class") or "",
            pid=client.get("pid"),
        )

    def windows(self):
        """Every open window, the focused one last.

        `Session.find_window` returns the *last* match as the topmost.
        Hyprland publishes `focusHistoryID`, 0 being the client focused most
        recently, so that one goes to the end and the rest keep the order
        `hyprctl clients` gave them. Only that one is moved: how recently
        the others were focused is not the order they are stacked in. A
        Hyprland that omits the field gets its own order back.
        """
        self.require(Capability.WINDOW_LIST)
        ordered = focused_last(
            self.transport.clients(), lambda c: c.get("focusHistoryID") == 0
        )
        return [self._window(c) for c in ordered]

    def geometry(self, window):
        """A window's (x, y, width, height) in screen coordinates."""
        self.require(Capability.WINDOW_GEOMETRY)
        handle = self._handle(window)
        for client in self.transport.clients():
            if client["address"] == handle:
                return (*client["at"], *client["size"])
        raise WindowNotFound(f"no window at address {handle!r}")

    def _shown_workspaces(self):
        """Ids of every workspace some monitor is displaying, or None.

        A monitor shows its `activeWorkspace` and, when one is open, a
        `specialWorkspace`; a closed special reports id 0, which is no
        workspace. None where no monitor reports a workspace at all -- an
        older daemon, or a transport that does not carry the field -- so
        the caller can tell "nothing is shown" from "nothing is known".
        """
        shown = set()
        known = False
        for monitor in self.transport.monitors() or []:
            for key in ("activeWorkspace", "specialWorkspace"):
                workspace = monitor.get(key)
                if not isinstance(workspace, dict) or "id" not in workspace:
                    continue
                known = True
                if workspace["id"]:
                    shown.add(workspace["id"])
        return shown if known else None

    def _viewable(self, client, shown):
        """Whether one client record is on screen right now.

        `mapped` false is a window the user cannot see at all; `hidden` true
        is Hyprland's flag for a window folded away inside a group's tabs.
        Neither says anything about *workspaces*: measured live on 0.56.2, a
        window moved to an inactive workspace, or minimized onto a closed
        special workspace, reports mapped=true hidden=false and keeps its
        full rectangle, so reading those two fields alone called a minimized
        window viewable. The third test is whether some monitor is
        displaying the window's workspace -- skipped only where the daemon
        reports no workspaces to compare against.
        """
        if not client.get("mapped", True) or client.get("hidden", False):
            return False
        workspace = client.get("workspace")
        if shown is None or not isinstance(workspace, dict) or "id" not in workspace:
            return True
        return workspace["id"] in shown

    def is_window_viewable(self, window):
        """Whether `window` is currently visible: mapped, not folded, shown.

        See `_viewable` for what each of the three means and why the
        workspace is part of it.
        """
        self.require(Capability.WINDOW_STATE)
        handle = self._handle(window)
        shown = self._shown_workspaces()
        for client in self.transport.clients():
            if client["address"] == handle:
                return self._viewable(client, shown)
        raise WindowNotFound(f"no window at address {handle!r}")

    def _windows_with_geometry(self):
        """One clients() call, reused for the whole window list and rects.

        Only windows that are on screen take part in the hit-test: a window
        minimized onto a special workspace, or sitting on an inactive one,
        keeps its last rectangle in `clients`, and would otherwise be
        answered for a point that visibly has a different window under it.
        """
        shown = self._shown_workspaces()
        return [
            (self._window(c), (*c["at"], *c["size"]))
            for c in self.transport.clients()
            if self._viewable(c, shown)
        ]

    def active_window(self):
        """The focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        client = self.transport.active_window()
        if not client or not client.get("address"):
            return None
        return self._window(client)

    def _dispatch(self, window, command, params="", lua=None):
        """Send a dispatch request targeting one window, in this daemon's syntax.

        The legacy syntax is `<command> <params>,address:0x...` with no space
        after the comma, so `params` must already end with one when present.
        Current Hyprland parses a dispatch as Lua and rejects that form --
        `focuswindow address:0x...` comes back as "')' expected near
        'address'" -- so `lua` carries the same request as a Lua dispatcher
        expression, built from the target selector.

        Which one to send is discovered, not assumed. The legacy string goes
        out first; if the reply is a Lua parse complaint
        (`_refused_as_lua`), this daemon is Lua-based, that is remembered,
        and the Lua form is sent instead and for every later call. A rejected
        legacy request changes nothing on the daemon, so discovery costs one
        wasted request on a modern Hyprland and nothing on an older one.

        Found when a torture-test run that had passed the day before failed
        with 27 interactions that never reported: `activate_window` was
        answering with an error string instead of focusing, so no window had
        focus and every injected key went nowhere.

        The window is looked for first, because not every dispatcher says
        when it is missing: a focus does, and a close answers "ok".
        """
        handle = self._handle(window)
        if not any(c.get("address") == handle for c in self.transport.clients()):
            raise WindowNotFound(f"no window at address {handle!r}")
        target = f"address:{handle}"
        legacy = f"{command} {params}{target}"
        if self._lua_dispatch is None:
            reply = self.transport.dispatch(legacy)
            if not _refused_as_lua(reply):
                self._lua_dispatch = False
                return self._checked(legacy, reply)
            self._lua_dispatch = True
        request = lua(target) if self._lua_dispatch and lua is not None else legacy
        return self._checked(request, self.transport.dispatch(request))

    @staticmethod
    def _checked(request, reply):
        """Return `reply` if the daemon accepted `request`, else raise.

        Hyprland answers a dispatch with the single word "ok" when it did
        what was asked, in both the legacy and the Lua syntax; anything
        else is its account of why it did not -- "warning: =[C]:-1:
        hl.focus: window not found", "error: ..." (measured live on
        0.56.2), "Invalid dispatcher" on older daemons. Nothing above this
        method reads the reply, so before this check a refused request was
        a silent no-op: the call returned and the window stayed where it
        was, and the first symptom was three layers away, as keys typed
        into a window that had never been focused. A window the daemon
        cannot find is `WindowNotFound`, as everywhere else in this module.
        """
        text = str(reply or "").strip()
        if text.lower() == "ok":
            return reply
        if "not found" in text.lower():
            raise WindowNotFound(f"hyprland: {text} (request: {request})")
        raise PyGUITestError(f"hyprland refused {request!r}: {text or 'no reply'}")

    def activate_window(self, window):
        """Raise and focus a window."""
        self.require(Capability.WINDOW_ACTIVATE)
        return self._dispatch(
            window,
            "focuswindow",
            lua=lambda target: f'hl.dsp.focus({{ window = "{target}" }})',
        )

    def _float(self, window):
        """Take a window out of the tiling layout so it can be placed.

        A tiled window's position and size belong to the layout, and
        Hyprland answers "ok" to a pixel move or resize of one without
        changing anything -- measured live on 0.56.2, where a freshly
        opened foot stayed at (12, 38) through `window.move` until it was
        floated, then went exactly where it was told. Same fact and same
        fix as `SwayBackend.move_window`'s `floating enable`. Already
        floating windows are unaffected.
        """
        return self._dispatch(
            window,
            "setfloating",
            lua=lambda target: (
                f'hl.dsp.window.float({{ action = "on", window = "{target}" }})'
            ),
        )

    def move_window(self, window, x, y):
        """Move a window's top-left corner to (x, y), floating it first."""
        self.require(Capability.WINDOW_PLACEMENT)
        self._float(window)
        return self._dispatch(
            window,
            "movewindowpixel",
            f"exact {x} {y},",
            lua=lambda target: (
                f'hl.dsp.window.move({{ x = {x}, y = {y}, window = "{target}" }})'
            ),
        )

    def resize_window(self, window, width, height):
        """Resize a window to `width` by `height`, floating it first.

        `hl.dsp.window.resize` takes the *size* as x and y, which reads oddly
        next to `move` taking a position in the same two names, but is what
        the dispatcher accepts: "Expected positions (x & y) or
        keep_aspect_ratio", verified live resizing to 900x700.
        """
        self.require(Capability.WINDOW_RESIZE)
        self._float(window)
        return self._dispatch(
            window,
            "resizewindowpixel",
            f"exact {width} {height},",
            lua=lambda target: (
                f"hl.dsp.window.resize({{ x = {width}, y = {height}, "
                f'window = "{target}" }})'
            ),
        )

    def close_window(self, window):
        """Ask Hyprland to close a window, via `closewindow`.

        The dispatcher sends the surface an xdg toplevel close event, so the
        application keeps its "Save changes?" say. The Lua spelling is
        `hl.dsp.window.close` -- in the daemon's own enumeration of
        `hl.dsp.window` (close, float, move, resize, set_prop, ...; see
        docs/validation.md's `hyprctl repl` dump), not guessed.
        """
        self.require(Capability.WINDOW_CLOSE)
        return self._dispatch(
            window,
            "closewindow",
            lua=lambda target: f'hl.dsp.window.close({{ window = "{target}" }})',
        )

    def minimize_window(self, window, minimized=True):
        """Minimize by moving to a special workspace.

        Hyprland has no minimize state either. Restoring brings the window to
        the *active* workspace, not the one it came from -- the original is
        not recorded.

        Restoring resolves the active workspace id via activeworkspace and
        dispatches the plain (non-silent) movetoworkspace to it. The
        previous form -- movetoworkspacesilent with "e+0" -- had two bugs at
        once: "silent" moves the window without showing it, which is the
        opposite of what a restore should do, and "e+0" is the
        relative-next-empty-workspace selector, not "the current one".
        Falls back to that old form if activeworkspace is unavailable on an
        older Hyprland, rather than failing outright.

        In the Lua syntax "silent" is spelled `follow = false`, which is
        what Hyprland's own and Omarchy's own bindings use. It is not
        `silent = true`: the dispatcher ignores a key it does not know, and
        a move that is not told otherwise *follows* the window -- so with
        the wrong key a focused window minimized straight into an open
        special workspace, still on screen. Measured live on 0.56.2, where
        `follow = false` leaves the monitor's specialWorkspace at id 0.
        """
        self.require(Capability.WINDOW_MINIMIZE)
        if minimized:
            return self._dispatch(
                window,
                "movetoworkspacesilent",
                "special:minimized,",
                lua=lambda target: (
                    'hl.dsp.window.move({ workspace = "special:minimized", '
                    f'follow = false, window = "{target}" }})'
                ),
            )
        try:
            workspace = self.transport.active_workspace()["id"]
        except (AttributeError, KeyError, TypeError):
            return self._dispatch(
                window,
                "movetoworkspacesilent",
                "e+0,",
                lua=lambda target: (
                    'hl.dsp.window.move({ workspace = "e+0", follow = false, '
                    f'window = "{target}" }})'
                ),
            )
        return self._dispatch(
            window,
            "movetoworkspace",
            f"{workspace},",
            lua=lambda target: (
                f'hl.dsp.window.move({{ workspace = "{workspace}", '
                f'window = "{target}" }})'
            ),
        )

    def screens(self):
        """Every monitor, with its logical size and scale.

        The size is hyprctl's `width`/`height` divided by its scale.
        Those two are a *physical pixel count* while every coordinate this
        backend answers in -- `geometry`, `move_window`, `window_at` -- is
        in Hyprland's logical layout space, so reporting them unchanged put
        `screens()[0].width` and `geometry()` in different units on any
        scaled output, against the same-unit promise `base.Screen` makes:
        on a 2560x1440 panel at scale 2 a maximized window's rectangle is
        1280x720 while `screens()` said 2560x1440, so a caller clamping a
        click to the screen had twice the space it thought.

        `scale` still carries the factor, so a caller that wants the
        physical count back can multiply. Rounded rather than truncated: a
        fractional scale rarely divides exactly, and `int()` on a value a
        hair under the integer loses a pixel off the edge a caller is
        aiming at. (Hyprland is also reported to adjust a fractional scale
        until the logical size comes out integral, which would make the
        rounding moot here; it is not relied on. `kscreen` imports this
        same function, measured on KWin, and `cosmic` deliberately floors
        instead -- see its `_Output.logical_width`.)

        **A quarter turn swaps the axes, and that is measured.** hyprctl
        publishes `width`/`height` as the *unrotated* panel mode with a
        `transform` beside them, so a turned output needs the axes
        exchanged before the division or a portrait display is reported as
        landscape. Measured on Omarchy (Hyprland, VGA-1 1920x1080 at scale
        1) by turning the output 90 degrees: `hyprctl monitors -j` still
        answered `width=1920 height=1080` with `transform=1`, while a
        maximized window on that same desktop measured 1056x1870 -- a
        portrait layout -- and `screens()` reported the landscape mode,
        which is the wrong way round.

        This is the opposite of KScreen, whose top-level `size` arrives
        with the rotation already applied, so swapping *there* was the
        double-swap a 0.35.0 development build shipped until it was
        measured (see `kscreen.KScreenBackend.screens`). Two compositor
        APIs, two answers, neither inferable from the other -- which is
        why both now rest on a reading rather than on a rule. The odd
        transforms are the quarter turns, the same 1/3/5/7 split
        `displayconfig.logical_monitors` applies to Mutter's.
        """
        self.require(Capability.SCREEN_INFO)
        return [
            Screen(
                index=index,
                width=width,
                height=height,
                scale=scale,
                name=name,
            )
            for index, (_, _, width, height, scale, name) in enumerate(
                self._monitor_rects()
            )
        ]

    def desktop_region(self):
        """Every monitor's logical rectangle, as one bounding box.

        See `GUIBackend.desktop_region`, where Hyprland was named as owed
        on the reasoning that it reports a size but no origin. `hyprctl
        monitors` reports `x` and `y` beside the size, in the logical
        layout space every coordinate this backend answers in -- the space
        `geometry()`, `move_window()` and `window_at()` already use.

        **The origin is logical while `width`/`height` are the physical
        mode, so only one half of each record is divided**, which is the
        same split `screens()` documents and the reason both go through
        `_monitor_rects`. A rectangle built from a logical origin and a
        physical extent overstates the desktop by the scale, and overstates
        it *asymmetrically* on a multi-monitor layout, since each origin
        already accounts for its neighbors' logical widths.
        """
        self.require(Capability.SCREEN_INFO)
        return layout_region(
            (x, y, width, height) for x, y, width, height, _, _ in self._monitor_rects()
        )

    def _monitor_rects(self):
        """Each monitor as `(x, y, width, height, scale, name)`, logical.

        One reader for both public methods: the quarter-turn swap and the
        scale division are the two things a reader of this backend has to
        get right, and having them in one place is what keeps
        `screens()`'s size and `desktop_region()`'s extent the same
        number.
        """
        rects = []
        for monitor in self.transport.monitors() or ():
            scale = monitor.get("scale", 1.0)
            width, height = monitor["width"], monitor["height"]
            if _quarter_turned(monitor.get("transform")):
                width, height = height, width
            rects.append(
                (
                    int(monitor.get("x", 0) or 0),
                    int(monitor.get("y", 0) or 0),
                    _logical(width, scale),
                    _logical(height, scale),
                    scale,
                    monitor.get("name", ""),
                )
            )
        return rects


_NIRI_MISSING_WINDOW = ("no such window", "no window", "not found", "does not exist")
"""Fragments of niri's `Err` text that mean the window is gone.

Matched as substrings of the daemon's own message rather than against an
error code, because niri's Reply carries prose on that arm -- the same
way `_LUA_DISPATCH_REFUSALS` above reads Hyprland's reply and
`SwayBackend._error_for` reads sway's. A refusal this does not recognize
stays a typed `PyGUITestError`, so nothing is silently read as a stale
handle.
"""


class NiriBackend(_WindowBackend):
    """niri, over its JSON IPC socket.

    The one backend here that cannot place a window. niri is a scrolling
    tiler: a window's position falls out of the layout, so there is no
    action that moves one to a coordinate, and the capability set says so
    rather than failing at call time. Resizing is a different matter --
    SetWindowWidth and SetWindowHeight work on tiled windows -- which is
    why WINDOW_RESIZE exists apart from WINDOW_PLACEMENT.

    There is no minimize either, and no scratchpad to stand in for one the
    way sway and Hyprland have.
    """

    name = "niri"

    def __init__(self, transport):
        """Drive niri through `transport`, a socket or CLI adapter."""
        self.transport = transport

    def close(self):
        """Close the transport."""
        self.transport.close()

    @property
    def capabilities(self):
        """Everything but placement and minimize, plus an event stream."""
        return CapabilitySet(
            (_COMMON - {Capability.WINDOW_PLACEMENT, Capability.WINDOW_MINIMIZE})
            | {Capability.WINDOW_RESIZE, Capability.WINDOW_EVENTS}
        )

    def _window(self, record):
        """Build a Window from a niri window record."""
        return Window(
            handle=record["id"],
            backend=self,
            title=record.get("title") or "",
            app_id=record.get("app_id") or "",
            pid=record.get("pid"),
        )

    def windows(self):
        """Every open window, the focused one last.

        The same order `CosmicBackend.windows()` documents at length, for the
        same reason and with the same limit: `Session.windows()` promises
        bottom-to-top and the tie-break in `find_window()`/`window_at()`
        reads only the last entry, while niri's IPC publishes no stacking
        order -- its window list comes back by window id. It does publish
        `is_focused`, so the focused window is moved to the end and the rest
        keep the order niri gave; the sort is stable, so that is the only
        change. With nothing focused the order is id order, and a tie between
        two same-titled windows is resolved by neither stacking nor focus.
        """
        self.require(Capability.WINDOW_LIST)
        return [self._window(record) for record in self._ordered_records()]

    @staticmethod
    def _focus_last(records):
        """`records` with the focused one moved to the end, stably.

        Routed through `base.focused_last`, which holds the one copy of the
        ordering rule. niri's IPC publishes no stacking order -- its window
        list comes back by id -- but it does publish `is_focused`, and
        `windows()`' docstring explains at length why that is the order this
        backend answers in.
        """
        return focused_last(records, lambda record: bool(record.get("is_focused")))

    def _records(self):
        """The window records niri reports, or a typed refusal.

        `NiriCLI._json` runs `json.loads(output or "null")`, so a
        `niri msg --json windows` that exits 0 with empty stdout answers
        None -- "nothing is known", which is not the same answer as the
        empty list's "no window is open". `_live_handle` and the workspace
        reads already keep that split; the listing paths did not, and
        iterating or sorting the None raised a bare TypeError out of
        `Session.windows()`/`find_window()` where every other transport
        failure in this module arrives typed.
        """
        records = self.transport.windows()
        if records is None:
            raise PyGUITestError(
                "niri answered a window listing with nothing at all (an "
                "empty IPC reply), so the window list is unknown rather "
                "than empty"
            )
        return records

    def _ordered_records(self):
        """The window records niri reports, the focused one last.

        Shared by `windows()` and `_windows_with_geometry()` because the order
        is part of the contract and two copies of it drift: `window_at()`
        resolves a tie by taking the *last* window covering the point, so a
        hit-test over an unordered list would answer with a different window
        than `find_window()` for the same two overlapping windows. The
        stream's opening snapshot in `_changes` is the third caller, for the
        same reason: a match taken from it has to be the one
        `Session.find_window` would name.
        """
        return self._focus_last(self._records())

    def _output_origins(self):
        """Workspace id -> the (x, y) origin of the output holding it.

        niri reports a window's position within its workspace view, not on
        the screen, so turning one into a screen coordinate needs the
        logical origin of the output that workspace lives on. Workspaces
        name their output; outputs carry the origin.
        """
        outputs = self.transport.outputs() or {}
        origins = {}
        for workspace in self.transport.workspaces() or []:
            logical = (outputs.get(workspace.get("output")) or {}).get("logical") or {}
            origins[workspace.get("id")] = (logical.get("x", 0), logical.get("y", 0))
        return origins

    @staticmethod
    def _rect(record, origin):
        """(x, y, width, height) for one window, or None if off-view.

        tile_pos_in_workspace_view is null for a window scrolled out of the
        current view or sitting on an inactive workspace -- niri genuinely
        does not have a position for it, so there is nothing to report.

        It is also null for an ordinary tiled window that *is* on screen,
        measured on niri 26.04, which is why `is_window_viewable` no longer
        reads this field. The consequence for callers that need a rectangle
        is unavoidable rather than hidden: `geometry` refuses with the
        reason, and `window_at` can answer None over a window that is
        visibly there, because a window with no rectangle cannot be
        hit-tested. Nothing here invents one.
        """
        layout = record.get("layout") or {}
        tile = layout.get("tile_pos_in_workspace_view")
        if tile is None:
            return None
        width, height = layout.get("window_size") or (0, 0)
        offset_x, offset_y = layout.get("window_offset_in_tile") or (0, 0)
        return (
            int(origin[0] + tile[0] + offset_x),
            int(origin[1] + tile[1] + offset_y),
            int(width),
            int(height),
        )

    def geometry(self, window):
        """A window's (x, y, width, height) in screen coordinates."""
        self.require(Capability.WINDOW_GEOMETRY)
        handle = self._handle(window)
        origins = self._output_origins()
        for record in self._records():
            if record["id"] == handle:
                rect = self._rect(
                    record, origins.get(record.get("workspace_id"), (0, 0))
                )
                if rect is None:
                    raise CapabilityUnsupported(
                        Capability.WINDOW_GEOMETRY,
                        self.name,
                        f"niri reports no position for window {handle!r} "
                        "(tile_pos_in_workspace_view is null), so there is "
                        "nothing to answer with. That happens for a window "
                        "scrolled out of the view or on an inactive "
                        "workspace -- and, measured on niri 26.04, for an "
                        "ordinary tiled window that is on screen, so it does "
                        "not by itself mean the window is hidden: ask "
                        "is_window_viewable for that",
                    )
                return rect
        raise WindowNotFound(f"no window with id {handle!r}")

    def is_window_viewable(self, window):
        """Whether `window` is currently visible.

        A tile position means visible. The absence of one is ambiguous, and
        the two causes need opposite answers, so it is not read alone.

        The assumption used to be that niri gives a tile a position within
        the workspace view exactly when it is on screen. Live niri disproved
        it: on 26.04 a kitty window that was focused, alone on its output,
        on the active workspace and plainly visible reported
        `tile_pos_in_workspace_view: null`, so reading that field answered
        False for the window the user was looking at -- a wrong answer, not
        a refusal. Reading the workspace instead gets the other case wrong,
        because a window scrolled out of the view sits on an active
        workspace just the same.

        So a null is taken as "scrolled away" only where niri gave some
        other window on that workspace a position, which shows the field is
        in use; where nothing on the workspace has one, the field is telling
        us nothing and the question becomes whether that workspace is the
        one being displayed.

        **The in-use probe asks tiled windows only**, which is the
        population the field is null for. Measured on niri 26.04: a
        *floating* window always carries a `tile_pos_in_workspace_view`
        while a tiled one never does, so counting floating windows as
        evidence made a single floating dialog anywhere on the workspace
        prove "the field is in use" and send every tiled window on it down
        the scrolled-away branch. That is the default state of a fresh KaOS
        login -- its wallet dialog floats on workspace 1 -- where
        `is_window_viewable` answered False for the very window
        `active_window()` named as focused, which a focused window can
        never be.

        **What True means here, stated exactly, because on niri 26.04 it is
        weaker than it looks.** Measured with a pixel oracle -- five tiled
        windows across a 1280x800 logical output, scrolled to each extreme,
        judged by counting each window's own color in a compositor
        screenshot -- *no* tiled window reported a position in any
        arrangement, focused or not. So on this version the tiled-sibling
        branch below cannot fire at all, every tiled window on an active
        workspace falls through to `workspace.is_active`, and a window
        genuinely scrolled out of the view reads True. Scored against the
        oracle, this reads 6 of those 10 arrangements correctly where
        counting floating windows read 4 -- and the 4 were right only as a
        side effect of calling every on-screen tiled window hidden. So:
        **True means "not known to be hidden"** on a compositor that
        publishes nothing to decide it with, and False is only ever
        returned on evidence. `geometry()` refuses outright for the same
        null, which is why the pair "viewable True, geometry refused" is
        the ordinary outcome for a tiled niri window rather than a
        contradiction -- visible but unplaceable, with nothing invented.
        """
        self.require(Capability.WINDOW_STATE)
        handle = self._handle(window)
        records = self._records()
        for record in records:
            if record["id"] != handle:
                continue
            layout = record.get("layout") or {}
            if layout.get("tile_pos_in_workspace_view") is not None:
                return True
            workspace_id = record.get("workspace_id")
            if any(
                (other.get("layout") or {}).get("tile_pos_in_workspace_view")
                is not None
                for other in records
                if other.get("workspace_id") == workspace_id
                and not other.get("is_floating")
            ):
                # niri is populating the field on this workspace, so a null
                # here means this window really is scrolled out of the view.
                return False
            # Nothing on the workspace has a position: the field is not in
            # use on this niri, so it says nothing about this window. Fall
            # back to whether the workspace is the one being displayed.
            for workspace in self.transport.workspaces() or []:
                if workspace.get("id") == workspace_id:
                    return bool(workspace.get("is_active"))
            return False
        raise WindowNotFound(f"no window with id {handle!r}")

    def _windows_with_geometry(self):
        """One windows() call and one origin lookup for the whole hit-test.

        In `windows()`' order, focused last, because `window_at()` resolves
        two overlapping windows by taking the last one that covers the point.

        Windows niri reports no position for are dropped rather than given a
        fake rectangle. Usually that is because they cannot be under the
        pointer, being scrolled away or on another workspace; on a niri that
        reports no position for tiled windows in view (26.04, measured) it
        means the hit-test has nothing to offer at all and answers None. A
        wrong rectangle would be worse than no answer -- see `_rect`.
        """
        origins = self._output_origins()
        result = []
        for record in self._ordered_records():
            rect = self._rect(record, origins.get(record.get("workspace_id"), (0, 0)))
            if rect is not None:
                result.append((self._window(record), rect))
        return result

    def active_window(self):
        """The focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        for record in self._records():
            if record.get("is_focused"):
                return self._window(record)
        return None

    def _live_handle(self, window):
        """This window's handle, refusing one niri no longer lists.

        The parity every other backend here already keeps. niri answers an
        action for a window that has gone in one of two ways, and neither
        reached a caller as the typed failure the rest of this module
        raises: a `Handled` that did nothing -- a close reported as a close
        -- or the `Err` arm, which `_niri_reply` raises as a plain
        `OSError` from inside the transport, where nothing above it knows
        the handle was the problem. Checking the list first turns the
        common case into `WindowNotFound` before anything is sent, which is
        the same shape `SwayBackend._command` gives it and the reason its
        own docstring calls a silent success "the one outcome a caller
        cannot afford to misread".

        One extra round trip per write, deliberately: niri's IPC is a
        request per connection, so this is a socket open and one JSON line,
        and the alternative is a write whose failure is invisible.
        """
        handle = self._handle(window)
        records = self.transport.windows()
        if records is None:
            # A transport that answers nothing is not a window that has
            # gone: the same split `_shown_workspaces` keeps above between
            # "nothing is shown" and "nothing is known". An empty list is
            # the other thing -- niri answering that no window is open --
            # and that really does mean this handle is stale.
            return handle
        for record in records:
            if record.get("id") == handle:
                return handle
        raise WindowNotFound(f"no window with id {handle!r}")

    def _action(self, name, handle, **arguments):
        """Perform one niri action on a window, with a typed failure.

        The residual race the check above cannot close: the window is
        listed, and is gone by the time the action lands a round trip
        later. niri reports that on its `Err` arm, which the transport
        raises as an `OSError` -- classified here the way
        `SwayBackend._error_for` classifies sway's own refusal text, so a
        handle that has gone stale is `WindowNotFound` either way and
        anything else is still a typed `PyGUITestError` rather than a bare
        transport error.
        """
        try:
            return self.transport.action(name, id=handle, **arguments)
        except OSError as exc:
            detail = str(exc)
            if any(marker in detail.lower() for marker in _NIRI_MISSING_WINDOW):
                raise WindowNotFound(
                    f"no window with id {handle!r} to {name}: {detail}"
                ) from exc
            raise PyGUITestError(f"niri refused {name}: {detail}") from exc

    def activate_window(self, window):
        """Raise and focus a window."""
        self.require(Capability.WINDOW_ACTIVATE)
        return self._action("FocusWindow", self._live_handle(window))

    def close_window(self, window):
        """Ask niri to close a window, via the `CloseWindow` action.

        niri's one graceful close -- the same request `niri msg action
        close-window` sends; the client answers with its own "Save
        changes?" dialog where it has one. Notable as the first window
        *write* this backend serves beyond resize and activate: niri has no
        minimize at all, but it does have close.
        """
        self.require(Capability.WINDOW_CLOSE)
        return self._action("CloseWindow", self._live_handle(window))

    def resize_window(self, window, width, height):
        """Resize a window to `width` by `height`.

        Two actions, because niri sizes the axes separately. SetFixed is
        the absolute arm of its SizeChange enum; the others adjust. One
        liveness check covers both: the window cannot be more absent for
        the second axis than it was for the first, and `_action` types
        whatever niri says about either.
        """
        self.require(Capability.WINDOW_RESIZE)
        handle = self._live_handle(window)
        self._action("SetWindowWidth", handle, change={"SetFixed": int(width)})
        return self._action("SetWindowHeight", handle, change={"SetFixed": int(height)})

    def _changes(self, timeout):
        """The stream as ("snapshot", windows) and ("event", event) pairs.

        The shared half of `window_events` and `wait_for_window`, and it is
        two kinds of item rather than one because niri's stream opens with
        a `WindowsChanged` carrying every window that is already open. That
        snapshot used to fall through this loop unmatched and be dropped --
        the one answer saying what was there at the moment the subscription
        began, thrown away -- which left `wait_for_window` reading
        `windows()` separately, with a gap between the two that a window
        could open in. Kept whole rather than flattened here, because the
        two callers want different things from it: `wait_for_window` takes
        the *last* match from the batch of existing windows, while
        `window_events` drops the batch entirely -- a subscriber is told
        about changes, not about what was already open.

        The windows in the snapshot are put in `windows()`' own order --
        focused last, through the same `_focus_last` that method uses, so
        the two cannot drift -- and the match a caller takes from it is
        therefore the one `Session.find_window` would name for the same
        title.

        Closes the transport's stream itself rather than letting the frame
        go and the reference count do it. The stream holds a second niri
        socket (`NiriSocket.event_stream`) or a `niri msg event-stream`
        subprocess, each released by its own `finally`, and *this*
        generator being closed does not reach those: it only drops the
        reference. That is enough on CPython and nowhere else, and
        `wait_for_window` abandons this stream on its very first item in
        the ordinary case, so the release is made explicit at the one place
        that knows the stream was opened here.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        known: set = set()
        stream = self.transport.event_stream(deadline=deadline)
        with contextlib.closing(stream):
            for payload in stream:
                if not isinstance(payload, dict) or len(payload) != 1:
                    continue
                name, body = next(iter(payload.items()))
                body = body or {}
                if name == "WindowsChanged":
                    records = self._focus_last(body.get("windows") or [])
                    known.update(record.get("id") for record in records)
                    yield "snapshot", [self._window(record) for record in records]
                elif name == "WindowOpenedOrChanged":
                    record = body.get("window") or {}
                    handle = record.get("id")
                    change = "title" if handle in known else "new"
                    known.add(handle)
                    yield (
                        "event",
                        WindowEvent(change=change, window=self._window(record)),
                    )
                elif name == "WindowClosed":
                    handle = body.get("id")
                    known.discard(handle)
                    yield (
                        "event",
                        WindowEvent(
                            change="close", window=Window(handle=handle, backend=self)
                        ),
                    )
                elif name == "WindowFocusChanged":
                    handle = body.get("id")
                    if handle is None:  # focus moved to a layer-shell surface
                        continue
                    yield (
                        "event",
                        WindowEvent(
                            change="focus", window=Window(handle=handle, backend=self)
                        ),
                    )

    def window_events(self, timeout=None):
        """Yield WindowEvents as niri reports them.

        niri's event names are mapped onto the same verbs the sway backend
        yields -- "new", "close", "focus", "title" -- so wait_for_window and
        every caller above it stay backend-agnostic.

        WindowOpenedOrChanged is one event for both cases, and niri does not
        say which it was. It is reported as "new" the first time a given id
        is seen on this stream and "title" afterwards, which is what a
        caller waiting for a window or for a title change actually needs.

        The stream's opening snapshot (`WindowsChanged`, see `_changes`) is
        **not** reported: it says what was already open, and "already
        open" is not a window event. Flattened into one "new" per window
        it made this the only WINDOW_EVENTS backend that announces the
        desktop a subscriber is already looking at -- `SwayBackend` has no
        initial state to send, `kwinevents` discards the queue that built
        up before iteration, `cosmic` delivers "only changes dispatched
        from this call onward", `gnomeshell` is signal-driven, and
        `win32` seeds its `known` set from `windows()` before reading its
        first event for exactly this reason. `Session.window_events`
        documents no initial state, so an ordinary "a window opened, do X"
        consumer fired once per already-open window on niri and nowhere
        else.

        Nothing is lost by dropping it here: `_changes` keeps the snapshot
        whole for `wait_for_window`, which reads it as the existing-window
        source that removes its scan/subscribe gap, and the ids in it
        still seed this stream's first-sighting rule -- so a change to one
        of those windows is a "title", not a "new".
        """
        self.require(Capability.WINDOW_EVENTS)
        for kind, payload in self._changes(timeout):
            if kind != "snapshot":
                yield payload

    def wait_for_window(self, title, timeout=None):
        """Block until a window whose title matches `title` appears.

        Last existing match rather than the first, for the reason
        `SwayBackend.wait_for_window` above gives: it is what keeps this
        method and `Session.find_window` naming the same window when
        several share a title.

        No separate `windows()` scan for a positive wait, unlike every other
        backend's version of this method, and nothing is lost by it: niri's
        event stream opens with the windows that are already open, so the
        existing-match check reads that snapshot instead. One source, one
        instant -- where a scan beside a subscription is two, with a gap
        between them that a window can open in.

        **A zero budget is the exception**, and takes the scan: the snapshot
        route cannot deliver a check at all without first opening a socket
        and reading its acknowledgement, so `timeout=0` answered None for a
        window that was already open. Every other backend answers a zero
        budget with exactly one look, because `Session._poll_until` calls
        its producer before it tests the deadline.

        `contextlib.closing` drops the stream on the early return, which is
        the common case here: the match is usually in the very first item.
        The stream is a real resource -- a second niri socket, or a
        `niri msg event-stream` subprocess, released by `_changes`'s own
        iteration ending -- and a bare loop returning out of the middle
        would leave that to garbage collection, which is what
        `SwayBackend`, `GnomeShellBackend` and `KWinEventsBackend` each say
        here too.
        """
        self.require(Capability.WINDOW_EVENTS)
        pattern = re.compile(title)
        if timeout is not None and timeout <= 0:
            # One check, and `windows()` is the only way to get one here.
            # `Session._poll_until` calls its producer *before* testing the
            # deadline, so every other backend answers a zero budget with a
            # single look at the window list -- sway's event-based version
            # keeps that by scanning beside its subscription. This one has
            # no scan: the snapshot it reads instead arrives only after a
            # socket has been opened and its acknowledgement read, which a
            # zero budget does not allow, so an already-open window came
            # back as None.
            existing = [w for w in self.windows() if pattern.search(w.title)]
            return existing[-1] if existing else None
        with contextlib.closing(self._changes(timeout)) as changes:
            for kind, payload in changes:
                if kind == "snapshot":
                    existing = [w for w in payload if pattern.search(w.title)]
                    if existing:
                        return existing[-1]
                elif payload.change in ("new", "title") and pattern.search(
                    payload.window.title
                ):
                    return payload.window
        return None

    def screens(self):
        """Every output, with size and scale.

        Outputs arrive as a name -> record mapping rather than a list, and
        a disabled output has no logical rectangle at all, so it is skipped
        rather than reported as a zero-sized screen.
        """
        self.require(Capability.SCREEN_INFO)
        screens: list[Screen] = []
        for name, output, logical in self._logical_outputs():
            screens.append(
                Screen(
                    index=len(screens),
                    width=logical.get("width", 0),
                    height=logical.get("height", 0),
                    scale=logical.get("scale", 1.0),
                    name=output.get("name", name),
                )
            )
        return screens

    def desktop_region(self):
        """Every enabled output's logical rectangle, as one bounding box.

        See `GUIBackend.desktop_region`, where niri was named as owed on
        the reasoning that it reports a size but no origin. It reports the
        origin in the same `logical` record as the size, and this backend
        has read it since before that note was written: `_output_origins`
        turns a window's workspace-relative position into a screen
        coordinate with exactly these numbers, so the space they live in is
        the space `geometry()` answers in -- already proven by every window
        rectangle this backend has ever returned.

        Everything in `logical` is logical, as the key says, so nothing is
        divided here -- unlike `kscreen` and `hyprland`, whose sizes arrive
        in physical pixels.
        """
        self.require(Capability.SCREEN_INFO)
        return layout_region(
            (
                logical.get("x", 0),
                logical.get("y", 0),
                logical.get("width", 0),
                logical.get("height", 0),
            )
            for _, _, logical in self._logical_outputs()
        )

    def _logical_outputs(self):
        """Every output with a logical rectangle, as `(name, record, logical)`.

        One reader for both public methods. A disabled output has no
        `logical` key at all, which is what makes this the filter rather
        than a separate enabled flag.
        """
        found = []
        for name, output in sorted((self.transport.outputs() or {}).items()):
            logical = output.get("logical")
            if not logical:
                continue
            found.append((name, output, logical))
        return found


_KDOTOOL_NAMES = frozenset({"getwindowname", "getwindowclassname"})

_KDOTOOL_READS = _KDOTOOL_NAMES | {"getwindowgeometry", "getwindowpid"}

_KDOTOOL_END = ("get_desktop", "get_desktop")
"""Commands chained after a question so that a complete answer says so.

Results arrive in the order the script sent them, so having these means
having everything before them. Two, because a window can be titled with a
bare number, which on its own reads exactly like one of them. A window titled
with the current desktop's own number still can: lose only the last marker,
and its title is taken for the first. That leaves no title at all, which is
also what a window that has gone looks like, so `run_kdotool` checks which.
"""

_KDOTOOL_ENDED = re.compile(r"(?<![^\n])([0-9]+)\n\1\n\Z")

_KDOTOOL_NOTHING_FOCUSED = ("No such object path", "of null")
"""What kdotool's stderr says when no window is active: to 0.2.3, then 0.3.0.

Its script reads a property of the null active window and dies. 0.3.0 passes
that error on; before it, KWin has already dropped the dead script by the
time kdotool asks for it to be stopped.
"""


def _kdotool_phrasings(argv):
    """The ways to put `argv` to kdotool, best first, ending with it as given.

    All but the last end in `_KDOTOOL_END`. `search` prints nothing unless
    it is the last command, so the ids it found have to be asked for:
    `getwindowid` sends one result a window but arrived in 0.2.2, and
    `getwindowgeometry` sends three, each one more that can be lost.
    """
    command = argv[1] if len(argv) > 1 else ""
    if command == "search":
        return [
            [*argv, "getwindowid", "%@", *_KDOTOOL_END],
            [*argv, "getwindowgeometry", "%@", *_KDOTOOL_END],
            list(argv),
        ]
    if command in _KDOTOOL_READS:
        return [[*argv, *_KDOTOOL_END], list(argv)]
    return [list(argv)]


def _bare_answer(result, has_answer, markers_rejected, believed, left):
    """The bare phrasing's verdict: ``(answer_or_None, believed)``.

    None keeps `run_kdotool` retrying. A bare command cannot mark
    completeness, so its empty success is one of two things: a real answer
    (an empty desktop's `search .`, which used to retry until the deadline
    turned a valid empty listing into PyGUITestError), or the
    0.1.0-on-Plasma-6.6 liar that prints nothing for every command.
    `_answers_get_desktop` tells them apart, asked once per call rather
    than once per retry -- `believed` is that cached verdict, threaded
    back to the caller's loop.
    """
    if result.stdout or not has_answer:
        return result.stdout, believed
    if markers_rejected:
        if believed is None:
            believed = _answers_get_desktop(left)
        if believed:
            return result.stdout, believed
    return None, believed


def _answers_get_desktop(timeout):
    """Whether this kdotool prints anything at all for `get_desktop`.

    The legacy path's lie detector: 0.1.0 on Plasma 6.6 exits 0 having
    printed nothing, for every command -- which made an empty `search .`
    read as a desktop with no windows -- while every vintage that answers
    anything answers `get_desktop`, windows or none. So a marker-less empty
    success is believed exactly when this prints, and the known liar keeps
    the retry-then-PyGUITestError it always earned.
    """
    try:
        result = subprocess.run(
            ["kdotool", "get_desktop"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=max(timeout, 0.1),
        )
    except Exception:  # noqa: BLE001 - an unanswerable probe proves nothing
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def run_kdotool(argv, timeout=DEFAULT_TIMEOUT):
    """Run a kdotool command and return its whole stdout, or raise.

    kdotool's script sends each result back as a separate D-Bus call, and
    before 0.3.0 kdotool printed whichever had arrived when KWin said the
    script had run -- so an answer could come back empty, or cut short, with
    exit 0 and nothing on stderr. That read as a desktop with no windows, a
    window with no title, or a window that did not exist. A question is
    therefore chained with `_KDOTOOL_END` and asked again until the end
    arrives or `timeout` has passed. Not a number of attempts: a busy
    machine loses one answer in four, and loses them in runs.

    `getactivewindow` can take no marker, but needs none: it prints one line
    or exits nonzero, so an empty answer is a lost one. Nothing being
    focused is the empty string here rather than the failure kdotool makes
    of it.

    0.1.0 has no command that works as a marker, so there the question goes
    out as given. Printing nothing at all is still asked again -- even an
    untitled window prints its empty line -- but an answer cut short cannot
    be told from a whole one.

    Commands that act on a window are run once, as given. They print
    nothing, so there is no answer to lose and nothing to tell a repeat from
    a second action.

    `timeout` covers all the asking, not each attempt. A missing kdotool is
    the `OSError` subprocess raises; every other failure is `PyGUITestError`.
    """
    text = " ".join(argv)
    phrasings = _kdotool_phrasings(argv)
    active = argv[1:2] == ["getactivewindow"]
    has_answer = active or len(phrasings) > 1
    markers_rejected = False
    empty_believable = None
    deadline = time.monotonic() + timeout
    left = timeout
    while left > 0:
        try:
            result = subprocess.run(
                phrasings[0],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=left,
            )
        except subprocess.TimeoutExpired as exc:
            if left < timeout:
                break
            raise PyGUITestError(f"{text} timed out") from exc
        left = deadline - time.monotonic()
        if result.returncode != 0:
            if len(phrasings) > 1 and "Unknown command" in result.stderr:
                # The marked phrasings are what let a lost answer be told
                # from an empty one, so once they are rejected the bare
                # command's word has to be final -- see the single-phrasing
                # branch below.
                markers_rejected = True
                del phrasings[0]
                continue
            if active and any(
                sign in result.stderr for sign in _KDOTOOL_NOTHING_FOCUSED
            ):
                return ""
            raise PyGUITestError(
                f"{text} failed ({result.returncode}): "
                f"{result.stderr.strip() or 'no output'}"
            )
        if len(phrasings) == 1:
            answer, empty_believable = _bare_answer(
                result, has_answer, markers_rejected, empty_believable, left
            )
            if answer is not None:
                return answer
            continue
        ended = _KDOTOOL_ENDED.search(result.stdout)
        if ended is None:
            continue
        answer = result.stdout[: ended.start()]
        if not answer and argv[1] in _KDOTOOL_NAMES:
            # Gone, or its name was taken for a marker: see `_KDOTOOL_END`.
            # Only an open window has a geometry, and that is never a number.
            if left <= 0:
                break
            if run_kdotool([argv[0], "getwindowgeometry", argv[2]], timeout=left):
                left = deadline - time.monotonic()
                continue
        if argv[1] == "search":
            ids = re.findall(r"^(?:Window )?(\{\S+\})$", answer, re.MULTILINE)
            return "".join(f"{handle}\n" for handle in ids)
        return answer
    raise PyGUITestError(
        f"{text} gave no complete answer in {timeout:g}s, though kdotool "
        "reported success each time it was asked. Versions before 0.3.0 can "
        "lose an answer, and 0.1.0 prints none at all on Plasma 6.6"
    )


def kdotool_active_last(rows, runner, handle_of):
    """`rows` with the active window's last, through one extra kdotool spawn.

    The `base.focused_last` contract, fed by `kdotool getactivewindow`
    because `kdotool search` answers in KWin's own order, which says nothing
    about stacking. One copy for both callers (`KdotoolBackend.windows` and
    kwinevents' `_matching_windows`), so the two kdotool paths cannot order
    two same-titled windows differently. Skipped outright for fewer than two
    rows -- the spawn costs real time on `find_window`'s polling hot path
    and a one-window listing has nothing to decide -- and best-effort like
    `_chained`: a listing is not worth failing over an ordering read, so any
    error leaves KWin's order standing.
    """
    if len(rows) < 2:
        return rows
    try:
        active = (runner(["kdotool", "getactivewindow"]) or "").strip()
    except Exception:  # noqa: BLE001 - best-effort; the order degrades
        return rows
    if not active:
        return rows
    return focused_last(rows, lambda row: handle_of(row) == active)


def _kdotool_pid(text):
    """Return the process id `getwindowpid` printed, or None if it had none.

    KWin answers 0 or -1 for a window whose process it does not know, such as
    an X11 one that never set `_NET_WM_PID`.
    """
    try:
        pid = int(text or "")
    except ValueError:
        return None
    return pid if pid > 0 else None


class KdotoolBackend(_WindowBackend):
    """KDE Plasma, via kdotool.

    The one place a CLI adapter is still the right answer: KWin exposes no
    simple socket, and kdotool already implements the D-Bus scripting dance.
    Output is xdotool-style text, and window ids are KWin UUIDs in braces.
    """

    name = "kdotool"

    def __init__(self, runner=None):
        """Drive kdotool, optionally through an injected `runner`."""
        self._runner = runner or self._run

    def _run(self, argv):
        """Run `argv` and return stdout, raising if it fails or hangs."""
        return run_kdotool(argv)

    @property
    def capabilities(self):
        """Window control minus outputs and events."""
        return CapabilitySet(_COMMON - {Capability.SCREEN_INFO})

    def _name_of(self, handle):
        """Return the title of the window with this handle, or "".

        Guarded like `_app_id_of` below, and for the reason that one is:
        `windows()` runs one of these per handle, so a window that closes
        between `kdotool search .` and its own name lookup makes kdotool
        exit non-zero -- and an unguarded title lookup turned that into a
        failed *listing*, with the other windows lost to a race involving
        none of them. A window whose title cannot be read is still a
        window, so it keeps its place with an empty title, the same
        "unknown" every backend here reports for a window that has not set
        one yet.
        """
        try:
            return (self._runner(["kdotool", "getwindowname", handle]) or "").strip()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return ""

    def _lines(self, argv):
        """Run `argv` and return its non-empty output lines."""
        output = self._runner(argv) or ""
        return [line.strip() for line in output.splitlines() if line.strip()]

    def windows(self):
        """Every open window, the focused one last.

        Five questions for the whole listing, not 2 + 3N -- and five
        subprocess spawns, unless `run_kdotool` has to ask one again: each
        kdotool invocation is a fork/exec plus KWin's D-Bus scripting round
        trip (~50-200ms), so reading every window's title and class with
        its own call made a 10-toplevel listing cost ~21 spawns and 1-4
        seconds -- paid by every find_window() poll (whose 0.5s interval
        the listing alone overran) and by the recorder's per-new-window
        checks. kdotool chains commands the way xdotool does, so one
        invocation reads one field for every handle; see `_chained` for
        the alignment check that keeps the batch honest and the per-window
        fallback when it cannot be.
        """
        self.require(Capability.WINDOW_LIST)
        handles = self._lines(["kdotool", "search", "."])
        if not handles:
            return []
        titles = self._chained(handles, "getwindowname")
        app_ids = self._chained(handles, "getwindowclassname")
        pids = self._chained(handles, "getwindowpid")
        if titles is None:
            titles = [self._name_of(handle) for handle in handles]
        if app_ids is None:
            app_ids = [self._app_id_of(handle) for handle in handles]
        if pids is None:
            pids = [self._pid_of(handle) for handle in handles]
        else:
            pids = [_kdotool_pid(text) for text in pids]
        # A fifth spawn where the listing holds a choice to make, because
        # `find_window` returns the *last* match as the topmost and
        # `kdotool search` answers in KWin's own order -- see
        # `kdotool_active_last` for the guard and the degradation.
        rows = kdotool_active_last(
            list(zip(handles, titles, app_ids, pids, strict=True)),
            self._runner,
            lambda row: row[0],
        )
        return [
            Window(handle=handle, backend=self, title=title, app_id=app_id, pid=pid)
            for handle, title, app_id, pid in rows
        ]

    def _chained(self, handles, command):
        """One field for every handle in a single invocation, or None.

        `kdotool <command> <id> getwindowid <id> ...` -- the xdotool-style
        chaining kdotool implements -- prints each command's lines in
        order, and every window's field is followed by its own handle,
        echoed back by `getwindowid`. That echo is the framing: the parse
        walks the output taking everything up to each expected handle line
        as that window's value, so a value carrying its own newline stays
        whole, and a value that *looks* like another answer cannot shift
        the fields of the windows after it. Counting lines could: the
        marked invocation's terminator is the desktop number printed
        twice, and a window titled exactly that number, met by a kdotool
        old enough to lose the final answer, made the count come out right
        with every later title moved up one window -- a silent
        mis-assignment where this batch's whole contract is that the
        fields cannot swap. A handle is a braced UUID minted per window,
        so nothing a title can plausibly be; one that is anyway, or any
        other shape surprise -- a missing echo, trailing lines, any error
        at all -- is None, and the caller falls back to the per-window
        reads this batch replaces, trading the speed back for the old,
        known-correct shape.
        """
        argv = ["kdotool"]
        for handle in handles:
            argv += [command, handle, "getwindowid", handle]
        try:
            output = self._runner(argv) or ""
        except Exception:  # noqa: BLE001 - best-effort; the fallback answers
            return None
        lines = output.splitlines()
        values = []
        start = 0
        for handle in handles:
            # kdotool prints some window answers bare and some as
            # "Window {id}" -- `_run_kdotool`'s search normalizer already
            # accepts both spellings, so the echo does here too.
            echoes = (handle, f"Window {handle}")
            for index in range(start, len(lines)):
                if lines[index].strip() in echoes:
                    values.append("\n".join(lines[start:index]).strip())
                    start = index + 1
                    break
            else:
                return None
        if any(line.strip() for line in lines[start:]):
            return None
        return values

    def geometry(self, window):
        """Parse xdotool-style geometry output.

        Window {uuid}
          Position: 100,200 (screen: 0)
          Geometry: 800x600

        KWin can report a position mid-animation as a fraction of a pixel
        (confirmed live: "545,274.5403238932292"), so each component is
        parsed as a float and rounded rather than handed straight to int().
        """
        self.require(Capability.WINDOW_GEOMETRY)
        handle = self._handle(window)
        x = y = width = height = None
        for line in self._lines(["kdotool", "getwindowgeometry", handle]):
            if line.startswith("Position:"):
                coords = line.split(":", 1)[1].split("(")[0].strip()
                x, y = (round(float(v)) for v in coords.split(","))
            elif line.startswith("Geometry:"):
                size = line.split(":", 1)[1].strip()
                width, height = (round(float(v)) for v in size.split("x"))
        if None in (x, y, width, height):
            raise WindowNotFound(f"no geometry for window {handle!r}")
        return (x, y, width, height)

    def active_window(self):
        """The focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        handle = (self._runner(["kdotool", "getactivewindow"]) or "").strip()
        if not handle:
            return None
        return Window(
            handle=handle,
            backend=self,
            title=self._name_of(handle),
            app_id=self._app_id_of(handle),
            pid=self._pid_of(handle),
        )

    def is_window_viewable(self, window):
        """Not available: kdotool has no mapped/visibility query.

        WINDOW_STATE is still declared for active_window's sake -- capabilities
        are coarser than this one verb, so the honest per-operation refusal
        has to happen here rather than by withholding the capability, which
        would also hide active_window.
        """
        raise CapabilityUnsupported(
            Capability.WINDOW_STATE,
            self.name,
            "kdotool has no mapped/visibility query",
        )

    def _act(self, window, command, *args):
        """Run a kdotool command against one window.

        Asks for the window first, because kdotool exits 0 in silence for one
        that has closed: every one of these returned normally having done
        nothing. Before rather than after, since `windowclose` working is
        also a window that is gone.
        """
        handle = self._handle(window)
        if not (self._runner(["kdotool", "getwindowgeometry", handle]) or "").strip():
            raise WindowNotFound(f"no window with id {handle!r}; it has closed")
        return self._runner(["kdotool", command, handle, *args])

    def activate_window(self, window):
        """Raise and focus a window."""
        self.require(Capability.WINDOW_ACTIVATE)
        return self._act(window, "windowactivate")

    def move_window(self, window, x, y):
        """Move a window's top-left corner to (x, y)."""
        self.require(Capability.WINDOW_PLACEMENT)
        return self._act(window, "windowmove", str(x), str(y))

    def resize_window(self, window, width, height):
        """Resize a window to `width` by `height`."""
        self.require(Capability.WINDOW_RESIZE)
        return self._act(window, "windowsize", str(width), str(height))

    def minimize_window(self, window, minimized=True):
        """Minimize a window, or restore it when `minimized` is False."""
        self.require(Capability.WINDOW_MINIMIZE)
        return self._act(window, "windowminimize" if minimized else "windowactivate")

    def close_window(self, window):
        """Ask KWin to close a window, via kdotool's `windowclose`.

        KWin's close request reaches the client as an ordinary xdg close,
        so the application keeps its "Save changes?" say -- `windowclose`
        is in kdotool's documented command set, alongside the
        `windowminimize`/`windowactivate` this backend already drives.
        """
        self.require(Capability.WINDOW_CLOSE)
        return self._act(window, "windowclose")

    def _app_id_of(self, handle):
        """Return a window's application identity from `getwindowclassname`.

        Mirrors `X11Backend._app_id`: this is the same field sway and
        Hyprland already call `app_id`, kept stable across a title that
        drifts. On KWin it does not distinguish a shell's own multiple
        surfaces (e.g. plasmashell's desktop, panels, and popups all report
        class "plasmashell") -- callers matching on this alone should not
        assume it is unique among a single application's windows.
        """
        try:
            return (
                self._runner(["kdotool", "getwindowclassname", handle]) or ""
            ).strip()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return ""

    def _pid_of(self, handle):
        """Return the process id of the window with this handle, or None."""
        try:
            return _kdotool_pid(self._runner(["kdotool", "getwindowpid", handle]))
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None


def for_compositor(compositor):
    """Build the window backend for a Compositor, or None.

    Prefers the socket transport and falls back to the CLI, so a working
    session needs no tool installed.
    """
    import os

    from .. import ipc
    from ..session import Compositor

    if compositor is Compositor.WLROOTS:
        # Select on which compositor's environment signature is actually
        # present, not on which transport happens to connect first and
        # which duck-type it satisfies -- a Hyprland session with swaymsg
        # merely installed would otherwise get a SwayBackend that fails on
        # every call, since connect_sway() was tried first unconditionally.
        if os.environ.get("SWAYSOCK") or os.environ.get("I3SOCK"):
            transport = ipc.connect_sway()
            if transport is not None:
                return SwayBackend(transport)
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            transport = ipc.connect_hyprland()
            if transport is not None:
                return HyprlandBackend(transport)
        if os.environ.get("NIRI_SOCKET"):
            transport = ipc.connect_niri()
            if transport is not None:
                return NiriBackend(transport)
        return None
    if compositor is Compositor.KWIN:
        import shutil

        return KdotoolBackend() if shutil.which("kdotool") else None
    if compositor is Compositor.COSMIC:
        from .cosmic import connect_cosmic

        # connect_cosmic owns every handshake failure and answers None;
        # this covers only what precedes the handshake -- socket creation
        # itself failing (EMFILE).
        try:
            return connect_cosmic()
        except OSError:
            return None
    return None


def for_tool(name, runner=None):
    """Legacy tool-name entry point, kept for the CLI fallbacks."""
    from .. import ipc

    if name == "swaymsg":
        return SwayBackend(ipc.SwayCLI(runner=runner))
    if name == "hyprctl":
        return HyprlandBackend(ipc.HyprlandCLI(runner=runner))
    if name == "niri":
        return NiriBackend(ipc.NiriCLI(runner=runner))
    if name == "kdotool":
        return KdotoolBackend(runner=runner)
    return None
