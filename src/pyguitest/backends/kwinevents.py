"""Window events on KDE, via an ad hoc KWin script.

The gap this fills: `kdotool` (this project's KDE window backend) has no
event-subscription mechanism at all -- no `behave`, no watch/wait
subcommand, nothing (checked against `kdotool --help` directly: purely
query/action, unlike `xdotool behave`). Every other window/input/element
capability this package can offer on KDE is already available; this is
the one real gap `Capability.WINDOW_EVENTS` closes.

The GNOME Shell extension (`gnomeshell.py`) exposes its own D-Bus signal,
because it runs inside the shell process and Gio makes that easy. KWin
scripts have no equivalent: introspecting `org.kde.kwin.Scripting` live
turned up `loadScript(path)`/`Script.run()` (load and run an arbitrary
script file at runtime -- no install-and-enable-in-System-Settings step,
unlike a real installed KWin Script or the GNOME extension) and
`callDBus(service, path, interface, method, ...)` *inside* the script
(call an existing D-Bus service -- well-documented; registering a new one
is not). So the architecture inverts relative to GNOME: this backend
hosts the D-Bus service itself, and `_kwin_window_events.js` is the
client, pushing one `Notify(change, id, title)` call per event.

Confirmed live, KDE Plasma 6 / KWin, 2026-09-03: `workspace.windowAdded`,
`.windowRemoved`, and a per-window `captionChanged` all fire correctly
against a real window open/close, each `callDBus` call reaching a
Python-hosted GDBus service. `window.internalId` matches `kdotool`'s own
window-handle format exactly (`{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}`),
cross-checked against a real `kdotool search .` listing -- the detail
that lets a `Window` this yields interoperate with `KdotoolBackend`'s
other operations (geometry, activate, ...) through the composite, since
`CompositeBackend` reads `Window.handle` directly with no ownership
check. See `_kwin_window_events.js`'s own header for the
`workspace.windowList()` vs `workspace.stackingOrder` finding (the former
reliably broke script execution; the latter, a plain property rather
than a method call, did not) and `docs/validation.md` for the full
narrative.

This backend has no window-listing of its own -- `wait_for_window()`
shells out to `kdotool search` for the "does a match already exist"
check, the same tool `KdotoolBackend` wraps, rather than duplicating
window enumeration here.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import time
from importlib import resources

from ..capabilities import Capability, CapabilitySet
from ..errors import BackendUnavailable, PyGUITestError
from . import portalrequest as _portalrequest
from .base import GUIBackend, Window
from .windows import WindowEvent, kdotool_active_last, run_kdotool

__all__ = ["KWinEventsBackend", "available"]

_KWIN_BUS_NAME = "org.kde.KWin"
_SCRIPTING_PATH = "/Scripting"
_SCRIPTING_INTERFACE = "org.kde.kwin.Scripting"
_SCRIPT_INTERFACE = "org.kde.kwin.Script"

# Must match _kwin_window_events.js's own BUS_NAME/OBJECT_PATH/INTERFACE.
_BUS_NAME = "org.pyguitest.KWinEvents"
_OBJECT_PATH = "/WindowEvents"
_INTERFACE = "org.pyguitest.KWinEvents"

_IFACE_XML = f"""
<node>
  <interface name="{_INTERFACE}">
    <method name="Notify">
      <arg type="s" direction="in" name="change"/>
      <arg type="s" direction="in" name="id"/>
      <arg type="s" direction="in" name="title"/>
    </method>
  </interface>
</node>"""

_MARKER = "pyguitest-boundary"
"""A change value this backend sends to its *own* service, never a window.

The subscription boundary, and the only ordered one available. Dispatching
the queued backlog and then clearing the list drops anything that arrived
*during* the dispatch -- a window opening in that window of time lost its
notification, under a stream that looked healthy. D-Bus delivers a message
this connection sends to itself after everything already delivered to it, so
a self-call queued behind the backlog marks where the backlog ends: what sits
in `_events` when the marker is handled is the past, and what arrives after
it is this subscription's.

Chosen rather than asking the script for one because the script is the
*client* here -- `callDBus` goes script-to-Python and there is no channel the
other way -- and `_HELLO` already proves a non-window change travels this
path cleanly.
"""

_HELLO = "hello"
"""The change `_kwin_window_events.js` reports once it has finished starting.

Must match the script's own closing `notify("hello", ...)` exactly, the
same way `_BUS_NAME`/`_OBJECT_PATH`/`_INTERFACE` must.

It exists because `loadScript` and `run` answering normally say that KWin
accepted the *file*, not that its JavaScript ran: a runtime failure part
way through -- a renamed scripting API, a Plasma this script has not been
updated for -- leaves the script resident and `isScriptLoaded` True with
no `Notify` ever sent. `WINDOW_EVENTS` was then advertised and
permanently silent, which from a caller's side is indistinguishable from
a desktop where nothing is happening: every `wait_for_window` simply ran
out its timeout. The hello is the script's last statement, so its
arrival proves every line above it ran -- including the walk over
already-open windows, which is the statement this module's header and the
script's own record as having reliably broken execution when it was
written as `workspace.windowList()`. `workspace.stackingOrder` is the
spelling that does not; the hello is what would catch a Plasma release on
which that stops being true.

A liveness signal and not a window change, so `_handle_method_call`
records it and forwards nothing: queued as an event it would surface as
a window nobody opened, with an empty handle.
"""

_LIVENESS_TIMEOUT = 2.0
"""How long construction waits for the script's hello before refusing.

Generous for a local D-Bus call a script makes as it starts, and short
enough that a KWin whose scripting is broken costs a connect() two
seconds rather than a session of silence."""
_LIVENESS_POLL = 0.02

_OWN_NAME_TIMEOUT = 5.0
_SUBPROCESS_TIMEOUT = 5.0
_SWEEP_TIMEOUT = 2.0
"""How long `_sweep` keeps unloading predecessors' copies of the script.

