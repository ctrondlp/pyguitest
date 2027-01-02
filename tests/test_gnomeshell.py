"""GnomeShellBackend tests against a stand-in Gio/D-Bus proxy.

Not exercised against a real gnome-shell or D-Bus connection anywhere: this
checks the Python-side call construction and reply unpacking, which is the
part unit tests can actually verify.

The extension's JavaScript is nearly all in the same position -- it imports
`gi://Shell`, whose typelib ships with gnome-shell, so there is no way to
load it here, and `scripts/validate-gnome-extension.sh` is what exercises it
live. The exception is `safewrite.js`, the PNG write path, which was split
out precisely because it needs only GLib and Gio: `TestSafeWrite` below runs
its gjs test suite, so the one security-relevant piece of the extension is
checked on every run rather than only on a GNOME machine.
"""

import sys
import unittest

if sys.platform == "win32":  # pragma: no cover - platform guard
    raise unittest.SkipTest(
        "GNOME Shell's window-control extension is reached over a D-Bus "
        "session bus, and neither the Shell nor the bus exists on Windows"
    )

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from pyguitest.capabilities import Capability
from pyguitest.errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    PyGUITestError,
    WindowNotFound,
)

# (id, pid, title, x, y, width, height, minimized, focused)
_EDITOR = (1, 100, "Editor", 0, 0, 800, 600, False, True)
_BROWSER = (2, 200, "Browser", 800, 0, 400, 600, False, False)
_TERMINAL = (3, 300, "Terminal", 0, 0, 640, 480, False, False)


class FakeVariant:
    """Stands in for GLib.Variant: just remembers what it was built from."""

    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def unpack(self):
        """Mirrors real GLib.Variant.unpack(): back to a plain Python value."""
        return self.value


class FakeReply:
    """Stands in for the GVariant call_sync() returns."""

    def __init__(self, value):
        self._value = value

    def unpack(self):
        return self._value


class FakeConnection:
    """Stands in for the Gio.DBusConnection window_events() subscribes on."""

    def __init__(self):
        self.subscriptions = {}
        self.unsubscribed = []
        self._next_id = 1

    def signal_subscribe(
        self, _bus_name, _iface, _signal, _path, _arg0, _flags, callback, _user_data
    ):
        sub_id = self._next_id
        self._next_id += 1
        self.subscriptions[sub_id] = callback
        return sub_id

    def signal_unsubscribe(self, sub_id):
        self.subscriptions.pop(sub_id, None)
        self.unsubscribed.append(sub_id)

    def deliver(self, change, wid, title):
        """Simulate the extension's WindowEvent signal arriving.

        Real GDBus dispatches to every matching subscription; these tests
        only ever have one live at a time, but broadcasting to all matches
        that rather than assuming it.
        """
        params = FakeVariant("(sus)", (change, wid, title))
        for callback in list(self.subscriptions.values()):
            callback(None, None, None, None, None, params, None)


class FakeSource:
    """A GLib timeout source, from `set_callback` to `destroy`."""

    def __init__(self, driver, interval):
        self._driver = driver
        self.interval = interval
        self.callback = None
        self.context = None
        self.destroyed = False

    def set_callback(self, callback):
        self.callback = callback

    def attach(self, context):
        self.context = context
        self._driver.attach(self)

    def destroy(self):
        self.destroyed = True
        self._driver.destroy(self)


class FakeLoopDriver:
    """What FakeMainLoop.run() actually does, scripted by each test.

    Stands in for a real GLib main context: nothing here is asynchronous,
    so a test scripts what should "arrive" by pushing onto `scripted`
    (delivered on the connection, exactly like a real WindowEvent signal)
    before calling into window_events()/wait_for_window(). A run() with
    nothing scripted and no pending timeout raises rather than hanging --
    the fake equivalent of what would otherwise be an indefinite block.

    Two contexts are modelled rather than mocked away, because which one
    the loop runs on decides whether anything is dispatched at all: Gio
    delivers a signal on whatever context was thread-default when
    `signal_subscribe` was called, so a loop (or a deadline) on the global
    default one sees nothing where a caller has pushed its own -- and this
    package pushes one around every asynchronous AT-SPI action. `contexts`
    records every context a loop or a source was put on, so a test can say
    which. `pushed=False` is the ordinary case, nothing pushed, where
    `get_thread_default` answers None.
    """

    def __init__(self, connection, pushed=True):
        self.connection = connection
        self.scripted = []
        self.thread_default = types.SimpleNamespace(name="pushed") if pushed else None
        self.global_default = types.SimpleNamespace(name="global")
        self.contexts = []
        self.sources = []
        self._timeout_callback = None

    def main_loop(self, context, _running=False):
        """GLib.MainLoop.new, which takes the context to run on."""
        self.contexts.append(context)
        return FakeMainLoop(self)

    def timeout_source_new(self, milliseconds):
        """GLib.timeout_source_new: a source nothing fires until attached."""
        self.sources.append(FakeSource(self, milliseconds))
        return self.sources[-1]

    def attach(self, source):
        """Where a source becomes the thing a blocked run() waits on."""
        self.contexts.append(source.context)
        self._timeout_callback = source.callback

    def destroy(self, source):
        """A destroyed source can no longer wake anything."""
        if source.callback is self._timeout_callback:
            self._timeout_callback = None

    def pump(self):
        if self.scripted:
            self.connection.deliver(*self.scripted.pop(0))
            return
        if self._timeout_callback is not None:
            callback = self._timeout_callback
            self._timeout_callback = None
            callback()
            return
        raise AssertionError(
            "FakeMainLoop.run() was called with nothing scripted -- the "
            "real GLib.MainLoop would block here forever"
        )


class FakeMainLoop:
    """Stands in for GLib.MainLoop, driven by a FakeLoopDriver."""

    def __init__(self, driver):
        self._driver = driver
        self._running = False

    def run(self):
        self._running = True
        self._driver.pump()
        self._running = False

    def quit(self):
        self._running = False

    def is_running(self):
        return self._running


