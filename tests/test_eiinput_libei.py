"""LibeiBackend against the real native libei/libeis, entirely in-process.

Uses `libei.eis.Eis.create_for_fd()` as a fake compositor, exactly like
python-libei's own tests/test_integration_socketpair.py: real ei/eis
libraries, no portal, no consent dialog, no real compositor. This is the
layer that actually proves `pointer_motion_absolute`/`button`/`scroll_delta`
round-trip through the real wire protocol -- test_eiinput.py's fakes can only
prove LibeiBackend's own orchestration is shaped correctly.

Skips itself via unittest.SkipTest in setUpClass, the same way and for the
same reason test_portal_dbusmock.py does: this suite's other tests run under
plain `python3 -m unittest discover` with no dependencies at all, and that
runner reports a module-level pytest skip as a load *error*, not a skip.

Still does not exercise the real RemoteDesktop portal/liboeffis round-trip --
no automated test in this repository can click the consent dialog. See
eiinput.py's module docstring for what has and hasn't been verified live.
"""

from __future__ import annotations

import select
import time
import unittest

try:
    from libei import ei, eis
except ImportError:
    ei = None
    eis = None

from pyguitest.backends.eiinput import LibeiBackend


class LibeiIntegrationTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ei is None or eis is None:
            raise unittest.SkipTest(
                "python-libei is not importable, so the only real-libei test "
                "in this suite is being skipped. Install it with "
                "`pip install python-libei` (or `pip install '.[eiinput]'`), "
                "or run this suite with a checkout's src/ on PYTHONPATH"
            )
        if not (ei.is_available() and eis.is_available()):
            raise unittest.SkipTest("native libei/libeis are not installed")
        # Absent before python-libei 0.8.5.
        reason = getattr(ei, "unusable_reason", lambda: None)()
        if reason is not None:
            raise unittest.SkipTest(reason)
        # liboeffis is deliberately NOT required: eiinput.py negotiates the
        # portal itself over Gio and never imports oeffis at all.

    def _connected_sender(self, seat_capabilities):
        """A real ei.Sender wired to a real eis.Eis fake-compositor server.

        Drives both sides' dispatch loops until the client sees SEAT_ADDED,
        binds `seat_capabilities`, and the server hands back a resumed
        device -- the same handshake python-libei's own
        test_pointer_motion_round_trips_through_negotiated_device performs.
        """
        server = eis.Eis.create_for_fd()
        client_fd = server.add_client()
        sender = ei.Sender.create_for_fd(client_fd, name="pyguitest-test")

        device_created = False
        client_device = None
        deadline = time.monotonic() + 10.0
        fds = {server.fd: server, sender.fd: sender}
        while client_device is None and time.monotonic() < deadline:
            ready, _, _ = select.select(list(fds), [], [], 0.2)
            for fd in ready:
                fds[fd].dispatch()

            for server_event in server.events:
                if server_event.event_type is eis.EventType.CLIENT_CONNECT:
                    server_event.client.connect()
                    seat = server_event.client.new_seat("test-seat")
                    seat.configure_capabilities(seat_capabilities)
                    seat.add()
                elif (
                    server_event.event_type is eis.EventType.SEAT_BIND
                    and not device_created
                ):
                    device_created = True
                    device = server_event.seat.new_device()
                    device.configure(
                        name="pyguitest-test-pointer", capabilities=seat_capabilities
                    )
                    device.add()
                    device.resume()

            for sender_event in sender.events:
                if (
                    sender_event.event_type is ei.EventType.SEAT_ADDED
                    and sender_event.seat is not None
                ):
                    offered = tuple(
                        cap
                        for cap in ei.DeviceCapability
                        if cap in sender_event.seat.capabilities
                    )
                    sender_event.seat.bind(offered)
                elif sender_event.event_type is ei.EventType.DEVICE_RESUMED:
                    client_device = sender_event.device

        self.assertIsNotNone(client_device, "device never reached DEVICE_RESUMED")
        # The server has to outlive this method. It was a local, so it was
        # collected on return and the connection closed behind it -- and
        # every call the test then made went to a dead socket, which the
        # backend used to accept in silence. The test passed for as long as
        # the backend did not notice a disconnect; see `_received`.
        self._server = server
        return sender, client_device

    def _received(self, sender):
        """What the server has been sent so far, as event-type names."""
        seen = []
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self._server.fd], [], [], 0.2)
            if not ready:
                break
            self._server.dispatch()
            seen.extend(event.event_type.name for event in self._server.events)
        sender.dispatch()
        return seen


@unittest.skipIf(ei is None, "python-libei is not installed")
class TestPointerMotionRoundTrips(LibeiIntegrationTestCase):
    def test_absolute_pointer_motion_round_trips_through_a_real_device(self):
        caps = (
            ei.DeviceCapability.POINTER_ABSOLUTE,
            ei.DeviceCapability.BUTTON,
            ei.DeviceCapability.SCROLL,
        )
        sender, device = self._connected_sender(caps)
        gui = LibeiBackend(sender=sender, device=device)
        gui.move_mouse(123, 45)
        gui.press_button(1)
        gui.release_button(1)
        gui.scroll(dx=0, dy=3)
        received = self._received(sender)
        # The round trip the class name promises: each call arrived.
        self.assertEqual(received.count("DEVICE_START_EMULATING"), 1)
        self.assertEqual(received.count("POINTER_MOTION_ABSOLUTE"), 1)
        self.assertEqual(received.count("BUTTON_BUTTON"), 2)
        self.assertEqual(received.count("SCROLL_DISCRETE"), 1)

    def test_a_server_that_goes_away_is_refused_by_name(self):
        # The real wire's version of the fakes in test_eiinput.py: what
        # libei reports when the compositor ends the connection, and that
        # the backend stops claiming what it can no longer do.
        from pyguitest.capabilities import Capability
        from pyguitest.errors import CapabilityUnsupported

        caps = (
            ei.DeviceCapability.POINTER_ABSOLUTE,
            ei.DeviceCapability.BUTTON,
            ei.DeviceCapability.SCROLL,
        )
        sender, device = self._connected_sender(caps)
        gui = LibeiBackend(sender=sender, device=device)
        gui.move_mouse(1, 2)
        self.assertIn("POINTER_MOTION_ABSOLUTE", self._received(sender))
        self._server = None  # collected: the socket closes
        import gc

        gc.collect()
        deadline = time.monotonic() + 5.0
        raised = None
        while raised is None and time.monotonic() < deadline:
            try:
                gui.move_mouse(3, 4)
            except CapabilityUnsupported as exc:
                raised = exc
            else:
                time.sleep(0.05)
        self.assertIsNotNone(raised, "the disconnect was never noticed")
        self.assertIn("ended the libei connection", str(raised))
        self.assertNotIn(Capability.POINTER_MOVE, gui.capabilities)


if __name__ == "__main__":
    unittest.main()