Generous for the case it is there for -- KWin removes one copy per call and
schedules each removal on its own loop, so this is several rounds of a
round-trip and a `deleteLater` -- and short enough that a KWin whose
scripting is wedged refuses the session rather than hanging it."""
_PLUGIN_NAME = "pyguitest-window-events"
"""What this script is called inside KWin, whatever path it was loaded from.

KWin addresses a loaded script by its plugin name, and the one-argument
`loadScript(path)` makes that name the file's *path*: two installs of this
package, or one harness deploying it to two directories, then register two
names and neither one's sweep can see the other's copy -- measured, with
every window event arriving twice. The two-argument
`loadScript(path, pluginName)` takes this instead, and three things follow,
all measured on Plasma 6:

- `isScriptLoaded` answers about the *name* (True) and not the path
  (False), so the sweep must name the same thing the load did;
- a second `loadScript` under a name already loaded is **refused** with
  `-1`, which makes two copies of *this* name impossible rather than
  merely detectable -- the duplication the sweep exists for cannot arise
  for a session that got this far;
- one `unloadScript(name)` clears it.

The path is swept as well as the name, for the upgrade case: a copy left
behind by a version that named scripts by their path is invisible to a
sweep of this name alone."""
_SWEEP_POLL = 0.05
_SWEEP_MIN_CALL_MS = 100
"""The least a sweep call is given, once its budget is spent.

A D-Bus call asked for 0ms is refused before it goes out, which would turn
the last question of a sweep -- the one that decides whether to refuse the
session -- into a guaranteed "cannot say". A tenth of a second is enough for
a KWin that is answering at all."""


_UNSUPPORTED = object()
"""The answer "there is no such method to call", as distinct from no answer.

D-Bus reports a method a service does not have as `UnknownMethod` (or
`UnknownInterface`), which is a fact about the service: no retry invents it,
so a sweep that cannot ask whether a script is loaded falls back to the
single best-effort unload. A call that *timed out* or was refused is the
other thing entirely -- the question is still open -- and the two were one
answer until a timeout became likely enough to matter (see
`_sweep`)."""

_MISSING_METHOD = ("unknownmethod", "unknowninterface", "unknownobject", "notsupported")
"""The D-Bus error names that mean "no such method here".

