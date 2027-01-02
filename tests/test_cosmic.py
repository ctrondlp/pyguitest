"""The COSMIC window backend, driven over a socketpair against a scripted compositor.

The risk here is the Wayland wire format: a hand-rolled client has no library
to catch a wrong opcode, a wrong word count, or a misaligned string. The fake
compositor below re-encodes its own messages from the same specification, so a
bug in the client's encoder would not be masked by a matching bug in the test
-- the test's bytes are written independently and the client must parse them.
"""

import os
import sys
import unittest

if sys.platform == "win32":  # pragma: no cover - platform guard
    raise unittest.SkipTest(
        "COSMIC's window protocols are spoken over AF_UNIX sockets, which "
        "this platform's socket module does not define"
    )

import socket
import struct
import warnings
from types import SimpleNamespace
from unittest import mock

from pyguitest.backends import cosmic as cosmic_module
from pyguitest.backends.base import Window
from pyguitest.backends.cosmic import (
    _STATE_ACTIVATED,
    _ZXDG_OUT_LOGICAL_POSITION,
    _ZXDG_OUT_LOGICAL_SIZE,
    CosmicBackend,
    HandshakeRefusalWarning,
    _bgr_rows,
    _CosmicConnection,
    _crop_bgra,
    _Output,
    _Toplevel,
    connect_cosmic,
)
from pyguitest.backends.windows import for_compositor
from pyguitest.capabilities import Capability, CapabilitySet
from pyguitest.errors import (
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PyGUITestError,
    WindowNotFound,
)
from pyguitest.png import png_size
from pyguitest.session import Compositor

# Object ids, traced through the client's deterministic allocation order:
#   registry=2, first callback=3, info=4, manager=5, list=6, seat=7,
#   wl_output=8, second callback=9, cosmic handle=10, third callback=11.
REGISTRY = 2
INFO = 4
MANAGER = 5
LIST = 6
SEAT = 7
WOUT = 8
COSMIC_HANDLE = 10

# Server-allocated ids (high bit set, per the wire spec's object-id split).
FOREIGN = 0xFF000001


def _pad(length):
    return (4 - (length & 3)) & 3


def _payload(*fields):
    """Encode just a message body -- what a `_handle_*` method is handed.

    The same encoder `_msg` uses, split out so a handler can be exercised
    directly without a socket or a header in front of it.
    """
    body = bytearray()
    for kind, value in fields:
        if kind in ("u", "o", "n"):
            body += struct.pack("<I", value)
        elif kind == "i":
            body += struct.pack("<i", value)
        elif kind == "s":
            raw = value.encode() + b"\0"
            body += struct.pack("<I", len(raw)) + raw + b"\0" * _pad(len(raw))
        elif kind == "a":
            body += struct.pack("<I", len(value)) + value + b"\0" * _pad(len(value))
        else:
            raise AssertionError(f"bad field kind {kind!r}")
    return bytes(body)


def _msg(object_id, opcode, *fields):
    """Encode one Wayland message, independently of the code under test."""
    body = bytearray(_payload(*fields))
    size = 8 + len(body)
    return struct.pack("<II", object_id, (size << 16) | opcode) + bytes(body)


def _u32s(*values):
    return struct.pack("<" + "I" * len(values), *values)


def _done(callback_id):
    return _msg(callback_id, 0, ("u", 0))


def _handshake_script():
    """The compositor's side of one full handshake, one window, one geometry.

    Order mirrors the client's round-trips: registry globals first, then the
    foreign toplevel and its title/app_id, then the bound wl_output's own
    geometry (with mode, scale and done, which the client reads and discards),
    each flushed by its own callback `done`. The cosmic handle's state and
    geometry then arrive on the refresh cycle, *after* the callbacks -- which
    is exactly what the bounded drain waits for.
    """
    out = bytearray()
    out += _msg(REGISTRY, 0, ("u", 1), ("s", "zcosmic_toplevel_info_v1"), ("u", 3))
    out += _msg(REGISTRY, 0, ("u", 2), ("s", "zcosmic_toplevel_manager_v1"), ("u", 4))
    out += _msg(REGISTRY, 0, ("u", 3), ("s", "ext_foreign_toplevel_list_v1"), ("u", 1))
    out += _msg(REGISTRY, 0, ("u", 4), ("s", "wl_seat"), ("u", 9))
    out += _msg(REGISTRY, 0, ("u", 5), ("s", "wl_output"), ("u", 4))
    out += _done(3)
    out += _msg(LIST, 0, ("u", FOREIGN))
    out += _msg(FOREIGN, 2, ("s", "Editor"))
    out += _msg(FOREIGN, 3, ("s", "org.editor"))
    out += _msg(FOREIGN, 1)  # done
    out += _msg(
        WOUT,
        0,
        ("i", 100),
        ("i", 50),
        ("i", 0),
        ("i", 0),
        ("i", 0),
        ("s", "make"),
        ("s", "model"),
        ("i", 0),
    )  # wl_output.geometry: origin (100, 50)
    out += _msg(WOUT, 1, ("u", 3), ("i", 1920), ("i", 1080), ("i", 60000))  # mode
    out += _msg(WOUT, 3, ("i", 1))  # scale
    out += _msg(WOUT, 2)  # done
    out += _done(9)
    out += _done(11)
    out += _msg(COSMIC_HANDLE, 8, ("a", _u32s(2)))  # state: activated
    out += _msg(
        COSMIC_HANDLE, 9, ("u", WOUT), ("i", 10), ("i", 20), ("i", 800), ("i", 600)
    )  # geometry, output-relative (10, 20) -> absolute (110, 70)
    return bytes(out)


def _recv_all(sock, timeout=0.2):
    """Read everything the client has sent so far, once it goes quiet."""
    sock.settimeout(timeout)
    data = b""
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    except TimeoutError:
        pass
    return data


def _deliver(backend, object_id, opcode, *fields):
    """Dispatch one compositor message straight into the client's handler.

    Encoded by `_msg`, the test's own independent encoder, then handed to
    `_handle` with the header stripped -- which is where `_recv_message`
    hands every real message anyway. Written to the handler rather than to
    the socket because `_make_backend` queues spare `done` callbacks behind
    the handshake: a test cannot say how many of them an earlier call
    consumed, so it cannot say how many reads its own appended message sits
    behind, and reading far enough to find it starves the *next* call of the
    callback it waits for.
    """
    raw = _msg(object_id, opcode, *fields)
    backend._conn._handle(object_id, opcode, raw[8:])


def _make_backend(test, done_count=8):
    """A CosmicBackend over a socketpair, pre-fed the handshake plus spare `done`s.

    The spare `done`s give each read method a callback to complete against.
    """
    server, client = socket.socketpair()
    client.settimeout(2.0)
    script = _handshake_script()
    for i in range(done_count):
        script += _done(12 + i)
    server.sendall(script)
    backend = CosmicBackend(_CosmicConnection(client))
    test.addCleanup(server.close)
    test.addCleanup(backend.close)
    return backend, server


