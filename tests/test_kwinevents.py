"""KWinEventsBackend: the generator/queue logic, without a real KWin.

Constructed with connect=False throughout -- no D-Bus service is hosted
and no KWin script is loaded, leaving self._events as a plain list a test
appends to directly, standing in for what _handle_method_call would have
done on a real Notify call. That is deliberately the whole surface these
tests exercise: window_events()/wait_for_window()'s own logic, not
whether Gio can actually host a service or KWin can actually load a
script -- those are what scripts/validate-kwin-events.sh and
examples/_kwin_events_validate.py check against a real desktop.
"""

import subprocess
import time
import unittest
from unittest import mock

try:
    from pyguitest.backends.kwinevents import KWinEventsBackend, available
except ImportError:
    available = None  # type: ignore[assignment]

from pyguitest.capabilities import Capability
from pyguitest.errors import CapabilityUnsupported


def _skip_without_pygobject(test):
    if available is None or not available():
        raise unittest.SkipTest("PyGObject is not installed")
    return test


class Recorder:
    """Records every argv a fake kdotool runner is asked to run.

    A mapped value may be a list, in which case successive calls take the
    next entry and the last one stays -- the same idiom `FakeSway.trees`
    uses in test_windows.py, and for the same reason: two reads of the
    window list can legitimately answer differently, because a window
    opened or closed between them. That is exactly the sequence
    `wait_for_window` has to survive -- a scan that misses a window and a
    live check that then confirms it.
    """

    def __init__(self, outputs=None):
        self.calls = []
        self.timeouts = []
        self.outputs = dict(outputs or {})

    def __call__(self, argv, timeout=None):
        self.calls.append(argv)
        self.timeouts.append(timeout)
        answer = self.outputs.get(tuple(argv), "")
        if isinstance(answer, list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer


class TestKWinEventsBackend(unittest.TestCase):
    def setUp(self):
        _skip_without_pygobject(self)

    def _backend(self, runner=None):
        return KWinEventsBackend(runner=runner, connect=False)

    def _glib(self):
        """The real GLib: these waits are about contexts and sources."""
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import GLib

        return GLib

    def _deliver(self, gui, *events, delay=20):
        """Make `events` arrive once `window_events()` is already waiting.

        A real Notify reaches `_handle_method_call` as a method call queued
        on the service's own context; a timeout source on that same context
        is as close as a test without a live KWin gets. `delay` is what
        keeps it out of the backlog `window_events` discards at entry --
        a source already ready when the call starts is precisely what that
        discard is for, which `_queue_stale` below relies on.
        """
        GLib = self._glib()
        context = gui._context or GLib.MainContext.default()
        source = GLib.timeout_source_new(delay)

        def deliver(*_args):
            """What `_handle_method_call` does when a Notify lands."""
            gui._events.extend(events)
            if gui._wake is not None:
                gui._wake()
            return False

        source.set_callback(deliver)
        source.attach(context)
        self.addCleanup(source.destroy)
        return source

    def _queue_stale(self, gui, *events):
        """Queue a Notify that is already pending when the call starts."""
        source = self._deliver(gui, *events, delay=0)
        time.sleep(0.02)  # a 0ms source: ready, and waiting to be dispatched
        return source

    def test_name(self):
        self.assertEqual(self._backend().name, "kwinevents")

    def test_capabilities_is_window_events_only(self):
        gui = self._backend()
        self.assertEqual(set(gui.capabilities), {Capability.WINDOW_EVENTS})

    def test_close_does_not_raise_with_nothing_connected(self):
        gui = self._backend()
        gui.close()  # must not raise, even though connect=False touched no D-Bus

    def test_a_failing_script_load_releases_what_hosting_already_claimed(self):
        # The one construction ordering that leaks: _host_service() has
        # already owned the bus name and exported the object when the script
        # load fails, which the factory's own docstring names as a real
        # reason construction raises. No caller is ever handed the object, so
        # nothing can call close() -- the name stayed owned for the life of
        # the process, and because it was claimed without DO_NOT_QUEUE a
        # later connect() queued behind it and then blamed "another
        # instance", which was this same process.
        from pyguitest.errors import BackendUnavailable

        claimed = {}

        def fake_host(backend):
            backend._Gio = mock.Mock()
            backend._own_name_id = 7
            backend._registration_id = 3
            backend._connection = mock.Mock()
            claimed["gio"] = backend._Gio
            claimed["connection"] = backend._connection

        def failing_script(backend):
            raise BackendUnavailable("KWin would not load the script")

        with (
            mock.patch.object(KWinEventsBackend, "_host_service", fake_host),
            mock.patch.object(
                KWinEventsBackend, "_load_and_run_script", failing_script
            ),
            self.assertRaises(BackendUnavailable),
        ):
            KWinEventsBackend()
        claimed["gio"].bus_unown_name.assert_called_once_with(7)
        claimed["connection"].unregister_object.assert_called_once_with(3)

    def test_the_backlog_boundary_keeps_what_arrived_behind_the_marker(self):
        """From PR #91 review: the clear() dropped events from the sweep.

        Dispatching the queued backlog and then clearing the list threw away
        anything that arrived *during* the dispatch -- a window opening in
        that window of time lost its notification under a stream that looked
        healthy. The marker is an ordered boundary: what is queued ahead of
        this backend's own self-call is the past, what follows it is this
        subscription's.
        """
        gui = self._backend()
        gui._events.extend([("new", "1", "Old"), ("close", "1", "Old")])

        class Connection:
            """A bus that delivers the self-call, and one event behind it."""

            def call(self, *args, **kwargs):
                gui._boundary = len(gui._events)
                gui._events.append(("new", "9", "Opened during the sweep"))

        gui._connection = Connection()
        gui._discard_backlog(self._glib().MainContext.default())
        self.assertEqual(gui._events, [("new", "9", "Opened during the sweep")])
        self.assertIsNone(gui._boundary, "the boundary must not persist")

    def test_with_no_marker_the_whole_backlog_is_still_dropped(self):
        # The fallback, which is what this did before: a connection that
        # cannot carry the self-call must not leave a replayed backlog.
        gui = self._backend()  # connect=False: no connection at all
        gui._events.append(("new", "1", "Old"))
        gui._discard_backlog(self._glib().MainContext.default())
        self.assertEqual(gui._events, [])

    def test_the_marker_notify_is_recorded_as_a_boundary_not_an_event(self):
        # The handler's own branch, with the two objects Gio hands it.
        from pyguitest.backends import kwinevents

        class Params:
            def __init__(self, values):
                self._values = values

            def unpack(self):
                return self._values

        class Invocation:
            def return_value(self, _value):
                pass

        gui = self._backend()
        gui._events.append(("new", "1", "Old"))
        token = str(gui._sweep_token)
        gui._handle_method_call(
            None,
            None,
            None,
            None,
            "Notify",
            Params((kwinevents._MARKER, token, "")),
            Invocation(),
        )
        self.assertEqual(gui._boundary, 1)
        self.assertEqual(gui._events, [("new", "1", "Old")], "marker queued as event")

    def test_a_marker_from_an_expired_sweep_is_ignored(self):
        """From the second review: a late marker is not this sweep's boundary.

        A starved context can deliver a marker after its own sweep has given
        up. With nothing to tell them apart the next sweep accepted it and
        sliced the queue at a point that predates it, dropping the events
        that had arrived since. The id carries the sweep it was sent for.
        """
        from pyguitest.backends import kwinevents

        class Params:
            def __init__(self, values):
                self._values = values

            def unpack(self):
                return self._values

        class Invocation:
            def return_value(self, _value):
                pass

        gui = self._backend()
        gui._events.append(("new", "1", "Old"))
        stale = str(gui._sweep_token - 1)
        gui._handle_method_call(
            None,
            None,
            None,
            None,
            "Notify",
            Params((kwinevents._MARKER, stale, "")),
            Invocation(),
        )
        self.assertIsNone(gui._boundary, "a stale marker set a boundary")
        self.assertEqual(gui._events, [("new", "1", "Old")])

    def _ownership_harness(self, gui, verdicts, pushed=True):
        """Drive the real `_host_service` with a faked `bus_own_name`.

        Gio's real ordering, one callback per main-context iteration:
        `bus_acquired` first, as soon as the connection is up, and only
        afterwards the outcome of `RequestName` -- `name_acquired`, or
        `name_lost` for a name another connection holds. `verdicts` is what
        follows `bus_acquired`, so an empty list models an answer that has
        not come yet.

        Two things about the context are modelled rather than mocked away,
        because the wait's correctness is entirely about them:

        - `iteration(True)` **blocks**. With no callback left to dispatch
          and no source attached that could wake it, the fake raises
          instead of returning, since a real one would sit there for as
          long as the bus stayed quiet -- past any deadline a clock read
          between iterations could enforce. A timeout source attached to
          this same context is what the wait is bounded by, and the fake
          fires it exactly where GLib would: once nothing else is ready.
        - Gio delivers the callbacks on the **thread-default** context.
          `pushed` puts the working context there and leaves a different
          one as the global default, which raises if it is iterated -- so
          polling the wrong one fails the test rather than quietly timing
          out. `pushed=False` is the ordinary case, no context pushed at
          all, where `get_thread_default` answers None.

        Returns the list of timeout sources `_host_service` created, so a
        test can read the deadline it asked GLib for.
        """
        pending = []
        attached = []
        sources = []

        def bus_own_name(_bus, _name, _flags, on_bus, on_name, on_lost):
            connection = mock.Mock()
            connection.register_object.return_value = 3
            pending.append(lambda: on_bus(connection, _name))
            for verdict in verdicts:
                handler = on_name if verdict else on_lost
                pending.append(lambda handler=handler: handler(connection, _name))
            return 7

        class Context:
            """GLib's main context, as the ownership wait uses it."""

            def __init__(self, iterable=True):
                self.iterable = iterable
                self.iterations = 0

            def iteration(self, _may_block):
                assert self.iterable, (
                    "iterated a context Gio delivered nothing on: the "
                    "callbacks arrive on the thread-default one"
                )
                self.iterations += 1
                if pending:
                    pending.pop(0)()
                    return True
                if attached:
                    # Nothing else is ready, which is where a real
                    # iteration would block -- and where the attached
                    # deadline is the source that becomes ready.
                    attached[0]()
                    return True
                raise AssertionError(
                    "a blocking iteration with nothing attached that can wake "
                    "it: the wait would outlast its own deadline"
                )

        class Source:
            """A GLib timeout source, from `set_callback` to `destroy`."""

            def __init__(self, interval):
                self.interval = interval
                self.callback = None
                self.context = None
                self.destroyed = False

            def set_callback(self, callback):
                self.callback = callback

            def attach(self, context):
                self.context = context
                attached.append(self.callback)

            def destroy(self):
                self.destroyed = True
                if self.callback in attached:
                    attached.remove(self.callback)

        def timeout_source_new(interval):
            sources.append(Source(interval))
            return sources[-1]

        working = Context()
        other = Context(iterable=False)
        gui._Gio = mock.Mock()
        gui._Gio.DBusNodeInfo.new_for_xml.return_value.interfaces = [mock.Mock()]
        gui._Gio.bus_own_name.side_effect = bus_own_name
        gui._GLib = mock.Mock()
        gui._GLib.timeout_source_new.side_effect = timeout_source_new
        gui._GLib.MainContext.get_thread_default.return_value = (
            working if pushed else None
        )
        gui._GLib.MainContext.default.return_value = other if pushed else working
        return sources

    def test_hosting_waits_for_the_name_not_the_bus(self):
        # `bus_acquired` fires before `RequestName` is even sent, so it says
        # nothing about ownership; a name another session already holds is
        # answered `name_lost` an iteration later. Returning on the first
        # callback let a second process come up believing it owned the name
        # -- and sweep the live session's KWin script out from under it.
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        self._ownership_harness(gui, verdicts=[False])
        with self.assertRaises(BackendUnavailable) as refusal:
            gui._host_service()
        self.assertIn("another instance", str(refusal.exception))
        # The object was still exported on the connection first in hand;
        # close() is what releases it, as the constructor's cleanup does.
        self.assertEqual(gui._registration_id, 3)

    def test_hosting_returns_once_the_name_is_acquired(self):
        gui = self._backend()
        self._ownership_harness(gui, verdicts=[True])
        gui._host_service()
        self.assertEqual(gui._own_name_id, 7)
        self.assertEqual(gui._registration_id, 3)

    def test_hosting_does_not_take_a_pending_answer_for_ownership(self):
        # No verdict at all within the wait: not owned, not "probably ours".
        # The wait ends on the deadline source GLib fires, not on a clock
        # read between iterations -- the harness refuses an iteration that
        # nothing could wake, which is what the real one would block on.
        from pyguitest.backends import kwinevents
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        sources = self._ownership_harness(gui, verdicts=[])
        with self.assertRaises(BackendUnavailable) as refusal:
            gui._host_service()
        # And it says which of the two failures this was: a bus that said
        # nothing is not a name somebody else holds, and only one of those
        # is worth hunting for another session over.
        self.assertIn("did not answer", str(refusal.exception))
        (deadline,) = sources
        self.assertEqual(deadline.interval, int(kwinevents._OWN_NAME_TIMEOUT * 1000))
        self.assertIs(
            deadline.context,
            gui._GLib.MainContext.get_thread_default.return_value,
            "the deadline has to wake the context the callbacks arrive on",
        )

    def test_hosting_waits_on_the_default_context_with_none_pushed(self):
        # The ordinary case: nothing has pushed a thread-default context,
        # `get_thread_default` answers None, and Gio delivers on the global
        # default one -- which is then what the wait and its deadline use.
        gui = self._backend()
        sources = self._ownership_harness(gui, verdicts=[True], pushed=False)
        gui._host_service()
        self.assertEqual(gui._own_name_id, 7)
        self.assertIs(sources[0].context, gui._GLib.MainContext.default.return_value)
        self.assertTrue(
            sources[0].destroyed, "the deadline outlived the wait it was bounding"
        )

    def _script_harness(
        self,
        gui,
        fail_on,
        copies=0,
        unloadable=True,
        mute_after=None,
        refusal="GDBus.Error:org.freedesktop.DBus.Error.UnknownMethod: no such method",
        named_load=True,
        refuse_load=False,
        path_copies=0,
        hello=True,
    ):
        """Drive the real `_load_and_run_script` with faked D-Bus.

        The test above replaces the whole helper, so it cannot see what
        happens *inside* it -- which is where the script gets loaded. This
        one lets `loadScript` succeed and fails a later step, which is the
        ordering that used to leave a script resident in KWin.

        `copies` is how many copies of the script KWin already holds under
        the plugin name -- what killed sessions leave behind. KWin's own
        `unloadScript` removes *one* of them per call and `isScriptLoaded`
        answers whether any is left, which is what the sweep is written
        against. `unloadable=False` is a KWin whose removals do not take,
        the case the sweep has to refuse rather than load on top of.
        `mute_after` is a KWin that answers `isScriptLoaded` that many
        times and then stops -- the case where clearance is never
        established rather than denied. `refusal` is the text a refused
        call comes back with, which is how a method that is *not there*
        is told from one that timed out: an `UnknownMethod` by default,
        since that is the older-KWin case the fallback exists for.
        `named_load=False` is a KWin with no two-argument `loadScript`, so
        the caller has to name the script by its path instead.
        `refuse_load=True` is KWin's duplicate check answering `-1`.
        `path_copies` is how many copies are resident under the *path*
        name, which is what a version of this package that named scripts by
        their path would have left behind. `hello` is whether the script's
        JavaScript actually runs: a real one calls `Notify("hello", ...)`
        as its last statement, so the fake makes that call -- through the
        real `_handle_method_call`, since recognizing it is the behaviour
        under test -- when `run` is issued. `hello=False` is a script KWin
        loaded and ran and whose JavaScript then failed, which is the
        silent-events case `_await_liveness` exists to catch.

        Every call's `timeout_msec` is recorded alongside the method, so a
        test can see that the sweep bounded its own calls rather than
        taking the proxy's default.
        """
        methods = []
        timeouts = []
        names = []
        kwin = mock.Mock()
        resident = {"name": copies, "path": path_copies}
        asked = [0]

        def call_sync(
            method, params=None, _flags=None, timeout_ms=-1, _cancellable=None
        ):
            methods.append(method)
            timeouts.append(timeout_ms)
            # `params` is what the fake `Variant` below produced: the
            # signature and the values, so the fake can see whether the
            # caller asked for the two-argument `loadScript` and what name
            # it is addressing a script by.
            signature, values = params if isinstance(params, tuple) else ("()", ())
            names.append(values[-1] if values else None)
            # The refusal is checked first, so `fail_on="loadScript"` really
            # fails the load rather than being answered by the branch below.
            if method == fail_on:
                raise RuntimeError(f"KWin refused {method}: {refusal}")
            if method == "run" and hello:
                # What a script whose JavaScript reaches its last line
                # does: one Notify announcing that it started.
                from pyguitest.backends import kwinevents

                params = mock.Mock()
                params.unpack.return_value = (kwinevents._HELLO, "", "")
                gui._handle_method_call(
                    None,
                    None,
                    kwinevents._OBJECT_PATH,
                    kwinevents._INTERFACE,
                    "Notify",
                    params,
                    mock.Mock(),
                )
            if method == "isScriptLoaded":
                asked[0] += 1
                if mute_after is not None and asked[0] > mute_after:
                    raise RuntimeError(
                        "GDBus.Error:org.freedesktop.DBus.Error.NoReply: "
                        "Message recipient disconnected before a reply arrived"
                    )
            if method == "loadScript":
                if refuse_load:
                    # KWin's duplicate check: the name is already taken.
                    variant = mock.Mock()
                    variant.unpack.return_value = (-1,)
                    return variant
                if signature == "(ss)" and not named_load:
                    # An older KWin: no two-argument form to call, so the
                    # caller has to fall back to naming it by its path.
                    raise RuntimeError(
                        "GDBus.Error:org.freedesktop.DBus.Error.UnknownMethod: "
                        "No such method 'loadScript' with signature '(ss)'"
                    )
                variant = mock.Mock()
                variant.unpack.return_value = (42,)
                return variant
            which = "path" if values and str(values[0]).endswith(".js") else "name"
            if method == "isScriptLoaded":
                return self._variant_answer(bool(resident[which]))
            if method == "unloadScript":
                removed = bool(resident[which]) and unloadable
                if removed:
                    resident[which] -= 1
                return self._variant_answer(removed)
            return mock.Mock()

        kwin.call_sync.side_effect = call_sync
        script = mock.Mock()
        script.call_sync.side_effect = call_sync

        gio = mock.Mock()
        if fail_on == "__proxy__":
            gio.DBusProxy.new_for_bus_sync.side_effect = [
                kwin,
                RuntimeError("no object at that path"),
            ]
        else:
            gio.DBusProxy.new_for_bus_sync.side_effect = [kwin, script]
        gui._Gio = gio
        gui._GLib = mock.Mock()
        gui._GLib.Variant.side_effect = lambda signature, values: (signature, values)
        self.sweep_timeouts = timeouts
        self.sweep_names = names
        return methods

    @staticmethod
    def _variant_answer(value):
        """A `GLib.Variant` reply, as far as this backend unpacks one."""
        variant = mock.Mock()
        variant.unpack.return_value = (value,)
        return variant

    @staticmethod
    def _after_the_load(methods):
        """The calls made once `loadScript` had been issued.

        The sweep before the load is an `unloadScript` too, so "an unload
        happened" is no longer evidence of a rollback; what the rollback
        tests need is an unload *after* the load.
        """
        return methods[methods.index("loadScript") + 1 :]

    def test_a_script_whose_proxy_cannot_be_built_is_unloaded_again(self):
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on="__proxy__")
        with self.assertRaises(BackendUnavailable):
            gui._load_and_run_script()
        self.assertIn(
            "unloadScript",
            self._after_the_load(methods),
            "the script was left loaded in KWin with nothing holding a handle",
        )

    def test_a_script_that_loads_but_will_not_run_is_unloaded_again(self):
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on="run")
        with self.assertRaises(BackendUnavailable):
            gui._load_and_run_script()
        self.assertIn("unloadScript", self._after_the_load(methods))

    def test_a_load_that_itself_fails_is_unloaded_too(self):
        """A load that raised here may still have taken in KWin.

        KWin registers the script before it replies with the id
        (`scripts.append(script); return id;`), so a reply that timed out
        or a connection that dropped mid-call leaves the script resident
        with this side believing nothing was loaded. This used to assert
        the opposite -- "nothing was loaded, so an unload would be a second
        false step" -- which is wrong on both counts: it may have been, and
        `unloadScript` on a plugin name nothing is loaded under returns
        False and does nothing. So the rollback runs unconditionally.
        """
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on="loadScript")
        with self.assertRaises(BackendUnavailable):
            gui._load_and_run_script()
        self.assertIn("unloadScript", self._after_the_load(methods))

    def test_a_predecessors_copy_is_swept_before_loading(self):
        """A session killed outright never unloads its script; the next one does.

        The closer runs only on `close()`, so a `SIGKILL`ed session leaves
        its copy in KWin, and KWin's own duplicate check does not catch the
        reload -- it compares the plugin name *as passed* (null, through the
        one-argument `loadScript`), which no registered script carries. Two
        copies then call `Notify` for every window event. The unload by
        plugin name before the load clears a predecessor's copy; the bus
        name owned before this runs is what guarantees the copy it clears
        is not a live session's.

        With nothing resident the sweep costs one `isScriptLoaded` and no
        unload at all, which is the ordinary startup.
        """
        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, copies=1)
        gui._load_and_run_script()
        self.assertEqual(
            methods,
            [
                "isScriptLoaded",
                "unloadScript",
                "isScriptLoaded",
                "isScriptLoaded",
                "loadScript",
                "run",
            ],
        )

    def test_a_clean_kwin_is_asked_once_and_not_unloaded(self):
        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None)
        gui._load_and_run_script()
        # Two questions, not one: the constant plugin name this load uses,
        # and the path a version that named scripts by their path would
        # have left a copy under.
        self.assertEqual(
            methods, ["isScriptLoaded", "isScriptLoaded", "loadScript", "run"]
        )

    def test_every_resident_copy_is_swept_not_only_the_first(self):
        """Two killed sessions leave two copies; one unload removes one.

        KWin's `unloadScript` takes the first script matching the name and
        deletes that one (`scripting.cpp`, `findScript` then a single
        `deleteLater`), so a single sweep left a survivor -- and the new
        script went on top of it, which is the duplicate-event bug the
        sweep was added to prevent, reintroduced for anyone whose session
        had died twice.
        """
        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, copies=2)
        gui._load_and_run_script()
        self.assertEqual(methods.count("unloadScript"), 2)
        self.assertEqual(methods[-2:], ["loadScript", "run"])

    def test_a_copy_that_will_not_unload_refuses_rather_than_adding_another(self):
        """The sweep's own failure is not a reason to load anyway.

        A KWin whose removals do not take leaves a producer this session
        cannot silence, and loading on top of it would double every event
        -- silently, since both copies answer on the same bus name. The
        refusal names what is in the way instead.
        """
        from pyguitest.backends import kwinevents
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, copies=1, unloadable=False)
        with (
            mock.patch.object(kwinevents, "_SWEEP_TIMEOUT", 0.05),
            mock.patch.object(kwinevents, "_SWEEP_POLL", 0.01),
            self.assertRaises(BackendUnavailable) as refusal,
        ):
            gui._load_and_run_script()
        self.assertIn("still loaded", str(refusal.exception))
        self.assertNotIn("loadScript", methods)

    def test_a_recheck_that_goes_unanswered_refuses_rather_than_loading(self):
        """A "cannot say" after a copy was seen is not "nothing left".

        The first question is answered -- a copy is resident -- and the
        recheck after the unload is not: KWin stopped answering. A sweep
        that read that as clearance loaded another producer on top of
        whatever is still there, which is the duplication it exists to
        prevent. A query that was never answerable at all keeps its own
        fallback (the test below).
        """
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, copies=1, mute_after=1)
        with self.assertRaises(BackendUnavailable) as refusal:
            gui._load_and_run_script()
        self.assertIn("may still be loaded", str(refusal.exception))
        self.assertNotIn("loadScript", methods)

    def test_the_sweep_bounds_its_own_dbus_calls(self):
        """Every sweep call carries the sweep's budget, not the proxy's.

        `-1` is the proxy default, around 25 seconds: a KWin whose
        scripting has wedged would hold construction for that on the first
        question alone, however short `_SWEEP_TIMEOUT` is. The deadline is
        taken before the first call, so each call gets what is left of it.
        """
        from pyguitest.backends import kwinevents

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, copies=1)
        gui._load_and_run_script()
        budget = int(kwinevents._SWEEP_TIMEOUT * 1000)
        swept = [
            timeout
            for method, timeout in zip(methods, self.sweep_timeouts, strict=True)
            if method in ("isScriptLoaded", "unloadScript")
            and methods.index(method) < methods.index("loadScript")
        ]
        self.assertTrue(swept, "no sweep calls were made")
        for timeout in swept:
            self.assertLessEqual(timeout, budget)
            self.assertGreaterEqual(timeout, kwinevents._SWEEP_MIN_CALL_MS)

    def test_the_two_refusals_are_told_apart_by_what_gio_really_says(self):
        """Pinned to the text Gio produces, measured on a real session bus.

        A method a service does not have comes back as
        `g-dbus-error-quark: GDBus.Error:org.freedesktop.DBus.Error.UnknownMethod`,
        and a call that ran out of time as `g-io-error-quark: Timeout was
        reached` -- neither of which carries a code this module could read
        without importing GLib, which is the one dependency it may not
        have. So the name is matched in the message, and these are the
        messages.
        """
        from pyguitest.backends import kwinevents

        missing = (
            "Error: g-dbus-error-quark: GDBus.Error:"
            "org.freedesktop.DBus.Error.UnknownMethod: Invalid method call (19)"
        )
        self.assertTrue(kwinevents._is_missing_method(RuntimeError(missing)))
        for other in (
            "Error: g-io-error-quark: Timeout was reached (24)",
            "GDBus.Error:org.freedesktop.DBus.Error.NoReply: no reply",
            "GDBus.Error:org.freedesktop.DBus.Error.AccessDenied: refused",
        ):
            self.assertFalse(kwinevents._is_missing_method(RuntimeError(other)), other)

    def test_the_script_is_named_by_a_constant_not_by_its_path(self):
        """The name KWin addresses the script by cannot be the directory.

        Measured on Plasma 6: with `loadScript(path, pluginName)` the
        script answers `isScriptLoaded` under the *name* and not under the
        path -- so two installs of this package register one name between
        them, and a sweep of it reaches a copy whichever directory it came
        from. Named by the path instead, three probe trees of one afternoon
        each left their own copy and every window event arrived twice.
        """
        from pyguitest.backends import kwinevents

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, copies=1)
        gui._load_and_run_script().close()
        used = {
            name
            for method, name in zip(methods, self.sweep_names, strict=True)
            if method == "loadScript"
        }
        self.assertEqual(used, {kwinevents._PLUGIN_NAME})
        # And the unloads name the same thing -- the sweep of this
        # install's own path aside, which is the upgrade case below.
        unloaded = [
            name
            for method, name in zip(methods, self.sweep_names, strict=True)
            if method == "unloadScript"
        ]
        self.assertIn(kwinevents._PLUGIN_NAME, unloaded)

    def test_a_copy_left_under_the_old_path_name_is_swept_too(self):
        """The upgrade case: a predecessor that named scripts by their path.

        Such a copy is invisible to a sweep of the constant name, so the
        path is swept as well -- this install's own path, which is what
        that predecessor would have used.
        """
        from pyguitest.backends import kwinevents

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, path_copies=1, copies=1)
        gui._load_and_run_script()
        asked = {
            name
            for method, name in zip(methods, self.sweep_names, strict=True)
            if method in ("isScriptLoaded", "unloadScript")
        }
        # Both names, which is the point: the constant this load uses and
        # the path a predecessor would have used. Either alone leaves a
        # producer behind -- the constant misses the old copy, the path
        # misses every copy from here on.
        self.assertIn(kwinevents._PLUGIN_NAME, asked)
        self.assertTrue(
            any(str(name).endswith("_kwin_window_events.js") for name in asked),
            asked,
        )
        self.assertIn("loadScript", methods)

    def test_a_load_kwin_refuses_is_a_refusal_not_a_script_id(self):
        """`-1` is KWin's duplicate check, not a script to address.

        Measured: a second `loadScript` under a name already loaded answers
        `-1`. Taken as an id, the proxy below would be built for
        `/Scripting/Script-1` -- a path nothing sits at -- and the failure
        would surface as "could not load/run" about the wrong thing.
        """
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, refuse_load=True)
        with self.assertRaises(BackendUnavailable) as refusal:
            gui._load_and_run_script()
        self.assertIn("already taken", str(refusal.exception))
        self.assertNotIn("run", methods)

    def test_a_kwin_without_the_two_argument_load_falls_back_to_the_path(self):
        """An older KWin keeps working, with the behaviour it always had.

        No two-argument `loadScript` to call, so the script is named by its
        path -- and the unloads have to name the same thing, or the closer
        would leave it resident.
        """
        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, named_load=False)
        gui._load_and_run_script().close()
        self.assertEqual(methods[-1], "unloadScript")
        self.assertTrue(
            str(self.sweep_names[-1]).endswith("_kwin_window_events.js"),
            self.sweep_names[-1],
        )

    def test_a_query_that_times_out_is_not_read_as_a_missing_method(self):
        """A timeout is an open question, not a desktop that cannot answer.

        The two came back the same way -- a failed call -- and the sweep
        read either as "nothing can be checked here", so it fell straight
        through to the single unload and loaded another producer. Since the
        sweep now bounds its own calls, a timeout is the likelier of the
        two. `UnknownMethod` keeps the fallback (the test below); a
        `NoReply` is retried for the budget and then refuses.
        """
        from pyguitest.backends import kwinevents
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(
            gui,
            fail_on="isScriptLoaded",
            copies=1,
            refusal=(
                "GDBus.Error:org.freedesktop.DBus.Error.NoReply: "
                "Message did not receive a reply"
            ),
        )
        with (
            mock.patch.object(kwinevents, "_SWEEP_TIMEOUT", 0.05),
            mock.patch.object(kwinevents, "_SWEEP_POLL", 0.01),
            self.assertRaises(BackendUnavailable) as refusal,
        ):
            gui._load_and_run_script()
        self.assertIn("did not answer", str(refusal.exception))
        self.assertNotIn("loadScript", methods)

    def test_a_kwin_that_will_not_say_gets_the_single_best_effort_unload(self):
        """`isScriptLoaded` missing is not a reason to refuse a session.

        An older KWin, or one that answers the call with an error: the
        sweep cannot be checked, so it falls back to exactly what it did
        before the loop existed -- one unload, then the load.
        """
        gui = self._backend()
        methods = self._script_harness(gui, fail_on="isScriptLoaded")
        gui._load_and_run_script()
        # One best-effort unload per name swept -- the constant and the
        # path -- since neither can be checked on such a KWin.
        self.assertEqual(
            methods,
            [
                "isScriptLoaded",
                "unloadScript",
                "isScriptLoaded",
                "unloadScript",
                "loadScript",
                "run",
            ],
        )

    def test_closing_unloads_the_script_it_ran(self):
        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None)
        gui._load_and_run_script().close()
        self.assertEqual(methods[-2:], ["run", "unloadScript"])

    def test_window_events_runs_on_the_context_the_service_was_hosted_on(self):
        """A Notify arrives on the context the name was owned on, not the default.

        Gio dispatches an exported object's calls on whatever context was
        thread-default when `bus_own_name` was called, so a `window_events`
        loop running on the *global default* context dispatched none of
        them where a caller had pushed its own -- a bounded call returned
        no events and an unbounded one blocked for good. Modelled with a
        real source on a real private context: it can only run if the loop
        is iterating that context.
        """
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import GLib

        gui = self._backend()
        context = GLib.MainContext.new()
        gui._context = context
        # 50ms rather than 10: a source that is already ready when
        # `window_events` starts is part of the backlog it discards (see
        # TestWindowEventsBacklog), and this test is about one that arrives
        # after the call, not before it.
        self._deliver(gui, ("new", "{uuid-ctx}", "Hosted"), delay=50)
        events = list(gui.window_events(timeout=2.0))
        self.assertEqual([e.change for e in events], ["new"])
        self.assertEqual(events[0].window.title, "Hosted")

    def test_window_events_drains_the_events_it_is_given_in_order(self):
        # Delivered after the call rather than appended before it: a queue
        # that was already there when `window_events` started is the stale
        # backlog it now discards, which TestWindowEventsBacklog covers.
        gui = self._backend()
        self._deliver(
            gui,
            ("new", "{uuid-1}", "First"),
            ("title", "{uuid-1}", "First, renamed"),
            ("close", "{uuid-1}", "First, renamed"),
        )
        events = list(gui.window_events(timeout=2.0))
        self.assertEqual([e.change for e in events], ["new", "title", "close"])
        self.assertEqual(events[0].window.handle, "{uuid-1}")
        self.assertEqual(events[0].window.title, "First")
        self.assertEqual(events[1].window.title, "First, renamed")

    def test_window_events_yielded_window_names_this_backend(self):
        gui = self._backend()
        self._deliver(gui, ("new", "{uuid-1}", "Title"))
        (event,) = list(gui.window_events(timeout=2.0))
        self.assertIs(event.window.backend, gui)

    def test_window_events_times_out_with_nothing_queued(self):
        gui = self._backend()
        events = list(gui.window_events(timeout=0.05))
        self.assertEqual(events, [])

    def test_window_events_requires_the_capability(self):
        gui = self._backend()
        gui.require = mock.Mock(
            side_effect=CapabilityUnsupported(Capability.WINDOW_EVENTS, gui.name)
        )
        with self.assertRaises(CapabilityUnsupported):
            next(gui.window_events(timeout=0))

    def test_wait_for_window_finds_an_existing_window_first(self):
        runner = Recorder(
            outputs={
                ("kdotool", "search", "."): "{uuid-1}\n{uuid-2}\n",
                ("kdotool", "getwindowname", "{uuid-1}"): "Calculator",
                ("kdotool", "getwindowname", "{uuid-2}"): "gedit",
            }
        )
        gui = self._backend(runner=runner)
        window = gui.wait_for_window("gedit", timeout=1)
        self.assertIsNotNone(window)
        self.assertEqual(window.handle, "{uuid-2}")
        self.assertEqual(window.title, "gedit")
        # Never touched window_events()'s wait path -- an existing match
        # returns immediately without needing any queued/incoming event.
        self.assertEqual(gui._events, [])

    def test_a_one_argument_injected_runner_still_serves_the_scan(self):
        # The injected-runner seam predates the native runner's `timeout=`:
        # a runner taking only argv raised "unexpected keyword argument
        # 'timeout'" out of `_existing_windows`, failing `wait_for_window`
        # before it could return a match already on screen. Adapted at
        # construction instead -- see `_accepting_timeout`.
        answers = {
            ("kdotool", "search", "."): "{uuid-1}\n",
            ("kdotool", "getwindowname", "{uuid-1}"): "gedit",
        }

        def runner(argv):
            return answers[tuple(argv)]

        gui = self._backend(runner=runner)
        window = gui.wait_for_window("gedit", timeout=1)
        self.assertIsNotNone(window)
        self.assertEqual(window.title, "gedit")

    def test_wait_for_window_takes_the_last_of_several_same_titled_windows(self):
        # Session.find_window is find_windows(...)[-1] over the window list,
        # and on KDE that list comes from KdotoolBackend, which reads the same
        # `kdotool search .` and puts the active window last. Any other order
        # here made the two calls name different windows for one title.
        runner = Recorder(
            outputs={
                ("kdotool", "search", "."): "{uuid-1}\n{uuid-2}\n{uuid-3}\n",
                ("kdotool", "getwindowname", "{uuid-1}"): "Untitled Document",
                ("kdotool", "getwindowname", "{uuid-2}"): "Calculator",
                ("kdotool", "getwindowname", "{uuid-3}"): "Untitled Document",
            }
        )
        gui = self._backend(runner=runner)
        window = gui.wait_for_window("Untitled Document", timeout=1)
        self.assertIsNotNone(window)
        self.assertEqual(window.handle, "{uuid-3}")
        runner.outputs["kdotool", "getactivewindow"] = "{uuid-1}"
        window = gui.wait_for_window("Untitled Document", timeout=1)
        self.assertEqual(window.handle, "{uuid-1}")

    def test_wait_for_window_falls_through_to_a_new_event(self):
        # The scan misses it and the live check then confirms it: a match
        # from the stream is rechecked against the current list before it is
        # returned, because an event can name a window that has closed.
        runner = Recorder(outputs={("kdotool", "search", "."): ["", "{uuid-3}"]})
        gui = self._backend(runner=runner)
        self._deliver(gui, ("new", "{uuid-3}", "gedit"))
        window = gui.wait_for_window("gedit", timeout=2)
        self.assertIsNotNone(window)
        self.assertEqual(window.handle, "{uuid-3}")

    def test_wait_for_window_ignores_a_close_event(self):
        runner = Recorder(outputs={("kdotool", "search", "."): ""})
        gui = self._backend(runner=runner)
        self._deliver(gui, ("close", "{uuid-4}", "gedit"), delay=5)
        window = gui.wait_for_window("gedit", timeout=0.2)
        self.assertIsNone(window)

    def test_wait_for_window_matches_a_title_event_too(self):
        runner = Recorder(outputs={("kdotool", "search", "."): ["", "{uuid-5}"]})
        gui = self._backend(runner=runner)
        self._deliver(gui, ("title", "{uuid-5}", "Untitled Document - gedit"))
        window = gui.wait_for_window("gedit", timeout=2)
        self.assertIsNotNone(window)
        self.assertEqual(window.handle, "{uuid-5}")

    def test_wait_for_window_keeps_waiting_past_a_closed_match(self):
        """From PR #91's second round: KWin lacked the guard sway had.

        A dialog that takes a matching title and then closes during the
        kdotool scan is omitted by that scan and handed back by the stream,
        which still has its `title` notification queued ahead of its
        `close`. The wait returned the closed handle and `geometry()` on it
        raised.
        """
        # Announced but never listed: it closed before the scan.
        runner = Recorder(outputs={("kdotool", "search", "."): ""})
        gui = self._backend(runner=runner)
        self._deliver(gui, ("title", "{uuid-9}", "gedit"))
        self.assertIsNone(gui.wait_for_window("gedit", timeout=0.3))

    def test_the_recheck_reads_handles_without_reading_every_title(self):
        """One process, not one per open window.

        `_existing_windows` pairs each handle with a `kdotool
        getwindowname`, and the recheck compares handles only -- so
        reusing it spawned a process per window on the desktop to answer a
        question none of their titles bear on.
        """
        runner = Recorder(
            outputs={
                ("kdotool", "search", "."): ["", "{uuid-1}\n{uuid-2}\n{uuid-3}\n"],
                ("kdotool", "getwindowname", "{uuid-1}"): "Calculator",
                ("kdotool", "getwindowname", "{uuid-2}"): "gedit",
                ("kdotool", "getwindowname", "{uuid-3}"): "Files",
            }
        )
        gui = self._backend(runner=runner)
        self._deliver(gui, ("new", "{uuid-2}", "gedit"))
        window = gui.wait_for_window("gedit", timeout=2)
        self.assertEqual(window.handle, "{uuid-2}")
        # The scan reads titles because it matches on them; the recheck
        # after the event does not read a single one.
        names = [call for call in runner.calls if call[1] == "getwindowname"]
        self.assertEqual(names, [], f"the recheck read {len(names)} titles")

    def test_a_spent_budget_takes_the_event_at_its_word(self):
        """The recheck is a process carrying its own five-second timeout.

        With the caller's budget gone there is no time to ask, so the
        check is skipped rather than overrunning the timeout the wait
        documents. Unverified is not "gone" -- the event said the window
        was there -- and the alternative is discarding a real match on the
        way out.

        Asked of `_still_open` directly: the clock would otherwise have to
        be moved under the event stream as well, whose own deadline then
        expires and leaves nothing to recheck.
        """
        from pyguitest.backends.base import Window

        runner = Recorder(outputs={("kdotool", "search", "."): ""})
        gui = self._backend(runner=runner)
        window = Window(handle="{uuid-7}", backend=gui, title="gedit")
        # Listed by nothing, so a check that runs at all answers "gone".
        self.assertFalse(gui._still_open(window))
        spawned = len(runner.calls)
        self.assertTrue(gui._still_open(window, deadline=time.monotonic() - 1))
        self.assertEqual(
            len(runner.calls), spawned, "a spent budget still spawned a process"
        )

    def test_the_recheck_gets_only_what_is_left_of_the_budget(self):
        # A kdotool that loses its answer is asked again until its timeout,
        # so a fixed five seconds held a wait that had 50 ms left.
        from pyguitest.backends import kwinevents
        from pyguitest.backends.base import Window

        runner = Recorder(outputs={("kdotool", "search", "."): "{uuid-7}"})
        gui = self._backend(runner=runner)
        window = Window(handle="{uuid-7}", backend=gui, title="gedit")
        for left, most in ((0.5, 0.5), (60, kwinevents._SUBPROCESS_TIMEOUT)):
            with self.subTest(left=left):
                runner.timeouts.clear()
                gui._still_open(window, deadline=time.monotonic() + left)
                self.assertGreater(runner.timeouts[-1], 0)
                self.assertLessEqual(runner.timeouts[-1], most)

    def test_a_scan_that_did_not_run_takes_the_event_at_its_word(self):
        """From PR #91's third round: a timed-out kdotool discarded a match.

        `_run_kdotool` returned `''` for a command that never ran -- missing
        binary, or still going at `_SUBPROCESS_TIMEOUT` -- which is the same
        answer a desktop with no windows gives. So the recheck parsed an
        empty handle list out of a scan that had simply failed, found the
        window listed nowhere, and threw away a match the event had
        reported, which is the one direction `_still_open`'s docstring rules
        out. The budget skip did not cover it: with any budget left, the
        process still went out and still came back empty.
        """
        from pyguitest.backends.base import Window

        # None is a kdotool that did not run; '' would be one that ran and
        # listed nothing, and the two must not be the same answer.
        runner = Recorder(outputs={("kdotool", "search", "."): None})
        gui = self._backend(runner=runner)
        window = Window(handle="{uuid-8}", backend=gui, title="gedit")
        self.assertTrue(
            gui._still_open(window, deadline=time.monotonic() + 30),
            "a failed scan was read as 'the window is gone'",
        )
        self.assertIsNone(gui._handles(), "a failed scan is not an empty desktop")
        # And the wait keeps the window rather than waiting out its timeout.
        self._deliver(gui, ("new", "{uuid-8}", "gedit"))
        found = gui.wait_for_window("gedit", timeout=2)
        self.assertIsNotNone(found, "the match was discarded")
        self.assertEqual(found.handle, "{uuid-8}")

    def test_the_real_runner_tells_a_failure_from_an_empty_answer(self):
        """The distinction above, pinned on the subprocess wrapper itself.

        Every other test here injects a runner, which is exactly how this
        could be fixed in `_still_open` and left broken in production: the
        fake decides what a timeout looks like. So this one patches
        `subprocess.run` and asks `_run_kdotool` directly.
        """
        from pyguitest.backends import windows

        gui = self._backend()
        cases = {
            "a timeout": subprocess.TimeoutExpired(["kdotool"], 5.0),
            "a missing binary": FileNotFoundError("kdotool"),
        }
        for label, failure in cases.items():
            with self.subTest(label):
                with mock.patch.object(windows.subprocess, "run", side_effect=failure):
                    self.assertIsNone(
                        gui._run_kdotool(["kdotool", "search", "."]),
                        f"{label} answered like a command that ran",
                    )
        # And a command that really ran keeps answering with its output --
        # the empty string included, which is a desktop with no windows.
        for stdout, expected in (("", ""), ("  {uuid-1}\n", "{uuid-1}")):
            with self.subTest(stdout=stdout):
                completed = subprocess.CompletedProcess(["kdotool"], 0, stdout, "")
                with mock.patch.object(
                    windows.subprocess, "run", return_value=completed
                ):
                    self.assertEqual(gui._run_kdotool(["kdotool"]), expected)

    def test_a_nonzero_exit_is_a_scan_that_did_not_run(self):
        """PR #91's fourth round: the half the third round left out.

        A kdotool that fails *after* starting -- no script registered, the
        D-Bus call refused, a handle gone between the scan and the question
        -- exits nonzero, puts its complaint on stderr and prints nothing on
        stdout. That reached `_handles` as the `''` of a desktop with no
        windows, so `_still_open` answered "gone" for a window the event had
        just reported and `wait_for_window` waited out its whole timeout
        instead of returning the match. The same defect the timeout fix
        above closed, in the shape that happens far more often than a
        five-second hang.
        """
        from pyguitest.backends import windows

        gui = self._backend()
        failed = subprocess.CompletedProcess(
            ["kdotool", "search", "."], 1, "", "kdotool: no script registered\n"
        )
        with mock.patch.object(windows.subprocess, "run", return_value=failed):
            self.assertIsNone(
                gui._run_kdotool(["kdotool", "search", "."]),
                "a nonzero exit answered like a command that ran",
            )
            self.assertIsNone(gui._handles(), "a failed scan is not an empty desktop")
        # Stdout is refused with the status even when there is some, because
        # a command that failed is not describing the desktop: a partial
        # listing read as a whole one is the same wrong answer, less often.
        partial = subprocess.CompletedProcess(["kdotool"], 1, "{uuid-9}\n", "")
        with mock.patch.object(windows.subprocess, "run", return_value=partial):
            self.assertIsNone(gui._run_kdotool(["kdotool"]))

    def test_a_nonzero_scan_keeps_the_event_match(self):
        # The reason the status matters, end to end: the window the event
        # reported is returned rather than waited out, which is what
        # `_still_open` promises for any scan it could not verify.
        from pyguitest.backends import windows
        from pyguitest.backends.base import Window

        gui = self._backend()
        failed = subprocess.CompletedProcess(["kdotool"], 1, "", "boom\n")
        window = Window(handle="{uuid-9}", backend=gui, title="gedit")
        with mock.patch.object(windows.subprocess, "run", return_value=failed):
            self.assertTrue(
                gui._still_open(window, deadline=time.monotonic() + 30),
                "a window the event reported was discarded on a failed scan",
            )
            self._deliver(gui, ("new", "{uuid-9}", "gedit"))
            found = gui.wait_for_window("gedit", timeout=2)
        self.assertIsNotNone(found, "the match was discarded")
        self.assertEqual(found.handle, "{uuid-9}")

    def test_a_failed_scan_is_still_an_empty_existing_window_listing(self):
        # The title match has nothing to compare against either way, so this
        # caller keeps the answer it always gave rather than growing a None.
        runner = Recorder(outputs={("kdotool", "search", "."): None})
        gui = self._backend(runner=runner)
        self.assertEqual(gui._existing_windows(), [])

    def test_a_name_that_did_not_run_pairs_as_an_empty_title(self):
        # `_existing_windows` is documented as (handle, str) and a getwindowname
        # that failed must not put a None into a listing that gets `.search`ed.
        runner = Recorder(
            outputs={
                ("kdotool", "search", "."): "{uuid-1}\n",
                ("kdotool", "getwindowname", "{uuid-1}"): None,
            }
        )
        gui = self._backend(runner=runner)
        self.assertEqual(gui._existing_windows(), [("{uuid-1}", "")])

    def test_wait_for_window_times_out_with_no_match(self):
        runner = Recorder(outputs={("kdotool", "search", "."): ""})
        gui = self._backend(runner=runner)
        self.assertIsNone(gui.wait_for_window("nothing-matches-this", timeout=0.05))

    def test_existing_windows_pairs_handles_with_names(self):
        runner = Recorder(
            outputs={
                ("kdotool", "search", "."): "{uuid-1}\n{uuid-2}\n",
                ("kdotool", "getwindowname", "{uuid-1}"): "Calculator",
                ("kdotool", "getwindowname", "{uuid-2}"): "gedit",
            }
        )
        gui = self._backend(runner=runner)
        self.assertEqual(
            gui._existing_windows(),
            [("{uuid-1}", "Calculator"), ("{uuid-2}", "gedit")],
        )

    def test_existing_windows_skips_blank_lines(self):
        runner = Recorder(outputs={("kdotool", "search", "."): "\n{uuid-1}\n\n"})
        runner.outputs[("kdotool", "getwindowname", "{uuid-1}")] = "gedit"
        gui = self._backend(runner=runner)
        self.assertEqual(gui._existing_windows(), [("{uuid-1}", "gedit")])

    # -- the backlog a subscription must not replay -------------------------
    #
    # The service is hosted and the KWin script loaded at *construction*,
    # and Gio queues the script's Notify calls on the context from that
    # moment on -- nothing dispatches them until someone iterates it. So by
    # the time anything asked for events, the queue held every window change
    # since the session began, each carrying the title that window had
    # *then*, and the old `window_events` deliberately drained the lot: the
    # first `wait_for_window` after any desktop activity could answer with a
    # window that closed minutes ago, or with a stale title for one still
    # open.

    def test_the_queue_that_was_already_there_is_discarded(self):
        gui = self._backend()
        gui._events.extend(
            [("new", "{uuid-old}", "Closed long ago"), ("title", "{uuid-old}", "Stale")]
        )
        self.assertEqual(list(gui.window_events(timeout=0.05)), [])

    def test_a_notify_pending_on_the_context_is_dispatched_and_dropped(self):
        # Clearing `self._events` alone would not do: a Notify that has
        # arrived but not yet been dispatched is held by the *context*, so
        # it would land in the queue during the first wait and be yielded
        # as if it had just happened. The backlog has to be dispatched --
        # the only way to empty it -- and then thrown away.
        gui = self._backend()
        self._queue_stale(gui, ("new", "{uuid-pending}", "Queued before the call"))
        self.assertEqual(list(gui.window_events(timeout=0.05)), [])

    def test_wait_for_window_no_longer_answers_from_a_stale_event(self):
        # The symptom a caller saw: a window that is not open is returned,
        # with an event-time title, from a queue nobody had read yet.
        runner = Recorder(outputs={("kdotool", "search", "."): ""})
        gui = self._backend(runner=runner)
        gui._events.append(("new", "{uuid-gone}", "gedit"))
        self.assertIsNone(gui.wait_for_window("gedit", timeout=0.05))

    def test_what_arrives_after_the_call_is_still_delivered(self):
        # The other half: discarding the backlog must not cost a caller the
        # events it is actually waiting for.
        gui = self._backend()
        gui._events.append(("new", "{uuid-old}", "Closed long ago"))
        self._deliver(gui, ("new", "{uuid-new}", "Opened just now"))
        (event,) = list(gui.window_events(timeout=2.0))
        self.assertEqual(event.window.handle, "{uuid-new}")

    def test_a_self_rearming_source_really_does_keep_a_context_pending(self):
        # The premise the test below stands on, against real GLib rather
        # than assumed: a source that re-arms as fast as it is dispatched
        # leaves `pending()` true however many times the context is turned
        # over. An application's own idle work looks exactly like this, and
        # `self._context` is the application's context unless a caller
        # pushed one -- see `_host_service`.
        GLib = self._glib()
        context = GLib.MainContext.new()
        busy = GLib.idle_source_new()
        busy.set_callback(lambda *_args: True)  # G_SOURCE_CONTINUE
        busy.attach(context)
        self.addCleanup(busy.destroy)
        self.assertTrue(context.pending())
        context.iteration(False)
        self.assertTrue(context.pending(), "the source did not re-arm")

    def test_the_discard_gives_up_rather_than_spinning_on_a_busy_context(self):
        # `while context.pending()` with nothing bounding it never reaches
        # the clear() below it on a context like the one above: a hang
        # inside the first next() of window_events, not a stale event. Every
        # other loop in this file that turns the context over is bounded --
        # `_host_service` by a deadline source, `_await_liveness` by the
        # clock, the sweep by `_SWEEP_TIMEOUT` -- and this one now is too.
        #
        # The stub reports ready until an iteration count that stands in for
        # "forever", so a regression here fails this test instead of hanging
        # the suite. `_discard_backlog` asks a context nothing else.
        # Dispatching costs a millisecond, as a real one does: without that
        # the bound and a hundred thousand no-op iterations are the same
        # wall-clock time, and the test could not tell them apart.
        from pyguitest.backends import kwinevents

        class AlwaysReady:
            """A context whose sources re-arm as fast as they are dispatched."""

            FOREVER = 2000  # 2s of spinning at the rate below

            def __init__(self):
                self.iterations = 0

            def pending(self):
                return self.iterations < self.FOREVER

            def iteration(self, _may_block):
                self.iterations += 1
                time.sleep(0.001)
                return True

        gui = self._backend()
        gui._events.append(("new", "{uuid-old}", "Closed long ago"))
        context = AlwaysReady()
        started = time.monotonic()
        with mock.patch.object(kwinevents, "_SWEEP_TIMEOUT", 0.05):
            gui._discard_backlog(context)
        self.assertLess(
            context.iterations,
            context.FOREVER,
            "the discard ran to the stub's stand-in for forever: unbounded",
        )
        self.assertGreater(context.iterations, 0, "it dispatched nothing at all")
        # And it still did its job: the backlog is gone either way.
        self.assertEqual(gui._events, [])
        self.assertLess(time.monotonic() - started, 5)

    # -- the script's own liveness -----------------------------------------
    #
    # `loadScript` + `run` answering normally says the file was accepted,
    # not that its JavaScript executed: a runtime failure part way through
    # -- a renamed KWin scripting API, a Plasma this script has not been
    # updated for -- leaves the script resident, `isScriptLoaded` True, and
    # no `Notify` ever sent. The capability stayed advertised and
    # permanently silent, which from a caller's side is indistinguishable
    # from a desktop where nothing is happening. The script's last statement
    # is a liveness `Notify`, so its arrival proves every line above it ran.

    def test_the_hello_is_recorded_and_forwarded_to_nobody(self):
        from pyguitest.backends import kwinevents

        gui = self._backend()
        invocation = mock.Mock()
        gui._handle_method_call(
            None,
            None,
            kwinevents._OBJECT_PATH,
            kwinevents._INTERFACE,
            "Notify",
            self._params((kwinevents._HELLO, "", "")),
            invocation,
        )
        self.assertTrue(gui._alive)
        self.assertEqual(gui._events, [])
        invocation.return_value.assert_called_once_with(None)

    def test_an_ordinary_notify_is_still_queued(self):
        from pyguitest.backends import kwinevents

        gui = self._backend()
        gui._handle_method_call(
            None,
            None,
            kwinevents._OBJECT_PATH,
            kwinevents._INTERFACE,
            "Notify",
            self._params(("new", "{uuid-1}", "gedit")),
            mock.Mock(),
        )
        self.assertEqual(gui._events, [("new", "{uuid-1}", "gedit")])
        self.assertFalse(gui._alive)

    @staticmethod
    def _params(values):
        """The GVariant `_handle_method_call` unpacks."""
        params = mock.Mock()
        params.unpack.return_value = values
        return params

    def test_a_script_that_says_hello_is_accepted(self):
        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None)
        gui._load_and_run_script()
        self.assertEqual(methods[-2:], ["loadScript", "run"])
        self.assertTrue(gui._alive)

    def test_a_script_that_never_says_hello_is_refused_and_unloaded(self):
        from pyguitest.backends import kwinevents
        from pyguitest.errors import BackendUnavailable

        gui = self._backend()
        methods = self._script_harness(gui, fail_on=None, hello=False)
        with (
            mock.patch.object(kwinevents, "_LIVENESS_TIMEOUT", 0.05),
            mock.patch.object(kwinevents, "_LIVENESS_POLL", 0.01),
            self.assertRaises(BackendUnavailable) as refusal,
        ):
            gui._load_and_run_script()
        self.assertIn("never reported", str(refusal.exception))
        # A script that will not talk is still a script KWin is running, so
        # the rollback has to unload it -- otherwise it is resident for the
        # life of the compositor with nothing holding a handle.
        self.assertEqual(methods[-1], "unloadScript")
        self.assertIn("run", methods)

    def _queue_hello(self, gui, context, delay=20):
        """Make the script's hello arrive as a queued call on `context`.

        What `callDBus` from inside the KWin script turns into on this
        side: a `Notify` Gio dispatches on the context the object was
        exported on, which nothing sees until something iterates it. The
        script harness above injects the hello synchronously from `run`
        instead, so `_alive` is already true before `_await_liveness` is
        entered and its loop never runs -- which left the dispatch itself,
        the thing that would fail on every real KDE session if the context
        were the wrong one, with no test at all.
        """
        from pyguitest.backends import kwinevents

        GLib = self._glib()
        source = GLib.timeout_source_new(delay)

        def deliver(*_args):
            """The hello, through the real `_handle_method_call`."""
            gui._handle_method_call(
                None,
                None,
                kwinevents._OBJECT_PATH,
                kwinevents._INTERFACE,
                "Notify",
                self._params((kwinevents._HELLO, "", "")),
                mock.Mock(),
            )
            return False

        source.set_callback(deliver)
        source.attach(context)
        self.addCleanup(source.destroy)
        return source

    def test_the_liveness_wait_dispatches_a_hello_queued_on_its_context(self):
        GLib = self._glib()
        gui = self._backend()
        gui._context = GLib.MainContext.new()
        self._queue_hello(gui, gui._context)
        self.assertFalse(gui._alive)
        gui._await_liveness()  # must not raise: the hello is reachable
        self.assertTrue(gui._alive)

    def test_a_hello_queued_on_another_context_never_arrives(self):
        # The companion, and the reason the test above can fail rather than
        # merely pass: Gio dispatches a call on the context that was
        # thread-default when the object was exported, and a wait that
        # turns over any other context sees nothing at all -- the same
        # defect `_host_service` and `window_events` each carry a fix for.
        # Here the hello is queued somewhere the wait does not look, so it
        # never arrives and the session is refused, which is exactly what a
        # wrong `self._context` would produce against a real KWin.
        from pyguitest.backends import kwinevents
        from pyguitest.errors import BackendUnavailable

        GLib = self._glib()
        gui = self._backend()
        gui._context = GLib.MainContext.new()
        self._queue_hello(gui, GLib.MainContext.new())  # not the one it waits on
        with (
            mock.patch.object(kwinevents, "_LIVENESS_TIMEOUT", 0.1),
            mock.patch.object(kwinevents, "_LIVENESS_POLL", 0.01),
            self.assertRaises(BackendUnavailable),
        ):
            gui._await_liveness()
        self.assertFalse(gui._alive)


if __name__ == "__main__":
    unittest.main()