class FakeProxy:
    """Stands in for a Gio.DBusProxy bound to the extension's interface."""

    def __init__(self, windows=None, connection=None):
        self.windows = list(windows) if windows is not None else [_EDITOR, _BROWSER]
        self.stacking = None
        """ListsByStacking's answer; None = an extension too old to have it."""
        self._appears_after = None
        self._list_fails = False
        self._list_calls = 0
        self.calls = []
        self.timeouts = []
        """(method, timeout_ms) per call, so a cap can be asserted on."""
        self._connection = connection or FakeConnection()

    def get_connection(self):
        return self._connection

    def call_sync(self, method, parameters, flags, timeout, cancellable):
        args = parameters.value if parameters is not None else None
        self.calls.append((method, args))
        self.timeouts.append((method, timeout))
        handler = getattr(self, f"_{method}")
        return handler(*(args or ()))

    def arm_after_the_next_scan(self, appears=None, list_fails=False):
        """Arm behaviour that starts one `ListWindows` call from now.

        The sequence `wait_for_window` has to survive: its scan misses a
        window that opens behind it, and the live recheck that follows an
        event then confirms it. `appears` is a window reported from the
        call *after* the next one, so the next -- the wait's own scan --
        still misses it. A test that appends to `windows` instead hands
        the window to the scan, which answers from it and leaves the whole
        event path untested: those tests all passed with event reading
        removed entirely.

        `list_fails` makes those later calls raise instead, standing in
        for a recheck that does not answer in time.

        Counted from here rather than from the fake's birth, because the
        harness has already called `ListWindows` once by the time a test
        body runs.
        """
        self._appears_after = appears
        self._list_fails = list_fails
        self._list_calls = 0

    def _ListWindows(self):
        self._list_calls += 1
        later = self._list_calls > 1
        if later and self._list_fails:
            raise RuntimeError("ListWindows timed out")
        windows = list(self.windows)
        if later and self._appears_after is not None:
            windows.append(self._appears_after)
        return FakeReply((windows,))

    def _ListsByStacking(self):
        if self.stacking is None:
            raise RuntimeError("Unknown method ListsByStacking")
        return FakeReply((self.stacking,))

    def _index(self, wid):
        for i, window in enumerate(self.windows):
            if window[0] == wid:
                return i
        return None

    def _MoveResizeWindow(self, wid, x, y, width, height, mx, my, mw, mh):
        i = self._index(wid)
        if i is None:
            return FakeReply((False,))
        window = list(self.windows[i])
        if mx:
            window[3] = x
        if my:
            window[4] = y
        if mw:
            window[5] = width
        if mh:
            window[6] = height
        self.windows[i] = tuple(window)
        return FakeReply((True,))

    def _ActivateWindow(self, wid):
        i = self._index(wid)
        if i is None:
            return FakeReply((False,))
        # w[9:] preserves wm_class (or nothing, for a plain 9-tuple window)
        # -- rebuilding only the first 8 fields plus the new focused value
        # would silently drop it, the same trap the real extension's own
        # tolerant unpacking exists to avoid on the Python side.
        self.windows = [(*w[:8], w[0] == wid, *w[9:]) for w in self.windows]
        return FakeReply((True,))

    def _MinimizeWindow(self, wid, minimize):
        i = self._index(wid)
        if i is None:
            return FakeReply((False,))
        window = list(self.windows[i])
        window[7] = minimize
        self.windows[i] = tuple(window)
        return FakeReply((True,))

    def _MaximizeWindow(self, wid, maximize):
        i = self._index(wid)
        if i is None:
            return FakeReply((False,))
        if not hasattr(self, "maximized"):
            self.maximized = set()
        if maximize:
            self.maximized.add(wid)
        else:
            self.maximized.discard(wid)
        return FakeReply((True,))

    def _IsWindowMaximized(self, wid):
        if self._index(wid) is None:
            return FakeReply((False, False))
        return FakeReply((True, wid in getattr(self, "maximized", set())))

    def _CloseWindow(self, wid):
        # Id 0 is the backend's existence probe -- never a real
        # stable_sequence -- so it answers False without touching anything,
        # the same contract the real extension gives it.
        i = self._index(wid)
        if i is None:
            return FakeReply((False,))
        del self.windows[i]
        return FakeReply((True,))

    def _WindowAtPoint(self, x, y):
        for window in reversed(self.windows):
            wid, _pid, _title, wx, wy, ww, wh, minimized, _focused = window
            if minimized:
                continue
            if wx <= x < wx + ww and wy <= y < wy + wh:
                return FakeReply((wid,))
        return FakeReply((0,))


def _mode(width, height, current=False, name=None):
    """One GetCurrentState mode tuple: (id, w, h, refresh, scale, scales, props)."""
    return (
        name or f"{width}x{height}@60.000",
        width,
        height,
        60.0,
        1.0,
        [1.0, 2.0],
        {"is-current": True} if current else {},
    )


def _monitor(connector, modes):
    """One GetCurrentState monitor: (spec, modes, properties)."""
    return ((connector, "vendor", "product", "serial"), modes, {})


def _logical(connectors, scale=1.0, transform=0, primary=True, x=0, y=0):
    """One logical monitor: (x, y, scale, transform, primary, specs, props)."""
    return (
        x,
        y,
        scale,
        transform,
        primary,
        [(c, "vendor", "product", "serial") for c in connectors],
        {},
    )


class FakeDisplayConfig:
    """Stands in for a Gio.DBusProxy bound to Mutter's DisplayConfig.

    Shapes transcribed from a live `gdbus call ... GetCurrentState` on
    GNOME Shell 51 rather than from the D-Bus XML, since the nesting is
    what the unpacking has to get right.
    """

    def __init__(self, monitors=None, logical=None, layout_mode=1, fails=None):
        self.monitors = (
            monitors
            if monitors is not None
            else [_monitor("Virtual-1", [_mode(2560, 1600), _mode(1920, 1080, True)])]
        )
        self.logical = logical if logical is not None else [_logical(["Virtual-1"])]
        self.properties = {"layout-mode": layout_mode}
        self.fails = fails
        self.calls = []

    def call_sync(self, method, _parameters, _flags, _timeout, _cancellable):
        self.calls.append(method)
        if self.fails is not None:
            raise self.fails
        return FakeReply((1, self.monitors, self.logical, self.properties))


def install_fake_gi(driver=None, display=None):
    gi = types.ModuleType("gi")
    gi.require_version = lambda *a, **kw: None
    repository = types.ModuleType("gi.repository")

    Gio = types.ModuleType("gi.repository.Gio")
    Gio.BusType = types.SimpleNamespace(SESSION=1)
    Gio.DBusProxyFlags = types.SimpleNamespace(NONE=0)
    Gio.DBusCallFlags = types.SimpleNamespace(NONE=0)
    Gio.DBusSignalFlags = types.SimpleNamespace(NONE=0)
    # Dispatch on the bus name the caller asked for: the backend builds two
    # proxies now, the extension's and Mutter's own DisplayConfig, and
    # handing back the extension fake for both would let a screens() test
    # pass against a proxy that has no GetCurrentState at all.
    display = FakeDisplayConfig() if display is None else display

    def new_for_bus_sync(*args, **_kw):
        name = args[3] if len(args) > 3 else None
        return display if name == "org.gnome.Mutter.DisplayConfig" else FakeProxy()

    Gio.DBusProxy = types.SimpleNamespace(new_for_bus_sync=new_for_bus_sync)

    GLib = types.ModuleType("gi.repository.GLib")
    GLib.Variant = FakeVariant
    if driver is not None:
        # The context-taking spellings only: a loop or a timeout put on the
        # global default context dispatches nothing where a caller has
        # pushed its own, so the plain `GLib.MainLoop()`/`timeout_add` pair
        # is deliberately absent from this fake rather than aliased to
        # something that works.
        GLib.MainLoop = types.SimpleNamespace(new=driver.main_loop)
        GLib.MainContext = types.SimpleNamespace(
            get_thread_default=lambda: driver.thread_default,
            default=lambda: driver.global_default,
        )
        GLib.timeout_source_new = driver.timeout_source_new

    repository.Gio = Gio
    repository.GLib = GLib
    gi.repository = repository
    return mock.patch.dict(
        sys.modules,
        {
            "gi": gi,
            "gi.repository": repository,
            "gi.repository.Gio": Gio,
            "gi.repository.GLib": GLib,
        },
    )