class TestCosmicBackend(unittest.TestCase):
    """The backend contract, exercised against the scripted compositor."""

    def test_windows_lists_titles_and_app_ids(self):
        backend, _ = _make_backend(self)
        windows = backend.windows()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].title, "Editor")
        self.assertEqual(windows[0].app_id, "org.editor")

    def test_active_window_is_the_activated_one(self):
        backend, _ = _make_backend(self)
        active = backend.active_window()
        self.assertIsNotNone(active)
        self.assertEqual(active.title, "Editor")

    def test_geometry_returns_the_last_geometry_event(self):
        backend, _ = _make_backend(self)
        window = backend.windows()[0]
        self.assertEqual(backend.geometry(window), (110, 70, 800, 600))

    def test_is_window_viewable_is_true_when_not_minimized(self):
        backend, _ = _make_backend(self)
        window = backend.windows()[0]
        self.assertTrue(backend.is_window_viewable(window))

    def test_window_at_hit_tests_geometry(self):
        backend, _ = _make_backend(self)
        self.assertIsNotNone(backend.window_at(200, 150))
        self.assertIsNone(backend.window_at(5000, 5000))

    def test_geometry_for_unknown_handle_raises(self):
        backend, _ = _make_backend(self)
        with self.assertRaises(WindowNotFound):
            backend.geometry(type("W", (), {"handle": 0xDEAD, "backend": backend})())

    def test_a_monitor_plugged_in_later_is_bound_and_reported(self):
        backend, server = _make_backend(self)
        before = {s.name for s in backend.screens()}
        _recv_all(server)
        _deliver(backend, REGISTRY, 0, ("u", 40), ("s", "wl_output"), ("u", 4))
        (new,) = set(backend._conn._outputs) - {WOUT}
        self.assertIn(
            _msg(REGISTRY, 0, ("u", 40), ("s", "wl_output"), ("u", 4), ("n", new)),
            _recv_all(server),
        )
        _deliver(backend, new, 1, ("u", 1), ("i", 1280), ("i", 720), ("i", 60000))
        self.assertEqual(len(backend.screens()), len(before) + 1)
        self.assertIn(1280, [s.width for s in backend.screens()])

    def test_an_unplugged_monitor_is_forgotten(self):
        backend, _ = _make_backend(self)
        self.assertEqual(len(backend.screens()), 1)
        # Registry removals name the global, 5 in the handshake, not the object.
        _deliver(backend, REGISTRY, 1, ("u", 5))
        self.assertEqual(backend._conn._outputs, {})
        self.assertEqual(
            [t.outputs for t in backend._conn._toplevels.values()], [set()]
        )

    def test_a_closed_windows_handles_are_destroyed(self):
        backend, server = _make_backend(self)
        backend.windows()
        _recv_all(server)
        _deliver(backend, FOREIGN, 0)
        self.assertEqual(backend.windows(), [])
        sent = _recv_all(server)
        self.assertIn(_msg(COSMIC_HANDLE, 0), sent)
        self.assertIn(_msg(FOREIGN, 0), sent)
        self.assertEqual(backend._conn._toplevels, {})
        self.assertEqual(backend._conn._cosmic_handle, {})

    def test_a_close_nobody_has_read_yet_keeps_its_window(self):
        backend, _ = _make_backend(self)
        backend._conn._subscribe()
        _deliver(backend, FOREIGN, 0)
        backend.windows()
        self.assertEqual(
            [e.window.title for e in backend.window_events(timeout=0)], ["Editor"]
        )

    def test_activate_sends_the_management_request(self):
        backend, server = _make_backend(self)
        window = backend.windows()[0]
        backend.activate_window(window)
        self.assertIn(
            _msg(MANAGER, 2, ("o", COSMIC_HANDLE), ("o", SEAT)), _recv_all(server)
        )

    def test_minimize_sends_set_minimized(self):
        backend, server = _make_backend(self)
        window = backend.windows()[0]
        backend.minimize_window(window)
        self.assertIn(_msg(MANAGER, 5, ("o", COSMIC_HANDLE)), _recv_all(server))

    def test_restore_sends_unset_minimized(self):
        backend, server = _make_backend(self)
        window = backend.windows()[0]
        backend.minimize_window(window, minimized=False)
        self.assertIn(_msg(MANAGER, 6, ("o", COSMIC_HANDLE)), _recv_all(server))

    def test_maximize_sends_set_and_unset(self):
        # Opcodes 3 and 4 per the protocol XML, between activate=2 and
        # set_minimized=5.
        backend, server = _make_backend(self)
        window = backend.windows()[0]
        backend.maximize_window(window)
        backend.maximize_window(window, maximized=False)
        sent = _recv_all(server)
        self.assertIn(_msg(MANAGER, 3, ("o", COSMIC_HANDLE)), sent)
        self.assertIn(_msg(MANAGER, 4, ("o", COSMIC_HANDLE)), sent)

    def test_is_window_maximized_reads_the_state_array(self):
        backend, _ = _make_backend(self)
        window = backend.windows()[0]
        self.assertFalse(backend.is_window_maximized(window))
        _deliver(backend, COSMIC_HANDLE, 8, ("a", _u32s(0)))  # maximized
        self.assertTrue(backend.is_window_maximized(window))

    def test_is_window_maximized_drains_the_socket_first(self):
        # Pins the _refresh() call _deliver cannot see (it hands events
        # straight to the handler, bypassing the socket): measured live on
        # COSMIC, the maximize visibly took while a poll of this read
        # answered False for as long as nothing drained the pushed state
        # event. Without this pin, removing the _refresh() stays green.
        backend, _ = _make_backend(self)
        window = backend.windows()[0]
        calls = []
        original = backend._refresh

        def counting():
            calls.append(1)
            return original()

        backend._refresh = counting
        backend.is_window_maximized(window)
        self.assertEqual(len(calls), 1)

    def test_is_window_viewable_drains_the_socket_first(self):
        # The sibling read has the same push-then-drain dependency.
        backend, _ = _make_backend(self)
        window = backend.windows()[0]
        calls = []
        original = backend._refresh

        def counting():
            calls.append(1)
            return original()

        backend._refresh = counting
        backend.is_window_viewable(window)
        self.assertEqual(len(calls), 1)

    def test_close_sends_the_manager_close_request(self):
        # Opcode 1 on zcosmic_toplevel_manager_v1 -- destroy=0, close=1,
        # activate=2 per the protocol XML -- which the compositor forwards
        # to the client as an ordinary xdg close.
        backend, server = _make_backend(self)
        window = backend.windows()[0]
        backend.close_window(window)
        self.assertIn(_msg(MANAGER, 1, ("o", COSMIC_HANDLE)), _recv_all(server))

    def test_cosmic_of_binds_an_unbound_handle_via_one_sync(self):
        # A window from the event path has a toplevel whose management handle
        # is not bound yet (cosmic is None). _cosmic_of must trigger one sync
        # -- which binds it -- rather than raise WindowNotFound for a window
        # that is open and listed.
        backend, _ = _make_backend(self)
        handle = 0xFF000050
        toplevel = _Toplevel(backend._conn._outputs)
        backend._conn._toplevels[handle] = toplevel
        window = backend._window(handle, toplevel)
        self.assertIsNone(toplevel.cosmic)

        def bind():
            toplevel.cosmic = 4242

        with mock.patch.object(backend, "_refresh", side_effect=bind) as refresh:
            self.assertEqual(backend._cosmic_of(window), 4242)
        refresh.assert_called_once_with()

    def test_cosmic_of_still_raises_when_a_sync_cannot_bind(self):
        # A genuinely gone window has no handle even after the sync, and must
        # stay a WindowNotFound rather than loop or succeed.
        backend, _ = _make_backend(self)
        handle = 0xFF000051
        toplevel = _Toplevel(backend._conn._outputs)
        backend._conn._toplevels[handle] = toplevel
        window = backend._window(handle, toplevel)
        with mock.patch.object(backend, "_refresh") as refresh:
            with self.assertRaises(WindowNotFound):
                backend._cosmic_of(window)
        refresh.assert_called_once_with()


class TestOutputOriginChangesAfterTheGeometry(unittest.TestCase):
    """A window's rectangle follows its output when the output moves.

    `wl_output.geometry` is re-sent whenever an output's properties change, so
    moving a monitor in the display settings, or a hotplug that re-lays-out
    the desktop, moves every window on it without any toplevel saying so.
    Adding the origin once, when the toplevel geometry arrived, left the
    cached answer offset by the difference for the rest of the session -- and
    that rectangle is what `window_at` hit-tests and what `click_element`
    aims at, so it reads as clicks landing in the wrong place.
    """

    def test_a_later_output_move_moves_the_window_with_it(self):
        backend, _ = _make_backend(self)
        window = backend.windows()[0]
        self.assertEqual(backend.geometry(window), (110, 70, 800, 600))
        # The same output, re-announced 300px to the right and 25px down.
        _deliver(
            backend,
            WOUT,
            0,
            ("i", 400),
            ("i", 75),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("s", "make"),
            ("s", "model"),
            ("i", 0),
        )
        # The toplevel never said anything; its rectangle moved anyway.
        self.assertEqual(backend.geometry(window), (410, 95, 800, 600))

    def test_window_at_hit_tests_the_moved_rectangle(self):
        backend, _ = _make_backend(self)
        self.assertIsNotNone(backend.window_at(200, 150))
        _deliver(
            backend,
            WOUT,
            0,
            ("i", 1100),
            ("i", 50),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("s", "make"),
            ("s", "model"),
            ("i", 0),
        )
        self.assertIsNone(backend.window_at(200, 150))
        self.assertIsNotNone(backend.window_at(1200, 150))