Matched on the text because Gio raises these as a `GLib.Error` whose domain
and code depend on how the error came back (an error *name* on the wire, a
local `G_DBUS_ERROR` otherwise), while the name itself is in the message
either way -- and this file cannot import GLib at module scope, since
PyGObject is exactly what it may not have."""


def _is_missing_method(refusal):
    """Whether a failed call means the method is not there to call."""
    text = f"{type(refusal).__name__}: {refusal}".lower()
    return any(name in text for name in _MISSING_METHOD)


def available():
    """Whether the library this backend needs is importable."""
    return _portalrequest.available()


def _accepting_timeout(runner):
    """`runner`, callable with the `timeout=` keyword the native runner takes.

    The injected-runner seam predates `timeout=`: a runner written for the
    one-argument shape is still a valid injection, so it is adapted here
    (dropping the keyword, since a test's canned answers have no deadline to
    bound) rather than required to grow a parameter it never reads. One that
    already accepts it -- positionally, by keyword, or via `**kwargs` --
    passes through untouched, native runner included. An uninspectable
    callable is passed through too: builtins and C callables mostly take
    ``**`` shapes, and a wrong guess there surfaces as the same TypeError
    the seam raised for everyone before, not a new failure.
    """
    try:
        parameters = inspect.signature(runner).parameters
    except (TypeError, ValueError):
        return runner
    if "timeout" in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    ):
        return runner
    return lambda argv, timeout=None: runner(argv)


class KWinEventsBackend(GUIBackend):
    """Window create/close/title-change events, via an ad hoc KWin script."""

    name = "kwinevents"

    def __init__(self, runner=None, connect=True):
        """Host the events service and load the script.

        `connect=False` skips both -- no D-Bus service is hosted, no KWin
        script is loaded, no session bus is touched at all -- leaving
        `self._events` as a plain empty list a test can append to
        directly, and `self._scripting` as a no-op stand-in `close()`
        does nothing to. That is the whole surface `window_events()` and
        `wait_for_window()`'s own logic depends on; nothing about *how*
        `self._events` gets populated is inside what those two methods
        do. Mirrors GnomeShellBackend's `proxy=None` injection in spirit
        -- a real KWin/D-Bus connection is compound state here rather
        than one proxy object, so a boolean gate stands in for it.
        """
        modules = _portalrequest.gio()
        if modules is None:
            raise BackendUnavailable(
                "PyGObject is not installed; pip install 'pyguitest[atspi]' "
                "pulls in the same dependency this needs"
            )
        self._Gio, self._GLib = modules
        # An injected runner wrote for the pre-0.40.0 shape takes only
        # `argv`; the native runner gained `timeout=` so `_handles` can
        # bound a scan. Adapted here, once, rather than at each call site:
        # an unadapted one-argument runner raised TypeError out of
        # `_existing_windows`, which failed `wait_for_window` before it
        # could return a match that was already on screen.
        self._runner = (
            self._run_kdotool if runner is None else _accepting_timeout(runner)
        )
        self._events: list[tuple[str, str, str]] = []
        self._connection = None
        self._registration_id = None
        self._own_name_id = None
        self._scripting = None
        self._context = None
        """The main context Gio delivers this service's calls on, set by
        `_host_service`; None until then, and for a `connect=False` backend
        that hosts nothing, where the global default context is used."""
        self._wake = None
        """The active window_events() call's loop.quit, while it is waiting
        on an empty queue -- None otherwise. Sole reason _handle_method_call
        needs no lock: both it and window_events() only ever touch this
        from the same GLib main context's callbacks, never concurrently."""
        self._alive = False
        self._boundary = None
        """How many queued events the backlog marker arrived behind.

        Set by `_handle_method_call` when it sees `_MARKER`, read by
        `_discard_backlog`, and None whenever no boundary is pending.
        """
        self._sweep_token = 0
        """Which sweep the next accepted marker must belong to.

        A marker delayed past `_SWEEP_TIMEOUT` by a starved context arrives
        after its own sweep has given up -- and with nothing to tell them
        apart the *next* sweep accepted it as its boundary and sliced the
        queue at a point that predates it, dropping events that had arrived
        since. Bumped for every sweep and again when one ends, so a late one
        is recognised as stale and ignored.
        """
        """Whether the KWin script has reported that it started running.

        Set by `_handle_method_call` on the script's `_HELLO` Notify and
        read by `_await_liveness`, which refuses the session if it never
        arrives. Stays False for a `connect=False` backend, which hosts
        nothing and loads no script, and nothing there asks."""

        if connect:
            try:
                self._host_service()
                self._scripting = self._load_and_run_script()
            except BaseException:
                # `_host_service()` has already claimed the bus name and
                # exported the object by the time the script load can fail,
                # and that failure is a documented, reachable one: the
                # factory's own docstring names "the script failing to load"
                # among the reasons construction raises where `available()`
                # saw nothing wrong. Nothing else can release the name --
                # `close()` is never reached on an object no caller was
                # handed, and there is no `__del__` anywhere in these
                # backends -- so it stayed owned for the life of the
                # process. Worse, it was claimed without DO_NOT_QUEUE, so a
                # later connect() in the same process queued behind this
                # abandoned ownership and timed out blaming "another
                # instance", which was this process all along. close() is
                # idempotent and suppresses its own errors, so it is safe
                # here however far construction got.
                self.close()
                raise
        else:
            self._scripting = _Closer(lambda: None)

    def _host_service(self):
        """Own `_BUS_NAME` and export the Notify method, waiting for both.

        Waits for the *name*, not the bus. Gio fires `bus_acquired` as soon
        as it is connected to the session bus -- before `RequestName` has
        even been sent -- and only then reports the outcome, as
        `name_acquired` or, for a name another connection already owns
        (queued behind it, since nothing here asks for `DO_NOT_QUEUE`), as
        `name_lost`. Returning on `bus_acquired` returned before the answer,
        so a second session in another process came up believing it owned
        the name -- and `_load_and_run_script`'s sweep, which is safe only
        because the name is owned first, then unloaded the live session's
        script. The object is still exported on `bus_acquired`, where the
        connection is first in hand; it is only the verdict that waits.

        Waited on the context the callbacks will arrive on, with the
        deadline *attached to that context* rather than read between
        iterations. Two reasons, both about `iteration(True)`, which blocks
        until some source is ready:

        - A clock tested between iterations cannot interrupt one. A
          `RequestName` whose answer never came -- a wedged bus daemon --
          left `_OWN_NAME_TIMEOUT` describing nothing, and construction
          blocked for as long as the bus stayed quiet. A timeout source on
          the same context is what wakes the wait, so the refusal below is
          reachable rather than aspirational.
        - Gio delivers these callbacks on whatever context was
          thread-default when `bus_own_name` was called, which is not the
          global default one where a caller has pushed its own (this
          package pushes one around every asynchronous AT-SPI action).
          Iterating the default context there dispatches nothing and times
          out owning a name the bus had already granted.
        """
        node_info = self._Gio.DBusNodeInfo.new_for_xml(_IFACE_XML)
        interface_info = node_info.interfaces[0]
        acquired = []

        def on_bus_acquired(connection, _name):
            """Export the Notify method on the connection just made."""
            self._connection = connection
            self._registration_id = connection.register_object(
                _OBJECT_PATH, interface_info, self._handle_method_call, None, None
            )

        def on_name_acquired(_connection, _name):
            """Record that the bus name is ours."""
            acquired.append(True)

        def on_name_lost(_connection, _name):
            """Record that the bus name could not be taken."""
            acquired.append(False)

        self._own_name_id = self._Gio.bus_own_name(
            self._Gio.BusType.SESSION,
            _BUS_NAME,
            self._Gio.BusNameOwnerFlags.NONE,
            on_bus_acquired,
            on_name_acquired,
            on_name_lost,
        )
        context = (
            self._GLib.MainContext.get_thread_default()
            or self._GLib.MainContext.default()
        )
        # Kept, not just used: this is the context the exported object's
        # `Notify` calls will be dispatched on, so `window_events` has to
        # run its loop on the same one. Running it on the global default
        # while a caller had pushed its own meant nothing dispatched the
        # queued calls at all -- a bounded wait returned no events, an
        # unbounded one never returned.
        self._context = context
        expired = []

        def expire(*_args):
            """Record the deadline, and say so once: GLib drops a False source."""
            expired.append(True)
            return False

        deadline = self._GLib.timeout_source_new(int(_OWN_NAME_TIMEOUT * 1000))
        deadline.set_callback(expire)
        deadline.attach(context)
        try:
            while not acquired and not expired:
                context.iteration(True)
        finally:
            deadline.destroy()
        if not acquired or acquired[-1] is False:
            # The two ways this fails are different news, and the second is
            # the one a caller can act on. Measured: a name another session
            # holds is answered `name_lost` in about 70ms, so a refusal that
            # took the whole deadline is a bus that said nothing at all.
            why = (
                f"another instance may already be running (it answered that "
                f"{_BUS_NAME} is taken)"
                if acquired
                else f"the session bus did not answer the request within "
                f"{_OWN_NAME_TIMEOUT}s"
            )
            raise BackendUnavailable(
                f"could not own {_BUS_NAME} on the session bus -- {why}"
            )

    def _handle_method_call(
        self, connection, sender, path, interface, method, params, invocation
    ):
        """The Notify method the KWin script calls, once per event.

        One of those calls is not an event: the script's own `_HELLO`,
        sent as its last statement to say that it ran. That is recorded
        for `_await_liveness` and forwarded to nobody -- queued as an
        event it would surface as a window nobody opened.
        """
        if method == "Notify":
            change, window_id, title = params.unpack()
            if change == _HELLO:
                self._alive = True
            elif change == _MARKER:
                # Everything queued ahead of our own self-call is the
                # backlog; everything after it belongs to this
                # subscription. See `_MARKER`. The id carries the sweep it
                # was sent for: one from a sweep that already gave up is not
                # this sweep's boundary and must not slice its queue.
                if window_id == str(self._sweep_token):
                    self._boundary = len(self._events)
                invocation.return_value(None)
                return
            else:
                self._events.append((change, window_id, title))
            invocation.return_value(None)
            if self._wake is not None:
                self._wake()

    @staticmethod
    def _sweep(unload, still_loaded):
        """Unload every resident copy of the script, or refuse.

        One `unload` per round, because that is what KWin's own
        `unloadScript` does -- the first script matching the name -- and
        then `still_loaded` again, because the removal it schedules is a
        `deleteLater` that only takes effect once KWin's loop runs. Rounds
        until nothing is left, bounded by `_SWEEP_TIMEOUT`, and
        `BackendUnavailable` if a copy survives it: adding another producer
        to one that would not go is how every window event came to arrive
        twice, and a refusal naming the leftover is something a caller can
        act on (restart KWin's scripting, or the session).

        Three answers, not two, and the third is split. `_UNSUPPORTED` is
        a KWin that does not have `isScriptLoaded` at all: nothing here can
        be checked on such a desktop, so it gets the single best-effort
        unload this did before the loop existed, and the load proceeds.
        None is a question that was *asked* and not answered -- a call that
        timed out, a KWin that refused it -- which says nothing about
        whether a copy is resident; it is retried for as long as the budget
        lasts and refuses if it never clears. The two used to be one
        answer, and since the calls are now bounded by the sweep's own
        budget, a timeout is the more likely of them: read as "no such
        method" it skipped straight to loading another producer.

        A None *after* a copy has been seen refuses for the same reason:
        the question that mattered went unanswered, so clearance was never
        established, and loading on top of what may still be there is the
        duplication this exists to prevent.

        Both calls are bounded by the sweep's own budget rather than by the
        proxy's default (25s): the deadline is taken before the first
        question, and each call gets what is left of it, so a KWin whose
        scripting has stopped answering costs the construction two seconds
        rather than a minute.
        """
        deadline = time.monotonic() + _SWEEP_TIMEOUT

        def budget():
            """Milliseconds left of the sweep, for the next call."""
            return max(_SWEEP_MIN_CALL_MS, int((deadline - time.monotonic()) * 1000))

        loaded = still_loaded(budget())
        if loaded is _UNSUPPORTED:
            unload(budget())
            return
        while loaded is not False and time.monotonic() < deadline:
            unload(budget())
            # Asked after a pause, not straight away: the removal KWin
            # schedules only takes effect once its own loop runs, so an
            # immediate re-read answers True about a script already going.
            time.sleep(_SWEEP_POLL)
            loaded = still_loaded(budget())
        if loaded is not False:
            why = (
                "is still loaded"
                if loaded
                else "may still be loaded -- KWin did not answer "
                "isScriptLoaded within the sweep's budget"
            )
            raise BackendUnavailable(
                f"a copy of the window-events KWin script {why} "
                f"after {_SWEEP_TIMEOUT}s of unloading it -- a previous "
                "session's, left behind when it was killed. Loading another "
                "would duplicate every window event, so this is refused; "
                "restarting the Plasma session clears it"
            )

    def _load_and_run_script(self):
        """Load `_kwin_window_events.js` into KWin and start it running.

        Returns a small object exposing `.close()`, which unloads it --
        matching the shape an injected fake needs for tests.

        The script is addressed by its *plugin name* throughout, and the
        one-argument `loadScript(path)` gives it one: KWin's
        `AbstractScript` constructor fills a null plugin name in with the
        file path (`scripting.cpp`, `if (m_pluginName.isNull())
        m_pluginName = scriptName;`), so `unloadScript(path)` names exactly
        the script `loadScript(path)` registered, and names nothing -- it
        returns False -- when none is loaded under it. That makes the unload
        safe to issue without knowing whether a load took, which both uses
        below depend on.

        That path-as-name is what the two-argument
        `loadScript(path, pluginName)` replaces, and why: the name was the
        *deployment path*, so two installs of this package -- or one test
        harness deploying it to two directories -- registered two names and
        neither one's sweep could see the other's copy. Measured by
        accident on a KDE box: three probe trees of one afternoon each left
        a copy, two outlived their files (KWin keeps the compiled script),
        and every window event arrived twice until each name was unloaded
        by hand. `_PLUGIN_NAME` carries what the constant buys, all of it
        measured on the same box; the one-argument form remains the
        fallback for a KWin that will not take a name, with the gap above.

        A load that answers `-1` is KWin refusing it -- the name is already
        taken, which after a sweep that reported the name clear means a
        copy appeared in between -- and that is a refusal here rather than
        a script id nobody can address: `/Scripting/Script-1` is a path no
        object sits at, so the proxy and `run` below would fail with a
        message about the wrong thing.

        KWin registers the script *before* replying with its id
        (`scripts.append(script); return id;`), so a `loadScript` that
        fails on this side -- the reply timed out, the connection dropped
        mid-call -- can still have loaded it. An unload gated on having
        *seen* the id would skip exactly that case and leave the script
        resident, calling `Notify` on this bus name for the life of the
        compositor. So every failure unloads, not only the ones after a
        reply. The same leak has a second route: a session killed outright
        (`SIGKILL`, a crashed harness) never runs the closer, and the next
        session's `loadScript` does not notice -- KWin's duplicate check
        compares the plugin name *as passed*, null here, which no
        registered script carries -- so two copies of the script run and
        every window event arrives twice. A sweep of the plugin name before
        loading clears a predecessor's copy; it is ours to clear, since the
        bus name this backend owns first keeps two live sessions from
        coexisting.

        *Copies*, plural, and that is why the sweep is a loop: two sessions
        killed outright leave two, and one `unloadScript` removes one of
        them -- KWin's own takes the first script matching the name
        (`scripting.cpp`, `unloadScript` -> `findScript` -> a single
        `deleteLater`) and answers True. Swept once, a third copy was then
        added on top of a survivor and every event still arrived twice. So
        the sweep asks `isScriptLoaded` between unloads and stops when KWin
        says none is left, bounded by `_SWEEP_TIMEOUT` -- the removal is a
        `deleteLater`, so the answer only turns False once KWin's own loop
        runs -- and refuses rather than adding to a pile it could not
        clear. A KWin that will not answer `isScriptLoaded` at all (an
        older one, a refused call) is left the single best-effort unload
        this always did: no worse than before, and still not a reason to
        refuse the session.
        """
        script_path = str(
            resources.files("pyguitest.backends") / "_kwin_window_events.js"
        )
        # What the script is *called* in KWin, as opposed to where it
        # lives. The path is the fallback name, and `_sweep` is run over
        # both: this install's own path-named copy is what an older
        # version of this package would have left behind.
        plugin = [_PLUGIN_NAME]
        kwin = self._Gio.DBusProxy.new_for_bus_sync(
            self._Gio.BusType.SESSION,
            self._Gio.DBusProxyFlags.NONE,
            None,
            _KWIN_BUS_NAME,
            _SCRIPTING_PATH,
            _SCRIPTING_INTERFACE,
            None,
        )

        def unload(timeout_ms=-1, name=None):
            """Unload the script by plugin name, best-effort.

            Best-effort in every use: before a load it clears a predecessor
            that may not exist, after a failure it clears a load that may
            not have taken, and on close the session is going away anyway.
            `timeout_ms` is the sweep's remaining budget where the sweep is
            the caller; -1, the proxy's own default, everywhere else, since
            a rollback or a close has no budget to keep to.
            """
            with contextlib.suppress(Exception):
                kwin.call_sync(
                    "unloadScript",
                    self._GLib.Variant("(s)", (name or plugin[0],)),
                    self._Gio.DBusCallFlags.NONE,
                    timeout_ms,
                    None,
                )

        def still_loaded(timeout_ms=-1, name=None):
            """Whether KWin still has a script under this plugin name.

            `_UNSUPPORTED` where the method is not there to call -- D-Bus
            answers that as `UnknownMethod`/`UnknownInterface`, and no
            retry invents it. None where the call was made and produced no
            usable answer: it timed out, KWin refused it, the reply came
            back in another shape. Neither is False, and the sweep treats
            the two differently (see `_sweep`): the first is a desktop that
            cannot be checked, the second a question still open.
            """
            try:
                answer = kwin.call_sync(
                    "isScriptLoaded",
                    self._GLib.Variant("(s)", (name or plugin[0],)),
                    self._Gio.DBusCallFlags.NONE,
                    timeout_ms,
                    None,
                )
            except Exception as refusal:  # noqa: BLE001 - a KWin that will not say
                return _UNSUPPORTED if _is_missing_method(refusal) else None
            try:
                return bool(answer.unpack()[0])
            except Exception:  # noqa: BLE001 - an answer in another shape
                return None

        def load():
            """Load the script under `_PLUGIN_NAME`, or under its path.

            The two-argument form first, which is what keeps the name
            independent of the directory the package sits in. A KWin that
            does not take it leaves the one-argument form and the
            path-as-name behaviour that came before -- worse, but not a
            reason to refuse the session, and `plugin` then records what
            the unloads must name.
            """
            try:
                return kwin.call_sync(
                    "loadScript",
                    self._GLib.Variant("(ss)", (script_path, _PLUGIN_NAME)),
                    self._Gio.DBusCallFlags.NONE,
                    -1,
                    None,
                ).unpack()[0]
            except Exception as refused:
                if not _is_missing_method(refused) and "signature" not in str(refused):
                    raise
                plugin[0] = script_path
                return kwin.call_sync(
                    "loadScript",
                    self._GLib.Variant("(s)", (script_path,)),
                    self._Gio.DBusCallFlags.NONE,
                    -1,
                    None,
                ).unpack()[0]

        # Both names: the constant this load will use, and the path an
        # older version of this package would have left a copy under.
        self._sweep(unload, still_loaded)
        if plugin[0] != script_path:
            self._sweep(
                functools.partial(unload, name=script_path),
                functools.partial(still_loaded, name=script_path),
            )
        try:
            script_id = load()
            if script_id == -1:
                raise BackendUnavailable(
                    f"KWin refused to load the window-events script: "
                    f"{plugin[0]!r} is already taken, so a copy was "
                    "registered under it between the sweep and the load"
                )
            script = self._Gio.DBusProxy.new_for_bus_sync(
                self._Gio.BusType.SESSION,
                self._Gio.DBusProxyFlags.NONE,
                None,
                _KWIN_BUS_NAME,
                f"{_SCRIPTING_PATH}/Script{script_id}",
                _SCRIPT_INTERFACE,
                None,
            )
            script.call_sync("run", None, self._Gio.DBusCallFlags.NONE, -1, None)
            self._await_liveness()
        except Exception as exc:
            # KWin keeps a loaded script whether or not this object survives
            # to unload it, and only the closer returned below unloads one --
            # never created when this raises. So any failure past the point
            # KWin may have registered the script (which is *every* failure
            # here, the docstring says why a load that raised counts) left
            # it resident with nothing holding a handle. Unloaded instead,
            # and the original failure is still what surfaces.
            unload()
            raise BackendUnavailable(
                f"could not load/run the window-events KWin script: {exc}"
            ) from exc

        return _Closer(unload)

    def _await_liveness(self):
        """Wait for the script's hello, or refuse the session.

        `run` returning says KWin started the script, not that the script
        ran: its JavaScript can fail on any line, and what is left is a
        resident script that `isScriptLoaded` reports as loaded and that
        never calls `Notify` again. Nothing downstream could tell that from
        a quiet desktop -- `WINDOW_EVENTS` stayed advertised and every wait
        timed out -- so the one thing worth checking is whether the script
        spoke at all, which `_HELLO` is for.

        Polled with a *non-blocking* iteration rather than a loop bounded
        by a timeout source the way `_host_service`'s wait is: the hello is
        a method call already queued on this context, so dispatching
        whatever is ready is the whole job, and a blocking iteration here
        would wait on sources this has no business waiting for -- including,
        on a `connect=False` backend, none at all.

        Raised inside `_load_and_run_script`'s own try, deliberately: that
        handler unloads the script before re-raising, and a script that
        will not talk is still a script KWin is running.
        """
        context = self._context or self._GLib.MainContext.default()
        deadline = time.monotonic() + _LIVENESS_TIMEOUT
        while not self._alive and time.monotonic() < deadline:
            context.iteration(False)
            time.sleep(_LIVENESS_POLL)
        if not self._alive:
            raise BackendUnavailable(
                f"the window-events KWin script loaded and ran but never "
                f"reported that it started within {_LIVENESS_TIMEOUT:g}s. "
                "That is what a JavaScript failure inside KWin looks like "
                "from here -- a renamed scripting API, or a Plasma release "
                "this script has not been updated for -- and it would "
                "otherwise leave WINDOW_EVENTS advertised and permanently "
                "silent. KWin logs the script's own error: "
                "`journalctl --user -u plasma-kwin_wayland`"
            )

    def _run_kdotool(self, argv, timeout=_SUBPROCESS_TIMEOUT):
        """Run a kdotool command, returning its stripped stdout, or None.

        None for a command whose output says nothing about the desktop --
        kdotool missing, still going at `timeout`, or **exited
        nonzero** -- and that is deliberately not the `''` a command that
        ran and printed nothing returns. The two were the same answer
        until PR #91's third round, which is how `_still_open` came to
        read a timed-out scan as "no such window" and discard a live
        match: see its docstring. Callers that are matching on output
        treat the two the same way; the one that is deciding whether a
        window exists does not.

        The exit status is the half that round left out, caught in its
        fourth: a kdotool that fails *after* starting -- no KWin script
        registered, the D-Bus call refused, a handle that went away
        between the scan and the question -- exits nonzero and commonly
        prints its complaint on stderr and nothing on stdout. Reading
        that as an empty desktop is the same defect in a second shape,
        and the shape more likely to happen than a five-second timeout.

        The third shape exits zero: a kdotool before 0.3.0 can print an
        empty or cut-short answer and call it a success. `run_kdotool`
        recognizes one and asks again, and raises if none was ever whole.
        """
        try:
            return run_kdotool(argv, timeout=timeout).strip()
        except (OSError, PyGUITestError):
            return None

    @property
    def capabilities(self):
        """Window events only -- everything else on KDE comes from kdotool."""
        return CapabilitySet({Capability.WINDOW_EVENTS})

    def _discard_backlog(self, context):
        """Drop every window change that queued before this call.

        The service is hosted and the script loaded at *construction*, and
        Gio queues this object's `Notify` calls on the context from the
        moment the name is owned -- nothing dispatches them until something
        iterates it. So by the time anything asked for events the queue held
        every window change since the session began, each carrying the title
        that window had *then*, and `window_events` deliberately drained the
        lot: the first `wait_for_window` after any desktop activity could
        answer with a window that closed minutes ago, or with a stale title
        for one still open. A subscription that reports the past is worse
        than one that reports nothing, because the caller cannot tell.

        Clearing `self._events` is not enough on its own: a call that has
        arrived and not yet been dispatched is held by the *context*, and
        would land in the queue during the first wait and be yielded as if
        it had just happened. So the backlog is dispatched -- the only way
        to empty it -- and the events it produces are thrown away. What
        arrives from here on is what this call reports; an already-open
        window is `wait_for_window`'s existing-windows scan's business, not
        the stream's.

        Bounded by `_SWEEP_TIMEOUT`, like every other loop in this file that
        turns the context over, and for a reason the others share: this is
        not necessarily *our* context. `_host_service` keeps whatever was
        thread-default when it subscribed, which is the global default one
        unless a caller pushed its own, so the sources `pending()` reports
        ready can belong to the application. One that re-arms as fast as it
        is dispatched -- an idle returning `G_SOURCE_CONTINUE` -- keeps
        `pending()` true forever, and an unbounded loop here would never
        reach the `clear()` below: a hang inside the first `next()` rather
        than a stale event. Running out of time costs a backlog that is
        dropped from `self._events` without having been dispatched, which
        is the lesser of the two.
        """
        self._boundary = None
        self._sweep_token += 1
        marked = self._mark_boundary()
        deadline = time.monotonic() + _SWEEP_TIMEOUT
        while time.monotonic() < deadline:
            if self._boundary is not None:
                break
            if context.pending():
                context.iteration(False)
                continue
            if not marked:
                break
            # Nothing to dispatch and the marker has not landed yet: it is
            # in flight through the bus daemon, so wait rather than spin a
            # non-blocking iteration until the deadline.
            time.sleep(_LIVENESS_POLL)
        if self._boundary is not None:
            # Drop the past and keep what arrived behind the marker: a
            # window that opened *during* the sweep used to be cleared away
            # with the backlog it had nothing to do with.
            del self._events[: self._boundary]
        else:
            # No marker came back -- an old Gio, a refused self-call, or a
            # context too busy to turn over inside `_SWEEP_TIMEOUT`. The
            # unconditional clear is what this did before, and a dropped
            # backlog beats a replayed one.
            self._events.clear()
        self._boundary = None
        # Whatever happened, this sweep is over: a marker still in flight
        # belongs to it and not to whoever sweeps next.
        self._sweep_token += 1

    def _mark_boundary(self):
        """Queue a `_MARKER` Notify to this backend's own service.

        Fire-and-forget, and asynchronous on purpose: a synchronous call to
        our own object would wait for a reply that only this thread's own
        loop iteration can produce, which is a deadlock rather than a
        handshake. False where the call could not be made at all, which puts
        `_discard_backlog` back on its previous unconditional clear.
        """
        if self._connection is None:
            return False
        try:
            self._connection.call(
                _BUS_NAME,
                _OBJECT_PATH,
                _INTERFACE,
                "Notify",
                self._GLib.Variant("(sss)", (_MARKER, str(self._sweep_token), "")),
                None,
                self._Gio.DBusCallFlags.NONE,
                int(_SWEEP_TIMEOUT * 1000),
                None,
                None,
            )
        except Exception:  # noqa: BLE001 - any failure falls back to the clear
            return False
        return True

    def window_events(self, timeout=None):
        """Yield the window changes the KWin script reports from here onward.

        Changes from the start of iteration, which is the subscription
        semantics every other backend's version of this method keeps: the
        queue that built up before it is discarded first, for the reason
        `_discard_backlog` sets out at length.

        A generator function, so that line is drawn on the first `next()`
        rather than at the call -- the same point every other backend opens
        its own subscription, which is what lets `Session.window_events`
        document one behaviour without naming a platform. "From the start
        of iteration" is the contract either way: a caller that takes this
        iterator, does something and then starts reading gets what happened
        from the moment it started reading, and one that abandons it
        unread has started nothing and discarded nothing.

        The pair underneath (`_subscribe_window_events`,
        `_window_event_stream`) exists because `wait_for_window` has to
        draw that line *before* it scans the current windows -- a window
        that opened in between would otherwise be in neither answer. That
        ordering belongs to the one method that scans; see
        `wait_for_window`, and `SwayBackend`/`win32.Win32Backend` for the
        same split.

        Mirrors GnomeShellBackend's own version of this method closely:
        one GLib.MainLoop for the whole call, woken either by a timeout
        source or by `_handle_method_call` calling `self._wake()` (its
        `on_signal`'s job there) the moment a Notify arrives -- rather
        than a bare `context.iteration(True)` poll, which an earlier
        draft used and had a real bug, caught before it ever ran against
        a live KWin: with nothing else scheduled on the context (exactly
        the state a `connect=False` test backend is in, deliberately, so
        its own event queue can be exercised without a real KWin),
        `iteration(True)` blocks waiting for a source that will never
        fire, silently ignoring `timeout` altogether.

        Events that arrive *during* the call, including while this
        generator is suspended between yields, are drained before the loop
        is touched again -- so a test that appends to `self._events` from a
        source on the same context exercises the yield/ordering logic with
        no live KWin involved. What is dropped is only what was there
        before the call, which is `_discard_backlog`'s business.

        The loop and its timeout both run on the context `_host_service`
        hosted the service on (`self._context`), not on the global default
        one. Gio dispatches an exported object's method calls on the
        context that was thread-default when the name was owned, so where a
        caller had pushed its own -- this package pushes one around every
        asynchronous AT-SPI action -- a loop on the default context
        dispatched none of them: a bounded wait returned no events and an
        unbounded one blocked for good. A backend hosting nothing
        (`connect=False`) has no context of its own and uses the default,
        which is where its test-injected events are waited on.
        """
        context = self._subscribe_window_events()
        yield from self._window_event_stream(context, timeout)

    def _subscribe_window_events(self):
        """Start listening: require the capability, and drop the backlog.

        There is no per-call subscription to open here, unlike every other
        backend with WINDOW_EVENTS -- the service is hosted and the script
        loaded at construction, and both outlive any one call. What begins
        a subscription is therefore the point at which the past stops
        counting, which is the line `_discard_backlog` draws.

        Split out for `wait_for_window`, which has to draw that line
        *before* it scans the current windows, and returns the context the
        stream must wait on so that the two cannot disagree about which one
        that is.
        """
        self.require(Capability.WINDOW_EVENTS)
        context = self._context or self._GLib.MainContext.default()
        self._discard_backlog(context)
        return context

    def _window_event_stream(self, context, timeout):
        """A started generator of WindowEvents queued on `context`.

        Primed one step before it is returned, so its `finally` is armed:
        a generator that has never started runs none when it is closed or
        collected, which would leave `self._wake` pointing at a loop that
        is over. The deadline is taken here rather than in
        `_subscribe_window_events`, so `timeout` bounds the waiting and not
        the (immediate) discard.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        loop = self._GLib.MainLoop.new(context, False)

        def stream():
            """Yield one WindowEvent per queued Notify, waiting for more."""
            try:
                yield None  # the priming sentinel, consumed below
                while True:
                    if not self._events:
                        waker = None

                        def on_timeout(*_args):
                            """Stop the loop; one shot, so GLib drops it."""
                            loop.quit()
                            return False

                        if deadline is not None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                return
                            # Attached to the service's own context rather
                            # than added to the default one, for the reason
                            # the docstring gives: a timeout on a context
                            # nothing iterates never fires.
                            waker = self._GLib.timeout_source_new(
                                max(0, int(remaining * 1000))
                            )
                            waker.set_callback(on_timeout)
                            waker.attach(context)
                        self._wake = loop.quit
                        loop.run()
                        self._wake = None
                        if waker is not None:
                            # Safe whether or not it fired: destroying an
                            # already-dispatched one-shot source is a no-op.
                            waker.destroy()
                        if not self._events:
                            return
                    change, window_id, title = self._events.pop(0)
                    window = Window(handle=window_id, backend=self, title=title)
                    yield WindowEvent(change=change, window=window)
            finally:
                self._wake = None

        events = stream()
        next(events)  # start it, so the `finally` above is armed
        return events

    def wait_for_window(self, title, timeout=None):
        """Block until a window whose title matches `title` (regex) appears.

        `GUIBackend._wait_for_window_via_events` is the whole algorithm --
        subscribe before scanning, last existing match first, a stale
        backlog event rechecked against the live list -- shared with the
        GNOME, sway and COSMIC event backends; the hand copy here had
        settled for a recheck that merely skipped when the budget was
        spent while GNOME's capped the call, which is the drift the shared
        template exists to end. What stays this backend's own is in the
        hooks: `_matching_windows`, because there is no `windows()` of its
        own to scan, and `_still_open` with the kdotool handle listing.
        `timeout`, in seconds, bounds the total wait; None blocks
        indefinitely.
        """
        return self._wait_for_window_via_events(title, timeout)

    def _opened_window_events(self, timeout=None):
        """The eager subscription `_wait_for_window_via_events` scans under.

        The backlog line is drawn when the subscription begins -- before
        the template's scan runs -- so a window that opens between the two
        is dropped by neither: too late for the `kdotool search`, and
        inside the stream rather than its discarded backlog.
        """
        return self._window_event_stream(self._subscribe_window_events(), timeout)

    def _matching_windows(self, pattern):
        """The open windows matching `pattern`, via a plain `kdotool search`.

        This backend has no `windows()` of its own to scan, unlike the
        other event backends -- that list belongs to `KdotoolBackend`,
        which reads it with the same `kdotool search .` and puts the active
        window last. The template takes the *last* match, so the same is done
        here, where there is more than one, and a title several windows share
        means the same window as through `Session.find_window`.
        """
        found = [
            Window(handle=handle, backend=self, title=title)
            for handle, title in self._existing_windows()
            if pattern.search(title)
        ]
        return kdotool_active_last(found, self._runner, lambda window: window.handle)

    def _still_open(self, window, deadline=None):
        """Whether kdotool still lists `window`, asked by handle.

        The same check `SwayBackend` and `GnomeShellBackend` apply, and
        for the same reason: an event can describe a window that has
        already gone. A dialog that takes a matching title and then
        closes during the kdotool scan is omitted by that scan and then
        handed back by the stream, which still has its `title`
        notification queued ahead of its `close` -- and `geometry()` on
        what was returned raises. Asked against the same listing the
        caller's own next call resolves against, so a True here is a
        window that can be acted on.

        Handles only, not `_existing_windows`: the titles are compared
        against nothing here, and reading them costs one `kdotool
        getwindowname` *per open window*, where this needs one process in
        total.

        Skipped once the caller's budget is spent, as
        `GnomeShellBackend._still_open` skips its own, and capped at what is
        left of it before that: `_SUBPROCESS_TIMEOUT` (five seconds) would
        overrun the timeout this wait documents, all the more since a kdotool
        that loses its answer is asked again until time runs out. Unverified
        is not "gone" -- the event said the window was there -- so it is taken
        at its word rather than discarded on the way out.

        **A scan that did not run is unverified too**, which is why
        `_handles` answers None for one rather than an empty list. The
        budget skip above was not enough on its own: with any budget left,
        a kdotool that timed out or failed to spawn returned no output,
        the empty list that parsed out of it listed the window nowhere,
        and the match was discarded on exactly the reading this docstring
        rules out -- the one case where "gone" is the answer a caller
        cannot recover from, because the window really was there.
        """
        timeout = _SUBPROCESS_TIMEOUT
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                return True
        handles = self._handles(timeout)
        if handles is None:
            return True
        return window.handle in handles

    def _handles(self, timeout=_SUBPROCESS_TIMEOUT):
        """Every window handle kdotool sees, in its own order, or None.

        None for a scan that did not run -- see `_run_kdotool` -- which is
        a different answer from the empty list a desktop with no windows
        gives, and `_still_open` turns on the difference.
        """
        listing = self._runner(["kdotool", "search", "."], timeout=timeout)
        if listing is None:
            return None
        return [
            handle
            for handle in (line.strip() for line in listing.splitlines())
            if handle
        ]

    def _existing_windows(self):
        """(handle, title) for every window kdotool currently sees.

        A failed scan is the empty listing here, where `_still_open` keeps
        the distinction: this feeds a *match* on titles, and a window no
        scan returned is one no title can be compared against -- the same
        answer either way. A `getwindowname` that did not run leaves the
        title empty rather than None, which is the type the pairing has
        always carried.
        """
        return [
            (handle, self._runner(["kdotool", "getwindowname", handle]) or "")
            for handle in (self._handles() or [])
        ]

    def close(self):
        """Unload the script and release the D-Bus service."""
        if self._scripting is not None:
            self._scripting.close()
            self._scripting = None
        if self._connection is not None and self._registration_id is not None:
            with contextlib.suppress(Exception):
                self._connection.unregister_object(self._registration_id)
            self._registration_id = None
        if self._own_name_id is not None:
            with contextlib.suppress(Exception):
                self._Gio.bus_unown_name(self._own_name_id)
            self._own_name_id = None


class _Closer:
    """Wraps a zero-argument cleanup callable as a `.close()`-able object."""

    def __init__(self, on_close):
        """Remember the callable to run on close."""
        self._on_close = on_close

    def close(self):
        """Run the wrapped cleanup callable."""
        self._on_close()