class GnomeShellTestCase(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.driver = FakeLoopDriver(self.connection)
        patcher = install_fake_gi(driver=self.driver)
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import gnomeshell

        self.module = gnomeshell
        self.proxy = FakeProxy(connection=self.connection)
        self.gui = gnomeshell.GnomeShellBackend(proxy=self.proxy)


class TestAvailability(GnomeShellTestCase):
    def test_available_when_gi_imports(self):
        self.assertTrue(self.module.available())


class TestWindows(GnomeShellTestCase):
    def test_windows_lists_titles_and_pids(self):
        windows = self.gui.windows()
        # The Editor is the focused fixture window, so it lists last -- the
        # stacking-like order find_window reads off the tail.
        self.assertEqual([w.title for w in windows], ["Browser", "Editor"])
        self.assertEqual(windows[-1].pid, 100)

    def test_geometry(self):
        self.assertEqual(self.gui.geometry(self.gui.windows()[0]), (800, 0, 400, 600))

    def test_the_focused_window_lists_last_on_an_old_extension_too(self):
        # The `focused` field sits at index 8 in both tuple shapes -- before
        # the appended wm_class -- so the ordering holds against an
        # extension that predates the stacking sort (and the wm_class
        # field) entirely.
        self.proxy.windows = [
            (1, 100, "Editor", 0, 0, 800, 600, False, True),
            (2, 200, "Browser", 800, 0, 400, 600, False, False),
        ]
        self.assertEqual([w.title for w in self.gui.windows()], ["Browser", "Editor"])

    def test_a_stacking_answer_is_not_reordered_by_focus(self):
        # An always-on-top window rightly lists after a focused one below
        # it. The focused-last move exists to cover what cannot answer in
        # stacking order -- an older extension, or a Mutter without
        # sort_windows_by_stacking, where ListsByStacking answers False --
        # and applied over a real stacking answer it put the focused
        # window on top, so find_window and window_at named two different
        # windows for one title.
        self.proxy.stacking = True
        self.proxy.windows = [
            (1, 100, "Editor", 0, 0, 800, 600, False, True, "ed"),
            (2, 200, "Editor", 800, 0, 400, 600, False, False, "ed"),
        ]
        self.assertEqual([w.handle for w in self.gui.windows()], [1, 2])
        # And asked of the running instance exactly once.
        self.gui.windows()
        probes = [method for method, _ in self.proxy.calls]
        self.assertEqual(probes.count("ListsByStacking"), 1)

    def test_geometry_for_unknown_window_raises(self):
        with self.assertRaises(WindowNotFound):
            self.gui.geometry(9999)

    def test_is_window_viewable_reflects_minimized(self):
        window = self.gui.windows()[0]
        self.assertTrue(self.gui.is_window_viewable(window))
        self.gui.minimize_window(window)
        self.assertFalse(self.gui.is_window_viewable(window))

    def test_active_window_follows_the_focused_flag(self):
        self.assertEqual(self.gui.active_window().title, "Editor")

    def test_active_window_is_none_when_nothing_is_focused(self):
        self.proxy.windows = [(*_EDITOR[:8], False)]
        self.assertIsNone(self.gui.active_window())

    def test_app_id_comes_from_wm_class_on_an_extension_that_sends_it(self):
        # The tenth field, appended by "0.4.0-appid" -- see _window.
        self.proxy.windows = [(*_EDITOR, "gedit")]
        self.assertEqual(self.gui.windows()[0].app_id, "gedit")

    def test_app_id_is_empty_against_an_older_extension(self):
        # _EDITOR is the plain nine-field tuple every other test in this
        # file already uses -- this just names the guarantee explicitly:
        # an extension installed before wm_class existed must not break a
        # Python built after it, only leave app_id unanswered.
        self.assertEqual(self.gui.windows()[0].app_id, "")

    def test_geometry_still_works_when_the_extension_sends_wm_class(self):
        self.proxy.windows = [(*_EDITOR, "gedit"), (*_BROWSER, "firefox")]
        window = self.gui.windows()[0]
        self.assertEqual(self.gui.geometry(window), (800, 0, 400, 600))

    def test_activating_a_window_does_not_drop_its_app_id(self):
        self.proxy.windows = [(*_EDITOR, "gedit"), (*_BROWSER, "firefox")]
        browser = self.gui.windows()[1]
        self.gui.activate_window(browser)
        refreshed = {w.title: w.app_id for w in self.gui.windows()}
        self.assertEqual(refreshed, {"Editor": "gedit", "Browser": "firefox"})

    def test_the_active_window_carries_the_same_app_id_as_a_listed_one(self):
        # Both go through _window, but nothing enforced that -- see the
        # matching X11Backend test this mirrors.
        self.proxy.windows = [(*_EDITOR, "gedit"), (*_BROWSER, "firefox")]
        self.assertEqual(self.gui.active_window().app_id, "gedit")


class TestPlacement(GnomeShellTestCase):
    def test_move_window_touches_only_position(self):
        window = next(w for w in self.gui.windows() if w.title == "Editor")
        self.gui.move_window(window, 50, 60)
        self.assertEqual(self.gui.geometry(window), (50, 60, 800, 600))

    def test_resize_window_touches_only_size(self):
        window = next(w for w in self.gui.windows() if w.title == "Editor")
        self.gui.resize_window(window, 500, 400)
        self.assertEqual(self.gui.geometry(window), (0, 0, 500, 400))

    def test_move_and_resize_send_only_the_relevant_presence_flags(self):
        window = self.gui.windows()[0]
        self.gui.move_window(window, 50, 60)
        method, args = self.proxy.calls[-1]
        self.assertEqual(method, "MoveResizeWindow")
        _wid, _x, _y, _w, _h, move_x, move_y, resize_w, resize_h = args
        self.assertTrue(move_x)
        self.assertTrue(move_y)
        self.assertFalse(resize_w)
        self.assertFalse(resize_h)

    def test_move_window_for_unknown_window_raises(self):
        with self.assertRaises(WindowNotFound):
            self.gui.move_window(9999, 0, 0)

    def test_activate_window(self):
        window = next(w for w in self.gui.windows() if w.title == "Browser")
        self.gui.activate_window(window)
        self.assertEqual(self.gui.active_window().title, "Browser")

    def test_activate_unknown_window_raises(self):
        with self.assertRaises(WindowNotFound):
            self.gui.activate_window(9999)

    def test_minimize_and_restore(self):
        window = self.gui.windows()[0]
        self.gui.minimize_window(window)
        self.assertTrue(self.gui.is_window_viewable(window) is False)
        self.gui.minimize_window(window, minimized=False)
        self.assertTrue(self.gui.is_window_viewable(window))

    def test_minimize_unknown_window_raises(self):
        with self.assertRaises(WindowNotFound):
            self.gui.minimize_window(9999)

    def test_maximize_restore_and_the_state_read(self):
        window = self.gui.windows()[0]
        self.assertFalse(self.gui.is_window_maximized(window))
        self.gui.maximize_window(window)
        self.assertTrue(self.gui.is_window_maximized(window))
        self.gui.maximize_window(window, maximized=False)
        self.assertFalse(self.gui.is_window_maximized(window))

    def test_maximize_unknown_window_raises(self):
        with self.assertRaises(WindowNotFound):
            self.gui.maximize_window(9999)
        with self.assertRaises(WindowNotFound):
            self.gui.is_window_maximized(9999)

    def test_close_asks_the_extension_and_the_window_goes(self):
        window = next(w for w in self.gui.windows() if w.title == "Editor")
        self.gui.close_window(window)
        self.assertNotIn("Editor", [w.title for w in self.gui.windows()])

    def test_close_unknown_window_raises(self):
        with self.assertRaises(WindowNotFound):
            self.gui.close_window(9999)

    def test_hit_test(self):
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")
        self.assertEqual(self.gui.window_at(900, 50).title, "Browser")
        self.assertIsNone(self.gui.window_at(5000, 5000))

    def test_hit_test_skips_minimized_windows(self):
        window = next(w for w in self.gui.windows() if w.title == "Editor")
        self.gui.minimize_window(window)
        self.assertIsNone(self.gui.window_at(50, 50))


class TestCloseProbe(GnomeShellTestCase):
    """WINDOW_CLOSE is declared only when the RUNNING extension has the method.

    CloseWindow postdates the rest: an installed older copy serves
    everything else, so this is the WINDOW_CAPTURE contract again.
    """

    def test_a_current_extension_advertises_window_close(self):
        self.assertIn(Capability.WINDOW_CLOSE, self.gui.capabilities)
        self.assertIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_an_old_extension_without_closewindow_withholds_it(self):
        test_connection = self.connection

        class OldProxy(FakeProxy):
            """A pre-CloseWindow extension: D-Bus answers UnknownMethod."""

            def call_sync(self, method, parameters, flags, timeout, cancellable):
                if method in ("CloseWindow", "MaximizeWindow", "IsWindowMaximized"):
                    raise Exception(
                        "GDBus.Error:org.freedesktop.DBus.Error.UnknownMethod: "
                        f"No such method {method}"
                    )
                return super().call_sync(
                    method, parameters, flags, timeout, cancellable
                )

        gui = self.module.GnomeShellBackend(proxy=OldProxy(connection=test_connection))
        self.assertNotIn(Capability.WINDOW_CLOSE, gui.capabilities)
        self.assertNotIn(Capability.WINDOW_MAXIMIZE, gui.capabilities)
        # And the call refuses the way every missing capability refuses --
        # typed, up front, and CARRYING the probe's diagnosis (the same
        # "log out and back in" capture()'s refusal carries), rather than
        # the bare dead-end "run pyguitest doctor" line.
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.close_window(1)
        self.assertIn("log out and back in", str(caught.exception))
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.maximize_window(1)
        self.assertIn("log out and back in", str(caught.exception))
        self.assertIn("MaximizeWindow", str(caught.exception))
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.is_window_maximized(1)
        self.assertIn("log out and back in", str(caught.exception))


class TestCapabilities(GnomeShellTestCase):
    def test_capabilities_cover_window_control(self):
        for cap in (
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_ACTIVATE,
            Capability.WINDOW_MINIMIZE,
            Capability.WINDOW_PID,
            Capability.WINDOW_AT_POINT,
        ):
            with self.subTest(cap=cap):
                self.assertIn(cap, self.gui.capabilities)


class TestUnavailable(unittest.TestCase):
    def test_missing_pygobject_refuses_with_an_install_hint(self):
        with mock.patch.dict(sys.modules, {"gi": None}):
            from pyguitest.backends import gnomeshell

            with self.assertRaises(BackendUnavailable) as ctx:
                gnomeshell.GnomeShellBackend()
            self.assertIn("PyGObject", str(ctx.exception))

    def test_extension_not_running_is_reported_clearly(self):
        patcher = install_fake_gi()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import gnomeshell

        class BrokenProxy:
            def call_sync(self, *a, **kw):
                raise RuntimeError(
                    "GDBus.Error:org.freedesktop.DBus.Error.UnknownMethod"
                )

        with self.assertRaises(BackendUnavailable) as ctx:
            gnomeshell.GnomeShellBackend(proxy=BrokenProxy())
        message = str(ctx.exception)
        self.assertIn("not installed", message)
        self.assertIn("not enabled", message)
        # The third, easily-missed case: enabled but not loaded this session.
        self.assertIn("log out and back in", message)


class TestCallFailsAfterConstruction(GnomeShellTestCase):
    """Only __init__'s own probe used to be wrapped -- a later call was not.

    The extension can stop answering mid-session (disabled, or GNOME Shell
    restarted) after construction already succeeded; every _call()-backed
    method must still fail as BackendUnavailable, not a raw GLib.Error.
    """

    def test_a_call_that_fails_after_construction_is_wrapped(self):
        def call_sync(*a, **kw):
            raise RuntimeError("GDBus.Error:org.freedesktop.DBus.Error.NoReply")

        self.gui._proxy.call_sync = call_sync
        with self.assertRaises(BackendUnavailable):
            self.gui.windows()


class TestScreens(unittest.TestCase):
    """Outputs come from Mutter's DisplayConfig, not from the extension.

    The sizes are *derived* -- GetCurrentState reports the panel's pixel
    mode, and the logical monitor's scale and transform, separately -- so
    each arithmetic case gets its own test. Live cross-check on GNOME
    Shell 51: `screens()` reported 1920x1080 while the extension put a
    maximized window at (0, 32, 1920, 1048), i.e. 32 + 1048 = 1080
    exactly, which is the coordinate-space agreement these encode.
    """

    def _gui(self, display=None, **kwargs):
        display = FakeDisplayConfig(**kwargs) if display is None else display
        self.display = display
        patcher = install_fake_gi(display=display)
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import gnomeshell

        self.module = gnomeshell
        self.proxy = FakeProxy()
        return gnomeshell.GnomeShellBackend(proxy=self.proxy)

    def test_screen_info_is_declared(self):
        self.assertIn(Capability.SCREEN_INFO, self._gui().capabilities)

    def test_the_current_mode_is_the_size_reported(self):
        # Two modes are advertised and only one carries is-current; picking
        # the first (2560x1600) would be a plausible, wrong answer.
        (screen,) = self._gui().screens()
        self.assertEqual(screen.size, (1920, 1080))
        self.assertEqual(screen.name, "Virtual-1")
        self.assertEqual(screen.scale, 1.0)
        self.assertEqual(screen.index, 0)

    def test_desktop_region_is_the_logical_layout_from_its_normalised_corner(self):
        # What locate_image maps a match back through: answering None on a
        # scaled session made it read a device-pixel capture as logical
        # units, bringing a match back off by the scale. Mutter normalises
        # the layout to (0, 0), which is why the corner is not measured.
        gui = self._gui(
            monitors=[_monitor("DP-1", [_mode(2560, 1600, True)])],
            logical=[_logical(["DP-1"], scale=2.0)],
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 1280, 800))

    def test_desktop_region_spans_every_logical_monitor(self):
        gui = self._gui(
            monitors=[
                _monitor("DP-1", [_mode(1920, 1080, True)]),
                _monitor("DP-2", [_mode(1920, 1080, True)]),
            ],
            logical=[
                _logical(["DP-1"]),
                _logical(["DP-2"], x=1920, primary=False),
            ],
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 3840, 1080))

    def test_desktop_region_is_none_when_the_layout_cannot_be_read(self):
        # No PyGObject, no session bus, a reply this cannot unpack: the
        # identity reading stays rather than a guessed rectangle.
        gui = self._gui()
        # patch.object, not a bare assignment with an addCleanup that reads
        # the attribute *after* replacing it -- that restores the stand-in
        # and leaks "no layout" into every later test in this class, which
        # is exactly what it did before this comment existed.
        patcher = mock.patch.object(
            self.module.displayconfig, "layout_size", lambda: None
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertIsNone(gui.desktop_region())

    def test_a_fractional_scale_gives_the_logical_size(self):
        # The whole reason this reads logical monitors: under logical
        # layout mode the monitor occupies mode/scale units of the space
        # geometry() answers in, so reporting 2560x1600 here would put
        # screens() and geometry() in different coordinate systems.
        gui = self._gui(
            monitors=[_monitor("DP-1", [_mode(2560, 1600, True)])],
            logical=[_logical(["DP-1"], scale=1.25)],
        )
        (screen,) = gui.screens()
        self.assertEqual(screen.size, (2048, 1280))
        self.assertEqual(screen.scale, 1.25)

    def test_physical_layout_mode_does_not_divide(self):
        # layout-mode 2: the scale applies to rendering only, and the
        # monitor really does occupy its full pixel mode.
        gui = self._gui(
            monitors=[_monitor("DP-1", [_mode(2560, 1600, True)])],
            logical=[_logical(["DP-1"], scale=2.0)],
            layout_mode=2,
        )
        (screen,) = gui.screens()
        self.assertEqual(screen.size, (2560, 1600))

    def test_a_rotated_monitor_swaps_the_axes(self):
        for transform in (1, 3, 5, 7):
            with self.subTest(transform=transform):
                gui = self._gui(
                    monitors=[_monitor("DP-1", [_mode(1920, 1080, True)])],
                    logical=[_logical(["DP-1"], transform=transform)],
                )
                (screen,) = gui.screens()
                self.assertEqual(screen.size, (1080, 1920))

    def test_an_unrotated_transform_leaves_the_axes_alone(self):
        for transform in (0, 2, 4, 6):
            with self.subTest(transform=transform):
                gui = self._gui(
                    monitors=[_monitor("DP-1", [_mode(1920, 1080, True)])],
                    logical=[_logical(["DP-1"], transform=transform)],
                )
                (screen,) = gui.screens()
                self.assertEqual(screen.size, (1920, 1080))

    def test_a_mirrored_pair_is_one_screen(self):
        # Two panels, one logical monitor: one entry in the global
        # coordinate space, so one Screen, named after the first.
        gui = self._gui(
            monitors=[
                _monitor("DP-1", [_mode(1920, 1080, True)]),
                _monitor("HDMI-1", [_mode(1920, 1080, True)]),
            ],
            logical=[_logical(["DP-1", "HDMI-1"])],
        )
        (screen,) = gui.screens()
        self.assertEqual(screen.name, "DP-1")

    def test_a_panel_with_no_current_mode_is_skipped_and_indices_stay_dense(self):
        # Inventing a size for an output that reports none would be worse
        # than leaving it out; the survivors must still number from zero
        # without a gap, the way NiriBackend.screens() does.
        gui = self._gui(
            monitors=[
                _monitor("DP-1", [_mode(1920, 1080)]),  # nothing is-current
                _monitor("HDMI-1", [_mode(1280, 720, True)]),
            ],
            logical=[_logical(["DP-1"]), _logical(["HDMI-1"])],
        )
        (screen,) = gui.screens()
        self.assertEqual(
            (screen.index, screen.size, screen.name), (0, (1280, 720), "HDMI-1")
        )

    def test_the_extension_is_not_involved(self):
        # This is a Mutter call. Going through the extension's proxy would
        # work here and fail on any shell running an older copy of it.
        gui = self._gui()
        self.proxy.calls.clear()
        gui.screens()
        self.assertEqual(self.proxy.calls, [])
        self.assertEqual(self.display.calls, ["GetCurrentState"])

    def test_the_display_proxy_is_built_once_and_reused(self):
        # Built lazily, so a caller who never asks for outputs pays
        # nothing -- but not rebuilt per call either.
        gui = self._gui()
        gui.screens()
        gui.screens()
        self.assertEqual(self.display.calls, ["GetCurrentState"] * 2)

    def test_a_display_config_failure_is_a_typed_error(self):
        # Not a bare RuntimeError from inside GDBus: every other
        # unsupported operation here raises CapabilityUnsupported.
        gui = self._gui(fails=RuntimeError("GDBus.Error:ServiceUnknown"))
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.screens()
        self.assertIs(ctx.exception.capability, Capability.SCREEN_INFO)


class CapturingProxy(FakeProxy):
    """A FakeProxy whose extension implements CaptureWindow.

    Mirrors extension.js: id 0 is the capability probe, a relative path is
    refused because gnome-shell's working directory is not the caller's,
    and the reply is (ok, error) so the Python side can report why.
    """

    def __init__(self, windows=None, supported=True, missing=""):
        super().__init__(windows)
        self.supported = supported
        self.missing = missing
        self.written = []

    def _CaptureWindow(self, wid, path):
        if wid == 0:
            return FakeReply((self.supported, self.missing))
        if not self.supported:
            return FakeReply((False, f"this GNOME Shell lacks {self.missing}"))
        if not path or not path.startswith("/"):
            return FakeReply((False, f"path must be absolute, got {path!r}"))
        if self._index(wid) is None:
            return FakeReply((False, f"no window with id {wid}"))
        with open(path, "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\npretend pixels")
        self.written.append(path)
        return FakeReply((True, ""))


class TestCaptureCapabilityIsProbed(GnomeShellTestCase):
    """Whether the extension can capture is asked once, at construction.

    Two things can be absent independently -- an older extension with no
    CaptureWindow method, and a shell missing the Mutter APIs it needs --
    and discovering either when a screenshot was wanted, rather than when
    the backend was built, is the late failure capability negotiation
    exists to prevent.
    """

    def _backend(self, proxy):
        return self.module.GnomeShellBackend(proxy=proxy)

    def test_an_older_extension_simply_does_not_offer_it(self):
        # FakeProxy has no _CaptureWindow at all, which is what an
        # extension predating this feature looks like from here.
        gui = self._backend(FakeProxy())
        self.assertNotIn(Capability.WINDOW_CAPTURE, gui.capabilities)
        # And everything else still works.
        self.assertIn(Capability.WINDOW_LIST, gui.capabilities)

    def test_a_capable_extension_offers_it(self):
        gui = self._backend(CapturingProxy())
        self.assertIn(Capability.WINDOW_CAPTURE, gui.capabilities)

    def test_a_shell_missing_the_mutter_apis_does_not(self):
        gui = self._backend(
            CapturingProxy(supported=False, missing="Meta.WindowActor.get_image")
        )
        self.assertNotIn(Capability.WINDOW_CAPTURE, gui.capabilities)

    def test_the_probe_uses_id_zero_and_happens_once(self):
        proxy = CapturingProxy()
        self._backend(proxy)
        probes = [c for c in proxy.calls if c[0] == "CaptureWindow"]
        self.assertEqual(len(probes), 1)
        self.assertEqual(probes[0][1][0], 0)

    def test_screen_capture_is_never_claimed(self):
        # The extension captures a window's own actor; there is no
        # whole-screen method, so claiming it would promise nothing.
        gui = self._backend(CapturingProxy())
        self.assertNotIn(Capability.SCREEN_CAPTURE, gui.capabilities)


class TestCallTimeout(GnomeShellTestCase):
    """`_call` must never ask `call_sync` to wait forever.

    A local D-Bus call to this extension can hang indefinitely, live, if
    Mutter's own display/compositor state is not yet ready when it arrives
    -- confirmed with a bare `gdbus call`, so it is not specific to
    PyGObject or to this backend's own code. A bounded timeout turns that
    hang into a normal, catchable error instead of blocking construction
    forever. See _CALL_TIMEOUT_MS.
    """

    def test_call_sync_receives_the_bounded_timeout(self):
        seen = []
        real_call_sync = self.proxy.call_sync

        def spy(method, parameters, flags, timeout, cancellable):
            seen.append(timeout)
            return real_call_sync(method, parameters, flags, timeout, cancellable)

        self.proxy.call_sync = spy
        self.gui.windows()
        self.assertTrue(seen)
        self.assertTrue(all(t == self.module._CALL_TIMEOUT_MS for t in seen))
        self.assertNotEqual(-1, self.module._CALL_TIMEOUT_MS)


class TestCaptureWindow(GnomeShellTestCase):
    """The one prompt-free capture path on GNOME Wayland."""

    def setUp(self):
        super().setUp()
        self.proxy = CapturingProxy()
        self.gui = self.module.GnomeShellBackend(proxy=self.proxy)

    def _tempname(self):
        descriptor, path = tempfile.mkstemp(suffix=".png")
        os.close(descriptor)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        return path

    def test_it_writes_the_named_file_and_returns_the_path(self):
        path = self._tempname()
        window = self.gui.windows()[0]
        self.assertEqual(self.gui.capture(window=window, path=path), path)
        with open(path, "rb") as handle:
            self.assertTrue(handle.read().startswith(b"\x89PNG"))

    def test_a_relative_path_is_made_absolute_before_it_is_sent(self):
        # gnome-shell's working directory is not the caller's, so a
        # relative path would be written somewhere neither intended. The
        # extension refuses one; this makes sure nobody trips over that.
        window = self.gui.windows()[0]
        path = self.gui.capture(window=window, path="relative.png")
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        self.assertTrue(path.startswith("/"))
        self.assertEqual(self.proxy.written, [path])

    def test_a_temporary_path_is_allocated_when_none_is_given(self):
        window = self.gui.windows()[0]
        path = self.gui.capture(window=window)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        self.assertTrue(path.endswith(".png"))

    def test_the_whole_screen_is_refused_with_a_pointer_to_the_portal(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.gui.capture()
        self.assertIn("portalcapture", str(caught.exception))

    def test_a_region_is_refused_rather_than_read_window_relative(self):
        # Every other backend reads a region as screen-absolute; cropping
        # here would silently mean something else.
        window = self.gui.windows()[0]
        with self.assertRaises(ValueError):
            self.gui.capture(window=window, region=(0, 0, 10, 10))

    def test_a_window_that_is_gone_is_window_not_found(self):
        # As it is from every other call on this backend.
        with self.assertRaises(WindowNotFound) as caught:
            self.gui.capture(window=999, path=self._tempname())
        self.assertIn("no window with id 999", str(caught.exception))

    def test_the_extensions_own_reason_is_reported_on_failure(self):
        window = self.gui.windows()[0]
        with mock.patch.object(
            self.gui, "_call", side_effect=self._refusing(self.gui._call)
        ):
            with self.assertRaises(PyGUITestError) as caught:
                self.gui.capture(window=window, path=self._tempname())
        self.assertNotIsInstance(caught.exception, WindowNotFound)
        self.assertIn("disk full", str(caught.exception))

    @staticmethod
    def _refusing(real):
        def call(method, *arguments, **keywords):
            if method == "CaptureWindow":
                return (False, "disk full")
            return real(method, *arguments, **keywords)

        return call

    def test_capture_is_refused_when_the_extension_cannot_do_it(self):
        gui = self.module.GnomeShellBackend(
            proxy=CapturingProxy(supported=False, missing="Meta.WindowActor.get_image")
        )
        with self.assertRaises(CapabilityUnsupported):
            gui.capture(window=gui.windows()[0], path="/tmp/x.png")

    def test_the_error_says_the_extension_is_too_old(self):
        # "WINDOW_CAPTURE is unsupported on gnomeshell" points at neither
        # of the two causes, which need opposite fixes. This one is a
        # shell still running an older copy of the extension -- the
        # commonest case by far, because on Wayland gnome-shell cannot
        # reload in place and installing the files changes nothing until
        # the session restarts.
        gui = self.module.GnomeShellBackend(proxy=FakeProxy())
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.capture(window=1, path="/tmp/x.png")
        message = str(caught.exception)
        self.assertIn("no CaptureWindow method", message)
        self.assertIn("log out and back in", message)

    def test_the_error_names_the_missing_shell_api(self):
        # The other cause: extension current, shell too old.
        gui = self.module.GnomeShellBackend(
            proxy=CapturingProxy(supported=False, missing="Meta.WindowActor.get_image")
        )
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.capture(window=1, path="/tmp/x.png")
        self.assertIn("Meta.WindowActor.get_image", str(caught.exception))


class TestWindowEvents(GnomeShellTestCase):
    """window_events()/wait_for_window() against the fake main loop above.

    Not exercised against real gnome-shell or GLib -- same limitation the
    module docstring states for everything else here. FakeLoopDriver
    stands in for the event loop deterministically: a test scripts what
    "arrives" before consuming the generator, rather than anything actually
    running concurrently.
    """

    def test_yields_a_new_window_event(self):
        self.driver.scripted.append(("new", 3, "Terminal"))
        events = self.gui.window_events(timeout=1)
        event = next(events)
        self.assertEqual(event.change, "new")
        self.assertEqual(event.window.handle, 3)
        self.assertEqual(event.window.title, "Terminal")
        events.close()

    def test_close_event_carries_the_title_even_though_the_window_is_gone(self):
        # Regression risk: by the time a "close" signal reaches Python the
        # window is already gone from ListWindows, so there is nothing left
        # to look its title up against -- the extension must send it with
        # the event itself, not just the id.
        self.driver.scripted.append(("close", 1, "Editor"))
        event = next(self.gui.window_events(timeout=1))
        self.assertEqual(event.change, "close")
        self.assertEqual(event.window.title, "Editor")

    def test_multiple_events_are_each_yielded_in_order(self):
        self.driver.scripted.extend(
            [("new", 3, "Terminal"), ("title", 1, "Editor - modified")]
        )
        events = self.gui.window_events(timeout=1)
        first = next(events)
        second = next(events)
        self.assertEqual((first.change, first.window.title), ("new", "Terminal"))
        self.assertEqual(
            (second.change, second.window.title), ("title", "Editor - modified")
        )
        events.close()

    def test_unsubscribes_when_the_generator_is_closed(self):
        self.driver.scripted.append(("new", 3, "Terminal"))
        events = self.gui.window_events(timeout=1)
        next(events)
        events.close()
        self.assertEqual(len(self.connection.subscriptions), 0)
        self.assertEqual(len(self.connection.unsubscribed), 1)

    def test_a_timeout_with_nothing_arriving_ends_cleanly(self):
        # No scripted signal, so the driver fires the timeout callback
        # instead of delivering an event -- window_events() must end the
        # generator, not raise.
        self.assertEqual(list(self.gui.window_events(timeout=0.001)), [])

    def test_requires_window_events(self):
        gui = self.module.GnomeShellBackend(
            proxy=CapturingProxy(supported=False, missing="x")
        )
        with mock.patch.object(
            type(gui), "capabilities", new_callable=mock.PropertyMock
        ) as caps:
            caps.return_value = self.module.CapabilitySet(())
            with self.assertRaises(CapabilityUnsupported):
                list(gui.window_events(timeout=0.001))

    def test_wait_for_window_returns_an_existing_match_and_drops_the_watch(self):
        # Updated with the subscribe-then-scan fix: there *is* a
        # subscription now, established before the scan so a window opening
        # between the two is in one answer or the other -- and dropped
        # again on the early return, which is what leaves nothing behind.
        found = self.gui.wait_for_window("Edit")
        self.assertEqual(found.title, "Editor")
        self.assertEqual(self.connection.subscriptions, {})
        self.assertEqual(len(self.connection.unsubscribed), 1)

    def test_wait_for_window_subscribes_before_it_scans(self):
        # The gap: the scan came first and the subscription second, so a
        # window that opened in between was in neither -- not in the list
        # already read, and not in a subscription that did not yet exist --
        # and the call then waited out its whole timeout for a signal that
        # had been and gone.
        order = []
        subscribe = self.connection.signal_subscribe
        call_sync = self.proxy.call_sync

        def watch(*args, **kwargs):
            order.append("subscribe")
            return subscribe(*args, **kwargs)

        def call(method, *args, **kwargs):
            if method == "ListWindows":
                order.append("ListWindows")
            return call_sync(method, *args, **kwargs)

        self.connection.signal_subscribe = watch
        self.proxy.call_sync = call
        self.gui.wait_for_window("Nope", timeout=0.001)
        self.assertEqual(order[:2], ["subscribe", "ListWindows"])

    def test_the_public_call_subscribes_nothing_until_it_is_iterated(self):
        # The policy the public `window_events` keeps on every backend: a
        # generator function, so an iterator a caller takes and never reads
        # from holds no D-Bus match at all -- nothing to leak, and nothing
        # to release. `wait_for_window` is the only caller that needs the
        # match up front, and it uses the private pair.
        events = self.gui.window_events(timeout=1)
        events.close()
        self.assertEqual(self.connection.subscriptions, {})
        self.assertEqual(self.connection.unsubscribed, [])

    def test_a_started_generator_that_is_abandoned_unsubscribes(self):
        # Once it *has* been started the match exists, and closing or
        # dropping the iterator has to drop it. The stream is primed one
        # step before it is handed over, which is what arms its `finally`.
        self.driver.scripted.append(("new", 3, "Terminal"))
        events = self.gui.window_events(timeout=1)
        next(events)
        self.assertEqual(len(self.connection.subscriptions), 1)
        events.close()
        self.assertEqual(self.connection.subscriptions, {})
        self.assertEqual(len(self.connection.unsubscribed), 1)

    def test_the_loop_and_its_deadline_run_on_the_context_signals_arrive_on(self):
        # Gio dispatches a subscribed signal on whatever context was
        # thread-default when signal_subscribe was called. The loop ran on
        # the *global default* one and the deadline was added to it too, so
        # under a pushed context -- this package pushes one around every
        # asynchronous AT-SPI action -- nothing dispatched the signals at
        # all: a bounded wait returned no events and an unbounded one never
        # returned. Same fix KWinEventsBackend.window_events already has.
        self.assertIsNone(self.gui.wait_for_window("Nope", timeout=0.001))
        self.assertTrue(self.driver.contexts)
        for context in self.driver.contexts:
            self.assertIs(context, self.driver.thread_default)

    def test_the_deadline_source_is_destroyed_once_the_wait_is_over(self):
        self.assertIsNone(self.gui.wait_for_window("Nope", timeout=0.001))
        self.assertTrue(self.driver.sources)
        for source in self.driver.sources:
            self.assertTrue(
                source.destroyed, "the deadline outlived the wait it was bounding"
            )

    def test_wait_for_window_takes_the_last_of_several_same_titled_windows(self):
        # Session.find_window is find_windows(...)[-1] over this same
        # windows() list, so the first match is the wrong one: the two calls
        # would name different windows for one title.
        self.proxy.windows = [
            (1, 100, "Untitled Document", 0, 0, 800, 600, False, True),
            (2, 200, "Calculator", 800, 0, 400, 600, False, False),
            (3, 300, "Untitled Document", 0, 0, 800, 600, False, False),
        ]
        found = self.gui.wait_for_window("Untitled Document")
        # Window 1 is focused, so the ordering moves it last and the tail
        # names the top window -- which is exactly the window find_window
        # should hand back for an ambiguous title.
        self.assertEqual(found.handle, 1)
        self.assertEqual(self.connection.subscriptions, {})

    def test_wait_for_window_picks_up_a_new_matching_window(self):
        # The window is added to ListWindows as well as announced: a match is
        # now checked against the live list before it is returned, because an
        # event can describe a window that has already closed. See
        # `_still_open`.
        # Listed only from the second call on, so the initial scan misses it
        # and the match has to come from the event stream.
        self.proxy.arm_after_the_next_scan(appears=_TERMINAL)
        self.driver.scripted.append(("new", 3, "Terminal"))
        found = self.gui.wait_for_window("Term", timeout=1)
        self.assertEqual(found.title, "Terminal")

    def test_wait_for_window_ignores_a_close_event(self):
        self.proxy.arm_after_the_next_scan(appears=_TERMINAL)
        self.driver.scripted.extend([("close", 1, "Editor"), ("new", 3, "Terminal")])
        found = self.gui.wait_for_window("Terminal", timeout=1)
        self.assertEqual(found.title, "Terminal")

    def test_wait_for_window_keeps_waiting_past_an_already_closed_match(self):
        """From PR #91 review: an event can name a window that has gone.

        A dialog that takes a matching title and then closes before the scan
        still has its `title` signal queued ahead of its `close`, so the
        scan correctly omits it and the stream then handed it back --
        `geometry()` on the result raised `WindowNotFound`. The match is
        checked against the live list now, and a stale one is waited past
        rather than returned.
        """
        # Announced but never listed: the window closed before the scan.
        self.driver.scripted.append(("title", 3, "Terminal"))
        self.assertIsNone(self.gui.wait_for_window("Terminal", timeout=0.2))

    def test_a_later_live_match_is_still_returned_after_a_stale_one(self):
        # Waiting past the stale event must not cost the real one behind it.
        self.proxy.arm_after_the_next_scan(appears=_TERMINAL)
        self.driver.scripted.extend([("title", 9, "Terminal"), ("new", 3, "Terminal")])
        found = self.gui.wait_for_window("Terminal", timeout=1)
        self.assertEqual(found.handle, 3)

    def test_the_live_recheck_is_capped_at_the_remaining_wait(self):
        """From PR #91 review: the recheck must fit the caller's budget.

        It is a second synchronous call, and it used to go out carrying the
        module-wide `_CALL_TIMEOUT_MS`. Skipping it once the budget was
        spent was not enough: with any budget left at all, a shell slow to
        answer could overrun the documented timeout by most of five
        seconds.
        """
        self.proxy.arm_after_the_next_scan(appears=_TERMINAL)
        self.driver.scripted.append(("new", 3, "Terminal"))
        found = self.gui.wait_for_window("Term", timeout=0.4)
        self.assertEqual(found.title, "Terminal")
        # The scan goes out uncapped -- it runs before any of the budget is
        # spent -- and the recheck behind it is the capped one.
        recheck = [t for method, t in self.proxy.timeouts if method == "ListWindows"][
            -1
        ]
        self.assertLessEqual(recheck, 400)
        self.assertGreater(recheck, 0, "zero means `no timeout` to GDBus")

    def test_an_uncapped_wait_leaves_the_module_timeout_alone(self):
        # timeout=None is "wait as long as it takes", so there is no budget
        # to cap against and the call keeps the module-wide ceiling.
        self.proxy.arm_after_the_next_scan(appears=_TERMINAL)
        self.driver.scripted.append(("new", 3, "Terminal"))
        self.gui.wait_for_window("Term")
        recheck = [t for method, t in self.proxy.timeouts if method == "ListWindows"][
            -1
        ]
        from pyguitest.backends import gnomeshell

        self.assertEqual(recheck, gnomeshell._CALL_TIMEOUT_MS)

    def test_a_per_call_cap_can_only_shorten_the_module_timeout(self):
        # A caller working to a longer deadline than the module ceiling
        # does not get to raise it.
        from pyguitest.backends import gnomeshell

        self.gui._list_windows(timeout_ms=99999)
        self.assertEqual(
            self.proxy.timeouts[-1], ("ListWindows", gnomeshell._CALL_TIMEOUT_MS)
        )

    def test_a_recheck_that_cannot_answer_returns_the_window(self):
        """An unverifiable recheck must not raise out of the wait.

        A capped call that does not answer leaves the question open. That
        is where this stood before the recheck existed -- the event was
        taken at its word -- and the caller's own next call still reports a
        shell that is genuinely gone. Raising from a wait documented to
        answer within its timeout would be the worse of the two.
        """
        # The scan still answers; only the recheck behind it fails.
        self.proxy.arm_after_the_next_scan(list_fails=True)
        self.driver.scripted.append(("new", 3, "Terminal"))
        found = self.gui.wait_for_window("Term", timeout=0.4)
        self.assertEqual(found.title, "Terminal")

    def test_wait_for_window_times_out_to_none(self):
        self.assertIsNone(self.gui.wait_for_window("Nope", timeout=0.001))


class TestWindowEventsWithNoContextPushed(unittest.TestCase):
    """The ordinary case: nothing has pushed a thread-default context.

    `get_thread_default` answers None there, and Gio delivers on the
    global default one -- which is then what the loop and its deadline
    have to use. The pushed case is TestWindowEvents' own subject.
    """

    def setUp(self):
        self.connection = FakeConnection()
        self.driver = FakeLoopDriver(self.connection, pushed=False)
        patcher = install_fake_gi(driver=self.driver)
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import gnomeshell

        self.proxy = FakeProxy(connection=self.connection)
        self.gui = gnomeshell.GnomeShellBackend(proxy=self.proxy)

    def test_the_global_default_context_is_used(self):
        self.assertIsNone(self.gui.wait_for_window("Nope", timeout=0.001))
        self.assertTrue(self.driver.contexts)
        for context in self.driver.contexts:
            self.assertIs(context, self.driver.global_default)

    def test_events_still_arrive(self):
        # Listed as well as announced: a match is checked against the live
        # window list before being returned -- see `_still_open`.
        # Listed only from the second call on, so the initial scan misses it
        # and the match has to come from the event stream.
        self.proxy.arm_after_the_next_scan(appears=_TERMINAL)
        self.driver.scripted.append(("new", 3, "Terminal"))
        found = self.gui.wait_for_window("Term", timeout=1)
        self.assertEqual(found.title, "Terminal")


class TestSafeWrite(unittest.TestCase):
    """The extension's PNG write path, run through gjs.

    `safewrite.js` is the answer to a review finding: `CaptureWindow` takes
    its destination from the caller and checks only that the path is
    absolute, and both PNG writers open that path following symlinks -- so a
    path naming a link had its target overwritten, by gnome-shell, for
    whatever could reach the session bus. The write now goes to a randomly
    named mode-0600 file beside the destination and is renamed over it.

    Driven as one subprocess rather than a test per check. The assertions are
    about Gio and GLib behaviour, which is what has to be exercised in gjs;
    re-expressing each one here would mean a Python test that asserts
    something Python never did. The JS prints a line per check, and those
    lines are attached to the failure so the report names which one broke.

    Skipped without gjs, the way the image tests skip without ImageMagick:
    gjs ships with gnome-shell and GNOME-adjacent desktops but is not a
    dependency of this package, and a developer on KDE or Windows should not
    see a failure for it. It is present on the `compositor` CI job, which is
    where this matters.

    Skipped again when the extension source is simply not there. That is the
    normal state of an installed copy, not a fault: MANIFEST.in ships only
    the extension's README, deliberately, because the extension is installed
    by hand into gnome-shell rather than by pip -- so the suite run against
    the built sdist (see scripts/pre-commit-test.sh) has no JavaScript to
    test. Asserting the file exists instead of skipping is what made that run
    red, which is the inverse of the packaging decision.
    """

    SCRIPT = (
        pathlib.Path(__file__).resolve().parent.parent
        / "gnome-shell-extension"
        / "safewrite-test.js"
    )

    def setUp(self):
        if not self.SCRIPT.is_file():
            self.skipTest(
                "the extension source is not in this tree -- expected when "
                "running against an installed copy or the sdist, which ships "
                "only the extension's README (see MANIFEST.in)"
            )

    def test_the_gjs_suite_passes(self):
        if shutil.which("gjs") is None:
            self.skipTest("gjs is not installed; see TestSafeWrite's docstring")
        # No `cwd`: the script imports `safewrite.js` with a relative
        # specifier, and ESM resolves those against the importing module's
        # own URL rather than the working directory -- confirmed by running
        # it from /, /tmp and $HOME. Passing one would imply a dependency
        # that is not there.
        done = subprocess.run(
            ["gjs", "-m", str(self.SCRIPT)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            done.returncode,
            0,
            f"safewrite-test.js failed\n--- stdout ---\n{done.stdout}\n"
            f"--- stderr ---\n{done.stderr}",
        )
        # A gjs that exits 0 having run nothing would otherwise pass: the
        # script's own summary is the proof it got to the end.
        self.assertIn("all checks passed", done.stdout, done.stdout)

    def test_the_test_script_is_not_installed_into_the_shell(self):
        """Both install routes copy `$UUID/*.js`; a test must not ride along."""
        extension_dir = self.SCRIPT.parent / "pyguitest-window-control@pyguitest.local"
        shipped = sorted(p.name for p in extension_dir.glob("*.js"))
        self.assertEqual(shipped, ["extension.js", "safewrite.js"])


if __name__ == "__main__":
    unittest.main()