class TestProtocolErrorsReachTheCaller(unittest.TestCase):
    """`wl_display.error` is the compositor's last word, not noise.

    Messages addressed to `wl_display` used to fall off the end of `_handle`
    unread, so the object, the code and the compositor's own sentence were all
    dropped -- and because nothing on the connection is answered after an
    error, the failure surfaced at the next read as the generic
    "the compositor closed the connection".
    """

    def test_the_error_message_is_raised_rather_than_discarded(self):
        backend, _ = _make_backend(self)
        with self.assertRaises(PyGUITestError) as caught:
            _deliver(
                backend,
                1,  # wl_display's fixed object id
                0,  # wl_display.error
                ("o", INFO),
                ("u", 7),
                ("s", "invalid method 9, object zcosmic_toplevel_info_v1"),
            )
        self.assertIn("invalid method 9", str(caught.exception))
        self.assertIn("code 7", str(caught.exception))

    def test_an_unrelated_display_event_is_ignored(self):
        # delete_id is ordinary bookkeeping; ids are never reused here.
        backend, _ = _make_backend(self)
        _deliver(backend, 1, 1, ("u", 11))  # wl_display.delete_id, must not raise


class TestConnectCosmic(unittest.TestCase):
    """The factory's no-backend answers, and its wiring into for_compositor."""

    def test_no_runtime_dir_returns_none(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(connect_cosmic())

    def test_no_socket_returns_none(self):
        env = {"XDG_RUNTIME_DIR": "/nonexistent", "WAYLAND_DISPLAY": "wayland-0"}
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertIsNone(connect_cosmic())

    def test_for_compositor_routes_cosmic(self):
        with mock.patch("pyguitest.backends.cosmic.connect_cosmic") as connect:
            connect.return_value = object()
            backend = for_compositor(Compositor.COSMIC)
            self.assertIs(backend, connect.return_value)
            connect.assert_called_once_with()

    def test_for_compositor_returns_none_on_connection_failure(self):
        with mock.patch(
            "pyguitest.backends.cosmic.connect_cosmic", side_effect=OSError
        ):
            self.assertIsNone(for_compositor(Compositor.COSMIC))

    def test_a_handshake_protocol_error_is_no_backend_not_a_crash(self):
        # `_handle_display` turns `wl_display.error` into a PyGUITestError --
        # the right loud answer on an established connection, and one the
        # except tuple here used to let escape: `connect()`'s best-effort
        # probe crashed on it, and the socket was left open on the way out.
        # The compositor's own sentence survives as a warning.
        fake_sock = mock.Mock()
        env = {"XDG_RUNTIME_DIR": "/run/user/1000", "WAYLAND_DISPLAY": "wayland-0"}
        with (
            mock.patch.dict("os.environ", env, clear=True),
            mock.patch("pyguitest.backends.cosmic.os.path.exists", return_value=True),
            mock.patch(
                "pyguitest.backends.cosmic.socket.socket",
                return_value=fake_sock,
            ),
            mock.patch(
                "pyguitest.backends.cosmic._CosmicConnection",
                side_effect=PyGUITestError("cosmic-comp refused this client"),
            ),
            self.assertWarns(HandshakeRefusalWarning) as caught,
        ):
            self.assertIsNone(connect_cosmic())
        fake_sock.close.assert_called_once()
        self.assertIn("refused this client", str(caught.warning))

    def test_the_refusal_warning_never_crashes_the_probe(self):
        # pytest suites routinely run with warnings-as-errors; the probe's
        # never-crash contract must survive that filter too, or the error
        # filter quietly brings back the pre-fix crash.
        fake_sock = mock.Mock()
        env = {"XDG_RUNTIME_DIR": "/run/user/1000", "WAYLAND_DISPLAY": "wayland-0"}
        with (
            mock.patch.dict("os.environ", env, clear=True),
            mock.patch("pyguitest.backends.cosmic.os.path.exists", return_value=True),
            mock.patch(
                "pyguitest.backends.cosmic.socket.socket",
                return_value=fake_sock,
            ),
            mock.patch(
                "pyguitest.backends.cosmic._CosmicConnection",
                side_effect=PyGUITestError("cosmic-comp refused this client"),
            ),
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("error")
            self.assertIsNone(connect_cosmic())
        fake_sock.close.assert_called_once()


class TestACaptureSessionThatStopsIsReported(unittest.TestCase):
    """`stopped` (session event 5) must end the wait, not fall through it.

    The session can stop before it ever offers a buffer format -- the
    protocol names the capture source being destroyed as one reason, which
    is just `capture(window=...)` on a window that closes as the grab
    starts. No frame object exists yet at that point, so the frame's own
    `failed` event cannot carry the news: unhandled, the negotiation loop
    waited for a message that was never coming and surfaced ten seconds
    later as a bare socket timeout naming nothing.
    """

    def _stopping_connection(self, before=()):
        """A real connection whose next events are `before` then `stopped`.

        The session's object id is whatever the real allocator hands out, so
        the script is built lazily: by the time `_recv_message` is first
        called, `_capture_frame` has already allocated it.
        """
        backend, _server = _make_backend(self)
        conn = backend._conn
        allocated = []
        real_allocate = conn._allocate

        def allocate(interface):
            object_id = real_allocate(interface)
            allocated.append(object_id)
            return object_id

        queued = list(before)
        reads = []

        def recv():
            # The session is the most recent allocation: `_capture_frame`
            # allocates it before reading anything.
            session = allocated[-1]
            reads.append(session)
            if len(reads) > len(queued) + 4:
                raise AssertionError(
                    "the loop kept reading past `stopped` -- it was ignored"
                )
            if queued:
                opcode, payload = queued.pop(0)
                return (session, opcode, payload)
            return (session, 5, b"")  # stopped

        conn._allocate = allocate
        conn._recv_message = recv
        return conn

    def test_stopped_before_done_raises_instead_of_waiting(self):
        conn = self._stopping_connection()
        with self.assertRaises(OSError) as ctx:
            conn._capture_frame(conn._allocate("ext_image_capture_source_v1"))
        self.assertIn("ended the capture session", str(ctx.exception))
        self.assertNotIn("timed out", str(ctx.exception))

    def test_stopped_after_a_partial_offer_still_raises(self):
        # buffer_size and shm_format having arrived is not enough: without
        # `done` there is no agreed format, and the old code would wait.
        offer = [
            (0, struct.pack("<II", 100, 50)),  # buffer_size
            (1, struct.pack("<I", 0x34324241)),  # shm_format ABGR8888
        ]
        conn = self._stopping_connection(before=offer)
        with self.assertRaises(OSError) as ctx:
            conn._capture_frame(conn._allocate("ext_image_capture_source_v1"))
        self.assertIn("most likely went away", str(ctx.exception))


class TestCaptureHelpers(unittest.TestCase):
    """The pixel shuffles the capture path depends on, in isolation.

    The capture flow itself is live-verified (probe 7 against a real COSMIC
    desktop); these pin the two pure functions that turn the compositor's
    BGR-order buffer into a PNG, which a live run cannot easily prove are
    colour-correct.
    """

    def test_bgr_rows_reorders_each_pixel_to_rgb(self):
        # Two pixels: (R=10,G=20,B=30) then (R=40,G=50,B=60).
        raw = bytes([10, 20, 30, 0xFF, 40, 50, 60, 0x00])
        self.assertEqual(list(_bgr_rows(raw, 2, 1)), [bytes([10, 20, 30, 40, 50, 60])])

    def test_crop_extracts_the_rectangle(self):
        # 2x2 pixels of [R, G, B, X]; take the bottom-right 1x1.
        raw = bytes([1, 2, 3, 0, 4, 5, 6, 0, 7, 8, 9, 0, 10, 11, 12, 0])
        self.assertEqual(_crop_bgra(raw, 2, 2, 1, 1, 1, 1), bytes([10, 11, 12, 0]))

    def test_crop_rejects_a_rectangle_outside_the_buffer(self):
        with self.assertRaises(CapabilityUnsupported):
            _crop_bgra(b"\0" * 16, 2, 2, 1, 1, 2, 1)


class TestCaptureCapabilities(unittest.TestCase):
    """Capture is claimed only when the copy-capture globals were bound."""

    def _backend(self, **attrs):
        state = {
            "_capture_mgr": 0,
            "_shm": 0,
            "_output_capture_mgr": 0,
            "_toplevel_capture_mgr": 0,
            "_outputs": {},
        }
        state.update(attrs)
        return CosmicBackend(mock.Mock(**state))

    def test_capture_is_claimed_when_the_globals_exist(self):
        backend = self._backend(
            _capture_mgr=1,
            _shm=1,
            _output_capture_mgr=1,
            _toplevel_capture_mgr=1,
            _outputs={1: (0, 0)},
        )
        self.assertIn(Capability.SCREEN_CAPTURE, backend.capabilities)
        self.assertIn(Capability.WINDOW_CAPTURE, backend.capabilities)

    def test_capture_is_not_claimed_without_them(self):
        backend = self._backend()
        self.assertNotIn(Capability.SCREEN_CAPTURE, backend.capabilities)
        self.assertNotIn(Capability.WINDOW_CAPTURE, backend.capabilities)

    def test_screen_capture_needs_an_output(self):
        backend = self._backend(
            _capture_mgr=1, _shm=1, _output_capture_mgr=1, _toplevel_capture_mgr=1
        )
        self.assertNotIn(Capability.SCREEN_CAPTURE, backend.capabilities)
        self.assertIn(Capability.WINDOW_CAPTURE, backend.capabilities)


def _output(x, y, width, height, scale=1, logical=None):
    """A real _Output record: x/y logical origin, width/height physical mode.

    Real rather than a Mock because the region math divides the physical mode
    size by `scale` to get the logical size, and that arithmetic lives on
    `_Output` itself -- a Mock's auto-created attributes would silently stand
    in for the quantity under test.

    `logical` is what `xdg_output.logical_size` reported, or None for a
    compositor that offers no `zxdg_output_manager_v1` -- the two paths
    `logical_width` chooses between.
    """
    out = _Output()
    out.x, out.y, out.width, out.height, out.scale = x, y, width, height, scale
    out.logical = logical
    return out


class TestOutputForRegion(unittest.TestCase):
    """capture() picks the output a region actually lands on, not just the first."""

    def test_picks_the_output_that_contains_the_region(self):
        conn = mock.Mock(
            _outputs={
                1: _output(0, 0, 1280, 800),
                2: _output(1280, 0, 1920, 1080),
            }
        )
        backend = CosmicBackend(conn)
        self.assertEqual(
            backend._output_for_region((1280, 10, 100, 100)),
            (2, (1280, 10, 100, 100)),
        )
        self.assertEqual(
            backend._output_for_region((10, 10, 100, 100)),
            (1, (10, 10, 100, 100)),
        )

    def test_one_pixel_of_covering_overhang_is_fitted_to_the_output(self):
        # check_region covers fractional coordinates outward, so an
        # edge-flush region legitimately lands one pixel past the output;
        # the shared fit hands back the visible rectangle instead of
        # refusing the capture the covering exists to serve.
        conn = mock.Mock(_outputs={1: _output(0, 0, 1280, 800)})
        backend = CosmicBackend(conn)
        self.assertEqual(
            backend._output_for_region((1200, 10, 81, 50)),
            (1, (1200, 10, 80, 50)),
        )
        self.assertEqual(
            backend._output_for_region((-1, 5, 50, 50)),
            (1, (0, 5, 49, 50)),
        )

    def test_a_region_crossing_two_outputs_matches_neither(self):
        conn = mock.Mock(
            _outputs={
                1: _output(0, 0, 1280, 800),
                2: _output(1280, 0, 1920, 1080),
            }
        )
        backend = CosmicBackend(conn)
        self.assertIsNone(backend._output_for_region((1200, 10, 200, 100)))

    def test_no_output_contains_a_fully_offscreen_region(self):
        conn = mock.Mock(_outputs={1: _output(0, 0, 1280, 800)})
        backend = CosmicBackend(conn)
        self.assertIsNone(backend._output_for_region((5000, 5000, 10, 10)))


class TestCaptureSelectsTheRightOutput(unittest.TestCase):
    """capture(region=...) sources pixels from the output the region is on."""

    def _backend(self):
        conn = mock.Mock(
            _outputs={
                1: _output(0, 0, 1280, 800),
                2: _output(1280, 0, 1920, 1080),
            }
        )
        conn._create_output_source.return_value = 99
        conn._capture_frame.return_value = (100, 100, b"\0" * (100 * 100 * 4))
        return CosmicBackend(conn), conn

    def test_a_region_on_the_second_output_sources_from_it(self):
        backend, conn = self._backend()
        backend.capture(region=(1280, 10, 50, 50))
        conn._create_output_source.assert_called_once_with(2)

    def test_a_region_off_every_output_raises_ValueError(self):
        # Off every screen -- a malformed rectangle that would fail
        # identically on every capture member, so it is a ValueError (which
        # the composite lets propagate uncached), not a cacheable
        # PyGUITestError that would blacklist the member.
        backend, conn = self._backend()
        with self.assertRaises(ValueError):
            backend.capture(region=(5000, 5000, 100, 100))
        conn._create_output_source.assert_not_called()

    def test_a_region_spanning_two_outputs_raises_CaptureRegionUnsupported(self):
        # On-screen but straddling the seam between the two outputs: a valid
        # region COSMIC cannot crop across two output buffers. Not a
        # ValueError (it is not malformed) and not a cacheable mechanism
        # failure -- CaptureRegionUnsupported, so the composite can fall back
        # to a whole-desktop member without blacklisting COSMIC.
        from pyguitest.errors import CaptureRegionUnsupported

        backend, conn = self._backend()
        with self.assertRaises(CaptureRegionUnsupported):
            backend.capture(region=(1200, 10, 200, 50))
        conn._create_output_source.assert_not_called()

    def test_neither_unservable_region_blacklists_the_backend(self):
        # The regression that started this: an out-of-bounds region used to
        # raise CapabilityUnsupported (a PyGUITestError), which the composite
        # caches -- so one bad region permanently disabled COSMIC capture.
        # Neither an off-screen ValueError nor a spanning
        # CaptureRegionUnsupported is a cached mechanism failure, so a later
        # valid capture must still reach COSMIC.
        from pyguitest.backends.composite import CompositeBackend
        from pyguitest.errors import CaptureRegionUnsupported

        member, conn = self._backend()
        composite = CompositeBackend([member])
        with self.assertRaises(ValueError):
            composite.capture(region=(5000, 5000, 100, 100))
        with self.assertRaises(CaptureRegionUnsupported):
            composite.capture(region=(1200, 10, 200, 50))
        # A valid single-output region afterwards is served, not refused by a
        # stale blacklist.
        composite.capture(region=(1280, 10, 50, 50))
        conn._create_output_source.assert_called_once_with(2)

    def test_no_region_still_defaults_to_the_first_output(self):
        backend, conn = self._backend()
        backend.capture()
        conn._create_output_source.assert_called_once_with(1)

    def test_an_edge_flush_covered_region_is_captured_fitted(self):
        # One pixel past the output's far edge -- what covering adds for a
        # fractional edge-flush region -- is fitted and captured rather
        # than refused.
        conn = mock.Mock(_outputs={1: _output(0, 0, 100, 100)})
        conn._create_output_source.return_value = 99
        conn._capture_frame.return_value = (100, 100, b"\0" * (100 * 100 * 4))
        backend = CosmicBackend(conn)
        path = backend.capture(region=(60, 10, 41, 50))
        conn._create_output_source.assert_called_once_with(1)
        self.assertEqual(png_size(path), (40, 50))
        os.unlink(path)


class TestScaledOutputRegions(unittest.TestCase):
    """Region math is logical; the crop out of the physical buffer is scaled.

    `_Output.x/y` come from wl_output.geometry, which positions outputs in
    the compositor's logical global space -- the space window geometry and
    capture regions live in. `_Output.width/height` come from the current
    wl_output.mode, which is physical hardware pixels. At scale 1 the two
    coincide, which is why every live validation passed; at scale 2 a
    1920x1080 output occupies only 960x540 logical units, so comparing
    logical region coordinates against the physical size accepted regions
    half a screen off the output -- and then cropped at logical offsets out
    of the physical buffer, returning the wrong pixels.
    """

    def _backend(self, outputs):
        conn = mock.Mock(_outputs=outputs)
        conn._create_output_source.return_value = 99
        conn._capture_frame.return_value = (1920, 1080, b"\0" * (1920 * 1080 * 4))
        return CosmicBackend(conn), conn

    def test_containment_uses_the_logical_size(self):
        # Physical 1920x1080 at scale 2 is logical 960x540: a region inside
        # the physical rectangle but beyond the logical one is off the
        # output, not on it.
        backend, _ = self._backend({1: _output(0, 0, 1920, 1080, scale=2)})
        self.assertEqual(
            backend._output_for_region((900, 500, 60, 40)),
            (1, (900, 500, 60, 40)),
        )
        self.assertIsNone(backend._output_for_region((1000, 100, 100, 100)))

    def test_the_fit_works_at_the_logical_edge(self):
        # One pixel of covering overhang past the *logical* far edge (961 on
        # a 960-unit output) is fitted back in; against the physical size it
        # was not even overhang, so the unfitted rectangle sailed through.
        backend, _ = self._backend({1: _output(0, 0, 1920, 1080, scale=2)})
        self.assertEqual(
            backend._output_for_region((900, 500, 61, 40)),
            (1, (900, 500, 60, 40)),
        )

    def test_the_crop_offsets_and_extent_are_scaled(self):
        # A logical region on a scale-2 output names physical pixels at twice
        # its coordinates: region (10, 20, 30, 40) is buffer rectangle
        # (20, 40, 60, 80), and the caller gets that physical crop -- the
        # honest pixels the buffer holds, not a resample.
        backend, _conn = self._backend({1: _output(0, 0, 1920, 1080, scale=2)})
        with mock.patch(
            "pyguitest.backends.cosmic._crop_bgra", wraps=_crop_bgra
        ) as crop:
            path = backend.capture(region=(10, 20, 30, 40))
        crop.assert_called_once_with(mock.ANY, 1920, 1080, 20, 40, 60, 80)
        self.assertEqual(png_size(path), (60, 80))
        os.unlink(path)

    def test_a_fractional_scale_crops_by_the_real_ratio_not_the_integer(self):
        """CodeRabbit caught this: the check and the crop used two scales.

        Once `logical_width` came from `xdg_output`, the containment check
        ran in true logical units while the crop still multiplied by the
        integer `wl_output.scale`. On a 1280x800 mode at an actual 150% --
        logical 853x533, real ratio 1.5006, `wl_output.scale` 2 -- a 100x80
        region at (10, 10) passed the check and was cut as 200x160 at
        (20, 20), where the buffer rectangle it names is ~151x121 at
        (15, 15). Covered outward, so the far edge ceils.
        """
        backend, _ = self._backend(
            {1: _output(0, 0, 1280, 800, scale=2, logical=(853, 533))}
        )
        with mock.patch(
            "pyguitest.backends.cosmic._crop_bgra", wraps=_crop_bgra
        ) as crop:
            path = backend.capture(region=(10, 10, 100, 80))
        (_, _, _, left, top, width, height) = crop.call_args[0]
        self.assertEqual((left, top), (15, 15))
        # 110 * 1.5006 = 165.07 -> 166; 166 - 15 = 151. Likewise vertically.
        self.assertEqual((width, height), (151, 121))
        self.assertNotEqual((width, height), (200, 160))  # the integer answer
        self.assertEqual(png_size(path), (151, 121))
        os.unlink(path)

    def test_a_region_at_the_logical_edge_is_clamped_to_the_buffer(self):
        # The other half of the same defect: a region reaching the logical
        # right edge scaled to 1706 against a 1280-wide buffer and raised out
        # of _crop_bgra. Clamped now, so the caller gets the pixels that
        # exist instead of an error about a rectangle it never named.
        backend, _ = self._backend(
            {1: _output(0, 0, 1280, 800, scale=2, logical=(853, 533))}
        )
        path = backend.capture(region=(753, 433, 100, 100))
        width, height = png_size(path)
        self.assertLessEqual(width, 1280)
        self.assertLessEqual(height, 800)
        self.assertGreater(width, 0)
        os.unlink(path)

    def test_a_quarter_turned_output_reports_its_logical_orientation(self):
        """From PR #91 review: the mode and logical_size are on different axes.

        `wl_output.mode` is the panel as the hardware scans it and a
        transform is applied after; `xdg_output.logical_size` is in the
        transformed space. Comparing them directly read a 1920x1080 output
        turned 90 degrees at 100% as scale 1.78 -- `1920 / 1080` -- so every
        crop derived from it came out that much too large, and one near the
        far edge went negative and raised out of `_crop_bgra`.
        """
        turned = _output(0, 0, 1920, 1080, scale=1, logical=(1080, 1920))
        turned.transform = 1
        self.assertEqual(turned.oriented_mode, (1080, 1920))
        self.assertAlmostEqual(turned.effective_scale, 1.0, places=3)
        self.assertNotAlmostEqual(turned.effective_scale, 1920 / 1080, places=3)

    def test_an_upright_output_is_unaffected_by_the_orientation_swap(self):
        upright = _output(0, 0, 1920, 1080, scale=1, logical=(1920, 1080))
        self.assertEqual(upright.oriented_mode, (1920, 1080))
        self.assertAlmostEqual(upright.effective_scale, 1.0, places=3)

    def test_a_region_on_a_turned_output_is_refused_not_miscropped(self):
        # A correct scale is still not enough: the buffer is in hardware
        # orientation, so a logical origin maps into it through a rotation.
        # Scaling alone names a plausible rectangle in the wrong part of the
        # image, which is the failure this region path was rewritten to stop.
        backend, _ = self._backend(
            {1: _output(0, 0, 1920, 1080, scale=1, logical=(1080, 1920))}
        )
        next(iter(backend._conn._outputs.values())).transform = 1
        with self.assertRaises(CaptureRegionUnsupported) as caught:
            backend.capture(region=(0, 0, 100, 100))
        self.assertIn("transformed", str(caught.exception))

    def test_a_region_on_a_half_turned_output_is_refused_too(self):
        """From the second review: 180 and the flips preserve the dimensions.

        `_quarter_turned` is False for transforms 2, 4 and 6, so the guard
        let them through -- and a half turn leaves the mode and the logical
        size identical while moving where a logical point lands in the
        buffer entirely. A scale-only crop then returns a plausible
        rectangle from the wrong part of the image, which is the one outcome
        this path exists to refuse.
        """
        for transform in (2, 4, 6):
            with self.subTest(transform=transform):
                backend, _ = self._backend(
                    {1: _output(0, 0, 1280, 800, scale=1, logical=(1280, 800))}
                )
                next(iter(backend._conn._outputs.values())).transform = transform
                with self.assertRaises(CaptureRegionUnsupported):
                    backend.capture(region=(0, 0, 100, 80))

    def test_an_untransformed_output_still_crops(self):
        # The guard must not refuse the ordinary case.
        backend, _ = self._backend(
            {1: _output(0, 0, 1280, 800, scale=1, logical=(1280, 800))}
        )
        path = backend.capture(region=(10, 10, 100, 80))
        self.assertEqual(png_size(path), (100, 80))
        os.unlink(path)

    def test_an_integer_scale_crops_exactly_as_it_did_before(self):
        # The regression guard for the fix above: with no xdg_output answer
        # the effective scale is the integer, and a scale-2 output must give
        # the same rectangle the previous code gave.
        backend, _ = self._backend({1: _output(0, 0, 1920, 1080, scale=2)})
        with mock.patch(
            "pyguitest.backends.cosmic._crop_bgra", wraps=_crop_bgra
        ) as crop:
            path = backend.capture(region=(10, 20, 30, 40))
        crop.assert_called_once_with(mock.ANY, 1920, 1080, 20, 40, 60, 80)
        self.assertEqual(png_size(path), (60, 80))
        os.unlink(path)

    def test_a_region_straddling_a_scaled_seam_is_refused_not_miscropped(self):
        # Two outputs side by side, the left one at scale 2 (logical 960
        # wide): a region crossing the seam at x=960 fits inside the left
        # output's *physical* width, so the old math captured it from the
        # left buffer alone -- pixels from the wrong half of the desktop
        # under a success exit. It must be the honest
        # CaptureRegionUnsupported the seam case documents.
        from pyguitest.errors import CaptureRegionUnsupported

        backend, conn = self._backend(
            {
                1: _output(0, 0, 1920, 1080, scale=2),  # logical 960x540
                2: _output(960, 0, 1920, 1080),
            }
        )
        with self.assertRaises(CaptureRegionUnsupported):
            backend.capture(region=(900, 10, 120, 50))
        conn._create_output_source.assert_not_called()


class TestScreens(unittest.TestCase):
    """screens() reports each bound output's logical size, scale and name."""

    def test_screens_reports_each_output_in_logical_units(self):
        # Scale 2 halves the reported size: wl_output.mode is physical, but
        # this backend's geometry()/window_at space is logical, and
        # Screen.width/height promise the unit geometry() works in. The
        # physical size is recoverable as width * scale.
        conn = mock.Mock(
            _outputs={
                7: _output(0, 0, 1280, 800, scale=2),
                9: _output(1280, 0, 1920, 1080),
            }
        )
        conn._outputs[7].name = "DP-1"
        conn._outputs[9].name = "HDMI-1"
        backend = CosmicBackend(conn)
        screens = backend.screens()
        self.assertEqual(
            [(s.index, s.width, s.height, s.scale, s.name) for s in screens],
            [(0, 640, 400, 2, "DP-1"), (1, 1920, 1080, 1, "HDMI-1")],
        )


class TestFractionalScale(unittest.TestCase):
    """xdg_output.logical_size, which is what makes a 150% output describable.

    `wl_output.scale` is an integer by protocol, so the measured COSMIC case
    -- a 1280x800 mode at an actual 150% -- reports scale 2 and divides to
    640x400 where the compositor's logical space is 853x533. Every number
    below is from that live session (Pop!_OS 24.04, cosmic-comp, 2026-12-07):
    `cosmic-randr` said "Scale: 150%", and a COSMIC Terminal window on that
    desktop reported itself 852 units wide at x=1, which a 640-wide screen
    cannot hold.
    """

    MODE = (1280, 800)
    LOGICAL = (853, 533)

    def test_the_logical_size_is_taken_from_xdg_output_not_the_division(self):
        out = _output(0, 0, *self.MODE, scale=2, logical=self.LOGICAL)
        self.assertEqual((out.logical_width, out.logical_height), self.LOGICAL)
        # The division would have answered this, and it is the bug.
        self.assertNotEqual((out.logical_width, out.logical_height), (640, 400))

    def test_the_scale_reported_is_fractional_rather_than_the_integer(self):
        out = _output(0, 0, *self.MODE, scale=2, logical=self.LOGICAL)
        self.assertAlmostEqual(out.effective_scale, 1.5, places=2)
        self.assertNotEqual(out.effective_scale, 2.0)

    def test_the_physical_size_stays_recoverable_from_what_is_reported(self):
        # The invariant screens() documents: width * scale is the mode again,
        # up to the pixel a rounding dropped. It has to hold on this path too,
        # or a caller sizing a buffer from screens() is wrong at 150%.
        out = _output(0, 0, *self.MODE, scale=2, logical=self.LOGICAL)
        self.assertAlmostEqual(
            out.logical_width * out.effective_scale, self.MODE[0], delta=1
        )

    def test_without_the_protocol_the_division_still_answers(self):
        # Every COSMIC release before this had no other source, and at an
        # integer scale the division is exact -- so the fallback is not a
        # degraded answer, it is the same answer.
        out = _output(0, 0, 1920, 1080, scale=2)
        self.assertEqual((out.logical_width, out.logical_height), (960, 540))
        self.assertEqual(out.effective_scale, 2.0)

    def test_screens_reports_the_fractional_scale_and_logical_size(self):
        conn = mock.Mock(
            _outputs={7: _output(0, 0, *self.MODE, scale=2, logical=self.LOGICAL)}
        )
        conn._outputs[7].name = "Virtual-1"
        (screen,) = CosmicBackend(conn).screens()
        self.assertEqual((screen.width, screen.height), self.LOGICAL)
        self.assertAlmostEqual(screen.scale, 1.5, places=2)

    def test_desktop_region_is_the_logical_bounding_box_of_every_output(self):
        # What locate_image maps a match back through. Answering None here on
        # a scaled session made it read a device-pixel capture as logical
        # units, so a match came back off by the scale.
        conn = mock.Mock(
            _outputs={
                1: _output(0, 0, *self.MODE, scale=2, logical=self.LOGICAL),
                2: _output(
                    self.LOGICAL[0], 0, *self.MODE, scale=2, logical=self.LOGICAL
                ),
            }
        )
        region = CosmicBackend(conn).desktop_region()
        self.assertEqual(region, (0, 0, self.LOGICAL[0] * 2, self.LOGICAL[1]))

    def test_desktop_region_starts_at_the_smallest_output_origin(self):
        # Nothing in the protocol promises the layout is normalised to
        # (0, 0) the way Mutter's is, so the corner is measured, not assumed.
        conn = mock.Mock(
            _outputs={
                1: _output(-1920, -200, 1920, 1080),
                2: _output(0, 0, 1920, 1080),
            }
        )
        self.assertEqual(
            CosmicBackend(conn).desktop_region(), (-1920, -200, 3840, 1280)
        )

    def test_desktop_region_is_none_before_any_output_is_advertised(self):
        # No rectangle to describe; the identity reading the default leaves
        # in place beats a guessed one.
        self.assertIsNone(CosmicBackend(mock.Mock(_outputs={})).desktop_region())

    def test_a_region_at_a_fractional_scale_crops_inside_the_buffer(self):
        # The payoff, and the reason this is not just a cosmetic size fix:
        # a crop is computed against the logical extent, so an output
        # described as 640x400 refused or miscropped regions that are
        # perfectly legal on an 853x533 one.
        out = _output(0, 0, *self.MODE, scale=2, logical=self.LOGICAL)
        self.assertGreater(out.logical_width, 640)
        # A region only the true logical size can contain.
        self.assertLessEqual(700 + 100, out.logical_width)


class TestXdgOutputEvents(unittest.TestCase):
    """_handle_xdg_output routes a logical_size to the output it describes."""

    def _stub(self, outputs, xdg):
        return SimpleNamespace(_outputs=outputs, _xdg_outputs=xdg)

    def test_the_size_lands_on_the_output_the_id_maps_to(self):
        first, second = _output(0, 0, 1280, 800, scale=2), _output(0, 0, 1920, 1080)
        stub = self._stub({7: first, 9: second}, {31: 7, 33: 9})
        _CosmicConnection._handle_xdg_output(
            stub, 33, _ZXDG_OUT_LOGICAL_SIZE, _payload(("i", 1920), ("i", 1080))
        )
        self.assertIsNone(first.logical, "the wrong output was updated")
        self.assertEqual(second.logical, (1920, 1080))

    def test_a_zero_size_is_ignored_rather_than_stored(self):
        # A compositor still settling an output can send 0 first. Storing it
        # would make every containment check fail closed, which is worse
        # than the integer division this is meant to replace.
        out = _output(0, 0, 1280, 800, scale=2)
        stub = self._stub({7: out}, {31: 7})
        _CosmicConnection._handle_xdg_output(
            stub, 31, _ZXDG_OUT_LOGICAL_SIZE, _payload(("i", 0), ("i", 0))
        )
        self.assertIsNone(out.logical)
        self.assertEqual(out.logical_width, 640)  # still the division

    def test_logical_position_is_read_and_discarded(self):
        # wl_output.geometry already supplies the origin, and the two agree;
        # a second source for a value nothing disputes is not wanted.
        out = _output(100, 50, 1280, 800, scale=2)
        stub = self._stub({7: out}, {31: 7})
        _CosmicConnection._handle_xdg_output(
            stub, 31, _ZXDG_OUT_LOGICAL_POSITION, _payload(("i", 7), ("i", 7))
        )
        self.assertEqual((out.x, out.y), (100, 50))
        self.assertIsNone(out.logical)


class TestWindowEvents(unittest.TestCase):
    """window_events() drains the connection's recorded change queue."""

    def test_window_events_yields_queued_changes(self):
        toplevel = mock.Mock(title="Editor", app_id="org.editor", closed=False)
        conn = mock.Mock(
            _events=[("new", 5), ("title", 5), ("close", 5)],
            _toplevels={5: toplevel},
        )
        backend = CosmicBackend(conn)
        events = list(backend.window_events(timeout=0))
        self.assertEqual([e.change for e in events], ["new", "title", "close"])
        self.assertEqual([e.window.title for e in events], ["Editor"] * 3)


class TestWaitForWindow(unittest.TestCase):
    """The existing-window scan `wait_for_window` runs before subscribing."""

    def _backend(self, titles, activated=None):
        # `states` is a real set rather than a Mock attribute: windows()
        # reads it to move the activated toplevel to the end of the list,
        # which is the tie-break Session.find_window depends on.
        toplevels = {
            handle: mock.Mock(
                title=title,
                app_id="org.editor",
                closed=False,
                states={_STATE_ACTIVATED} if handle == activated else set(),
            )
            for handle, title in titles.items()
        }
        return CosmicBackend(mock.Mock(_events=[], _toplevels=toplevels))

    def test_an_existing_window_is_returned_without_waiting(self):
        backend = self._backend({5: "Editor"})
        self.assertEqual(backend.wait_for_window("Edit", timeout=0).handle, 5)

    def test_the_last_of_several_same_titled_windows_wins(self):
        # Session.find_window is find_windows(...)[-1] over this same
        # windows() list, so the first match is the wrong one: the two calls
        # would name different windows for one title.
        backend = self._backend(
            {5: "Untitled Document", 6: "Calculator", 7: "Untitled Document"}
        )
        found = backend.wait_for_window("Untitled Document", timeout=0)
        self.assertEqual(found.handle, 7)

    def test_the_order_survives_the_composite_and_find_window(self):
        # The trace end to end, because the correction is only worth anything
        # if it reaches the call a script makes: two same-titled windows
        # announced [A, B] with A activated, through a real CompositeBackend
        # (where `x11` is composed alongside, as a COSMIC session with
        # Xwayland composes it) and through Session.find_window, whose
        # documented rule is to take the last entry. A must come back.
        import pyguitest
        from pyguitest.backends.base import GUIBackend
        from pyguitest.backends.composite import CompositeBackend

        class Placer(GUIBackend):
            """x11 on a Wayland session: places windows, sees none of these."""

            name = "x11"
            capabilities = CapabilitySet(
                {
                    Capability.WINDOW_LIST,
                    Capability.WINDOW_STATE,
                    Capability.WINDOW_GEOMETRY,
                    Capability.WINDOW_ACTIVATE,
                    Capability.WINDOW_PLACEMENT,
                    Capability.WINDOW_AT_POINT,
                }
            )

            def windows(self):
                return []

        backend = self._backend(
            {5: "Untitled Document", 6: "Untitled Document"}, activated=5
        )
        composite = CompositeBackend([backend, Placer()])

        self.assertIs(
            composite._window_family_provider(Capability.WINDOW_LIST), backend
        )
        self.assertEqual([w.handle for w in composite.windows()], [6, 5])
        gui = pyguitest.Session(composite, pyguitest.detect())
        self.assertEqual(gui.find_window("Untitled Document").handle, 5)

    def test_the_hit_test_resolves_a_tie_the_same_way_the_list_does(self):
        # window_at() takes the *last* window covering the point, so it reads
        # the same order find_window() does -- and it gets its candidates
        # from _windows_with_geometry(), a separate override. Sorting only
        # windows() left the two disagreeing: the list named the activated
        # window and the hit-test named whichever was announced last.
        toplevels = {}
        for handle, activated in ((5, True), (6, False)):
            toplevels[handle] = mock.Mock(
                title="Overlapping",
                app_id="org.editor",
                closed=False,
                states={_STATE_ACTIVATED} if activated else set(),
                geometry=(0, 0, 400, 300),
            )
        backend = CosmicBackend(mock.Mock(_events=[], _toplevels=toplevels))

        self.assertEqual([w.handle for w in backend.windows()], [6, 5])
        self.assertEqual(backend.window_at(10, 10).handle, 5)

    def test_the_activated_window_wins_the_tie_whatever_order_it_arrived_in(self):
        # COSMIC publishes no stacking order, so the list is creation order
        # and the newest same-titled window used to win by accident. The
        # activated one is the answer a user means, and it is the one thing
        # the protocols do publish -- here it is the *first* announced, which
        # is where creation order gets it wrong.
        backend = self._backend(
            {5: "Untitled Document", 6: "Calculator", 7: "Untitled Document"},
            activated=5,
        )
        found = backend.wait_for_window("Untitled Document", timeout=0)
        self.assertEqual(found.handle, 5)


class TestWindowEventsWire(unittest.TestCase):
    """Changes are recorded without `ext_foreign_toplevel_list_v1.finished`.

    cosmic-comp never sends `finished` (verified live, 2026-10-11), so gating
    event recording on it recorded nothing. The initial listing is instead
    separated from real changes by when they arrive: everything up to the end
    of the handshake is pre-existing state, everything after is an event.
    """

    def test_handshake_discards_the_initial_listing(self):
        backend, _ = _make_backend(self, done_count=0)
        self.assertEqual(backend._conn._events, [])

    def test_changes_after_connect_are_yielded_without_finished(self):
        backend, server = _make_backend(self, done_count=0)
        new_handle = 0xFF000002
        server.sendall(
            _msg(LIST, 0, ("u", new_handle))
            + _msg(new_handle, 2, ("s", "Doc"))
            + _msg(new_handle, 0)  # closed
        )
        events = backend.window_events(timeout=0.5)
        self.assertEqual(next(events).change, "new")
        event = next(events)
        self.assertEqual((event.change, event.window.title), ("title", "Doc"))
        self.assertEqual(next(events).change, "close")


class TestEventQueueLifecycle(unittest.TestCase):
    """Changes queue only for a live subscriber, and only from its own start.

    The producers used to append to `_events` on every "new"/"close"/"title"
    the connection ever dispatched -- every `_refresh()` round-trip included
    -- so a session that never subscribed grew the list without bound, and a
    later `window_events()`/`wait_for_window()` replayed that stale backlog.
    The worst replay: a "new" for a window that had already closed (closed
    toplevels stay in `_toplevels` with only `closed = True`), handed to a
    caller as a window it can do nothing with.
    """

    def test_no_subscriber_queues_nothing(self):
        # Ordinary reads drive the dispatch loop constantly; with nobody
        # subscribed each change must be applied to the toplevel and
        # otherwise dropped, or the queue grows for the life of the session.
        backend, _ = _make_backend(self)
        for _ in range(3):
            _deliver(backend, FOREIGN, 2, ("s", "Busy"))
        self.assertEqual(backend._conn._events, [])

    def test_window_events_does_not_replay_a_pre_subscription_backlog(self):
        # Parity with sway/gnomeshell, whose subscriptions are fresh streams:
        # a change dispatched before the subscription began is state, not an
        # event this subscriber saw happen.
        backend, _ = _make_backend(self)
        _deliver(backend, FOREIGN, 2, ("s", "Renamed"))
        self.assertEqual(list(backend.window_events(timeout=0)), [])

    def test_a_stale_new_cannot_hand_back_an_already_closed_window(self):
        # A window opened and closed while nobody was waiting: the scan
        # rightly sees nothing (windows() excludes closed toplevels), but the
        # replayed "new" used to win the race anyway -- wait_for_window
        # returned a Window whose toplevel was already closed.
        backend, _ = _make_backend(self)
        handle = 0xFF000002
        _deliver(backend, LIST, 0, ("u", handle))
        _deliver(backend, handle, 2, ("s", "Doc"))
        _deliver(backend, handle, 0)  # closed
        self.assertIsNone(backend.wait_for_window("Doc", timeout=0))

    def test_new_and_title_are_skipped_for_a_window_closed_at_yield_time(self):
        # Within one live subscription a _refresh() can drain "new" and
        # "close" in a single round-trip, so the consumer can meet a queued
        # "new" whose toplevel is closed by the time it pops it. "close"
        # itself still arrives -- that event is *about* the closing.
        backend, _ = _make_backend(self)
        conn = backend._conn
        handle = 0xFF000002
        toplevel = _Toplevel(conn._outputs)
        toplevel.title = "Doc"
        toplevel.closed = True
        conn._toplevels[handle] = toplevel
        # As if an outer wait_for_window subscription queued both changes
        # during its scan before this consumer got to them.
        conn._subscribers = 1
        conn._events[:] = [("new", handle), ("title", handle), ("close", handle)]
        events = list(backend.window_events(timeout=0))
        self.assertEqual([e.change for e in events], ["close"])

    def test_wait_for_window_collects_events_from_before_its_scan_returns(self):
        # The ordering the restructure must not break: collection begins
        # before the existing-windows scan, so a window whose announcement is
        # drained *during* the scan's own round-trip -- after the list the
        # scan filters was effectively decided -- is still delivered as an
        # event rather than falling between scan and subscription.
        backend, _ = _make_backend(self)
        handle = 0xFF000003
        original_windows = backend.windows

        def windows_with_late_arrival():
            result = original_windows()
            _deliver(backend, LIST, 0, ("u", handle))
            _deliver(backend, handle, 2, ("s", "Latecomer"))
            return result

        backend.windows = windows_with_late_arrival
        found = backend.wait_for_window("Latecomer", timeout=0)
        self.assertIsNotNone(found)
        self.assertEqual(found.title, "Latecomer")

    def test_the_queue_is_cleared_when_the_last_subscriber_leaves(self):
        # A subscriber that stops consuming mid-backlog must not leave the
        # remainder behind for the next subscription to replay.
        backend, _ = _make_backend(self)
        conn = backend._conn
        conn._subscribers = 1
        conn._events[:] = [("title", FOREIGN)]
        conn._unsubscribe()
        self.assertEqual(conn._events, [])
        self.assertEqual(conn._subscribers, 0)


class TestWaylandLayoutSize(unittest.TestCase):
    """`wayland_layout_size`: the compositor-agnostic layout probe.

    The outputs-only handshake binds wl_output (core) and zxdg_output_v1
    (stable) and nothing COSMIC-specific, so it answers on any Wayland
    session -- the fallback that makes `_screen_size`'s per-CLI probe
    list's next omission (river, Wayfire, labwc today) a non-event.

    Object ids here follow the outputs-only allocation order: registry 2,
    first sync callback 3, the bound wl_output 4, then -- where the
    manager is advertised -- zxdg_output_manager_v1 5 and its
    zxdg_output_v1 6, with the final sync callback one past the last.
    """

    def _probe(self, script):
        from pyguitest.backends import cosmic

        server, client = socket.socketpair()
        client.settimeout(2.0)
        server.sendall(script)
        self.addCleanup(server.close)
        with mock.patch.object(cosmic, "_open_wayland_socket", return_value=client):
            return cosmic.wayland_layout_size()

    def test_mode_over_integer_scale_without_xdg_output(self):
        script = bytearray()
        script += _msg(REGISTRY, 0, ("u", 1), ("s", "wl_output"), ("u", 4))
        script += _done(3)
        script += _msg(
            4,
            0,
            ("i", 100),
            ("i", 50),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("s", "make"),
            ("s", "model"),
            ("i", 0),
        )
        script += _msg(4, 1, ("u", 1), ("i", 1920), ("i", 1080), ("i", 60000))
        script += _msg(4, 3, ("i", 2))  # integer scale 2
        script += _msg(4, 2)  # done
        script += _done(5)
        # Origin is logical (100, 50); the mode divides by the scale.
        self.assertEqual(self._probe(bytes(script)), (1060, 590))

    def test_xdg_outputs_logical_size_is_preferred(self):
        # Exact at a fractional scale, where the integer division cannot be.
        script = bytearray()
        script += _msg(REGISTRY, 0, ("u", 1), ("s", "wl_output"), ("u", 4))
        script += _msg(REGISTRY, 0, ("u", 2), ("s", "zxdg_output_manager_v1"), ("u", 3))
        script += _done(3)
        script += _msg(
            4,
            0,
            ("i", 100),
            ("i", 50),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("s", "make"),
            ("s", "model"),
            ("i", 0),
        )
        script += _msg(4, 1, ("u", 1), ("i", 1920), ("i", 1080), ("i", 60000))
        script += _msg(4, 3, ("i", 2))
        script += _msg(4, 2)
        script += _msg(6, 1, ("i", 1280), ("i", 720))  # xdg logical_size
        script += _done(7)
        self.assertEqual(self._probe(bytes(script)), (1380, 770))

    def test_xdg_logical_position_is_the_origin_where_geometry_lies(self):
        # Measured on headless sway: wl_output.geometry reports x/y (0, 0)
        # for an output moved to (-1000, -50), and only
        # xdg_output.logical_position carries the layout -- discarded, the
        # probe read the moved output as sitting at the corner and the
        # far edge came out an output short.
        script = bytearray()
        script += _msg(REGISTRY, 0, ("u", 1), ("s", "wl_output"), ("u", 4))
        script += _msg(REGISTRY, 0, ("u", 2), ("s", "zxdg_output_manager_v1"), ("u", 3))
        script += _done(3)
        script += _msg(
            4,
            0,
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("s", "make"),
            ("s", "model"),
            ("i", 0),
        )  # geometry claims the corner
        script += _msg(4, 1, ("u", 1), ("i", 1280), ("i", 720), ("i", 60000))
        script += _msg(4, 3, ("i", 1))
        script += _msg(4, 2)
        script += _msg(6, 0, ("i", -1000), ("i", -50))  # xdg logical_position
        script += _msg(6, 1, ("i", 1280), ("i", 720))  # xdg logical_size
        script += _done(7)
        # (280, 670) is the far corner, not the 1280x720 box: the probe's
        # documented contract is the span a (0, 0)-anchored injection
        # surface must declare, and the slice below zero is out of such a
        # device's reach regardless -- see `wayland_layout_size`.
        self.assertEqual(self._probe(bytes(script)), (280, 670))

    def test_a_compositor_without_cosmic_globals_still_answers(self):
        # The point of outputs_only: the full handshake raises for a
        # compositor without COSMIC's toplevel protocols, and this must not.
        script = bytearray()
        script += _msg(REGISTRY, 0, ("u", 1), ("s", "wl_output"), ("u", 4))
        script += _msg(REGISTRY, 0, ("u", 2), ("s", "wl_seat"), ("u", 9))
        script += _done(3)
        script += _msg(
            4,
            0,
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("i", 0),
            ("s", "make"),
            ("s", "model"),
            ("i", 0),
        )
        script += _msg(4, 1, ("u", 1), ("i", 800), ("i", 600), ("i", 60000))
        script += _msg(4, 3, ("i", 1))
        script += _msg(4, 2)
        script += _done(5)
        self.assertEqual(self._probe(bytes(script)), (800, 600))

    def test_no_socket_is_none(self):
        from pyguitest.backends import cosmic

        with mock.patch.object(cosmic, "_open_wayland_socket", return_value=None):
            self.assertIsNone(cosmic.wayland_layout_size())


class TestACaptureFailureIsTypedForTheComposite(unittest.TestCase):
    """The connection's `OSError` never reaches a caller."""

    def _backend(self, error):
        conn = mock.Mock(_outputs={1: _output(0, 0, 1280, 800)})
        conn._capture_frame.side_effect = error
        return CosmicBackend(conn), conn

    def test_an_output_that_went_away_does_not_retire_the_backend(self):
        backend, _ = self._backend(cosmic_module._CaptureEnded("went away"))
        with self.assertRaises(CaptureRegionUnsupported):
            backend.capture()

    def test_a_broken_connection_does(self):
        for error in (OSError("closed"), TimeoutError("timed out")):
            with self.subTest(error=error):
                backend, _ = self._backend(error)
                with self.assertRaises(PyGUITestError) as caught:
                    backend.capture()
                self.assertNotIsInstance(caught.exception, CaptureRegionUnsupported)

    def test_a_connection_broken_before_the_capture_starts_does_too(self):
        backend, conn = self._backend(None)
        conn._create_output_source.side_effect = BrokenPipeError()
        with self.assertRaises(PyGUITestError):
            backend.capture()

    def _window(self, backend, conn, closed):
        toplevel = mock.Mock(closed=False)
        conn._toplevels = {7: toplevel}
        conn._roundtrip.side_effect = lambda: setattr(toplevel, "closed", closed)
        return Window(7, backend=backend)

    def test_a_window_closed_mid_capture_is_window_not_found(self):
        backend, conn = self._backend(cosmic_module._CaptureEnded("went away"))
        with self.assertRaises(WindowNotFound):
            backend.capture(window=self._window(backend, conn, closed=True))

    def test_a_window_still_open_is_not_reported_as_gone(self):
        backend, conn = self._backend(cosmic_module._CaptureEnded("reason 1"))
        with self.assertRaises(CaptureRegionUnsupported):
            backend.capture(window=self._window(backend, conn, closed=False))


if __name__ == "__main__":
    unittest.main()
