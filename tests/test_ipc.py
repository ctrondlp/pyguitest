"""Wire-protocol tests for the compositor transports.

These exercise the real framing over a socketpair, so the i3-ipc encoding is
verified without a running compositor -- the part most likely to be wrong,
since it is a binary format written from the specification. niri's framing is
line-delimited JSON instead, where the risk is reassembling a reply that does
not arrive in one recv().
"""

import sys
import unittest

if sys.platform == "win32":  # pragma: no cover - platform guard
    raise unittest.SkipTest(
        "the compositor IPC backends speak to sway/Hyprland/niri over AF_UNIX "
        "sockets, which this platform's socket module does not define"
    )

import json
import socket
import struct
import threading
import time
import unittest
from unittest import mock

from pyguitest import ipc

MAGIC = b"i3-ipc"
HEADER = struct.Struct("=II")


def frame(payload, message_type):
    body = json.dumps(payload).encode()
    return MAGIC + HEADER.pack(len(body), message_type) + body


TICK_LINE = '{ "first": true, "payload": "" }\n'
"""What sway prints the instant a `tick` subscription is registered.

Verbatim from live sway 1.12 -- `swaymsg -t subscribe -m '["window","tick"]'`
printed exactly this 0.6 ms after Popen, where the same command without
`tick` printed nothing until the first real event. That is the only
registration acknowledgement this transport can get; see
`SwayCLI.subscribe`."""


class TestSwayFraming(unittest.TestCase):
    def setUp(self):
        self.server, client = socket.socketpair()
        self.ipc = ipc.SwaySocket(path="<pair>", sock=client)
        self.addCleanup(self.server.close)
        self.addCleanup(self.ipc.close)

    def test_a_timed_out_requests_reply_is_not_handed_to_its_retry(self):
        """CodeRabbit caught this: type matching cannot skip a same-type frame.

        A `get_tree()` that gives up on its deadline leaves its reply in the
        socket. The retry asks for the same type, so `reply_type ==
        message_type` matched the *stale* frame and returned the window list
        from before the timeout -- a silently outdated answer, which is worse
        than the timeout it followed.
        """
        # First call: nothing to read, so it times out and abandons a reply.
        # `request` sets its own DEFAULT_TIMEOUT, so shorten that rather than
        # the socket's -- otherwise this test waits the real ten seconds.
        with mock.patch.object(ipc, "DEFAULT_TIMEOUT", 0.05):
            with self.assertRaises((TimeoutError, OSError)):
                self.ipc.get_tree()
        # Now both the stale reply and the retry's reply arrive.
        self.server.sendall(frame({"stale": True}, ipc.GET_TREE))
        self.server.sendall(frame({"fresh": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"fresh": True})

    def test_a_loss_partway_through_the_header_refuses_too(self):
        """Found live: a body-only guard missed half the cases.

        A relay cut sway's reply ten bytes into its fourteen-byte header and
        stalled. The read gave up inside the *header*, which the first
        version of this guard did not watch, so the connection carried on
        and the next request failed with "bad IPC magic" -- describing
        neither the cause nor the fix.
        """
        body = json.dumps({"nodes": []}).encode()
        whole = MAGIC + HEADER.pack(len(body), ipc.GET_TREE) + body
        self.server.sendall(whole[:10])  # part of the header only
        with mock.patch.object(ipc, "DEFAULT_TIMEOUT", 0.05):
            with self.assertRaises((TimeoutError, OSError)):
                self.ipc.get_tree()
        self.assertIsNotNone(self.ipc._desynced)
        self.assertIn("10 of 14 bytes", self.ipc._desynced)
        with self.assertRaises(OSError) as caught:
            self.ipc.get_tree()
        self.assertIn("no longer synchronised", str(caught.exception))

    def test_a_loss_partway_through_a_frame_refuses_the_connection(self):
        # The other half: a read that gives up after the header leaves body
        # bytes with no header in front of them. Counting cannot recover a
        # byte stream that is out of step, so the connection says so instead
        # of failing later with "bad IPC magic" on an unrelated call.
        body = json.dumps({"nodes": []}).encode()
        self.server.sendall(MAGIC + HEADER.pack(len(body), ipc.GET_TREE) + body[:3])
        with mock.patch.object(ipc, "DEFAULT_TIMEOUT", 0.05):
            with self.assertRaises((TimeoutError, OSError)):
                self.ipc.get_tree()
        self.assertIsNotNone(self.ipc._desynced)
        with self.assertRaises(OSError) as caught:
            self.ipc.get_tree()
        message = str(caught.exception)
        self.assertIn("no longer synchronised", message)
        self.assertIn("Open a new connection", message)
        self.assertNotIn("bad IPC magic", message)

    def test_a_clean_request_abandons_nothing(self):
        # The guard on the bookkeeping: a request that reads its own reply
        # must leave no credit behind, or the *next* one discards a good
        # frame and blocks.
        self.server.sendall(frame({"ok": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"ok": True})
        self.assertEqual(self.ipc._abandoned.get(ipc.GET_TREE, 0), 0)
        self.server.sendall(frame({"second": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"second": True})

    def test_request_encodes_magic_length_and_type(self):
        self.server.sendall(frame({"ok": True}, ipc.GET_TREE))
        self.ipc.get_tree()
        sent = self.server.recv(4096)
        self.assertTrue(sent.startswith(MAGIC))
        length, message_type = HEADER.unpack(sent[len(MAGIC) : len(MAGIC) + 8])
        self.assertEqual(message_type, ipc.GET_TREE)
        self.assertEqual(length, 0)

    def test_reply_payload_is_parsed(self):
        self.server.sendall(frame({"id": 1, "nodes": []}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"id": 1, "nodes": []})

    def test_run_command_sends_its_payload(self):
        self.server.sendall(frame([{"success": True}], ipc.RUN_COMMAND))
        self.ipc.run_command("[con_id=7] focus")
        sent = self.server.recv(4096)
        self.assertIn(b"[con_id=7] focus", sent)
        length, message_type = HEADER.unpack(sent[len(MAGIC) : len(MAGIC) + 8])
        self.assertEqual(message_type, ipc.RUN_COMMAND)
        self.assertEqual(length, len("[con_id=7] focus"))

    def test_a_reply_split_across_packets_is_reassembled(self):
        # TCP-style short reads are the classic socket bug; the payload here is
        # deliberately delivered in two pieces.
        payload = frame({"name": "x" * 500}, ipc.GET_TREE)

        def feed():
            self.server.sendall(payload[:20])
            self.server.sendall(payload[20:])

        threading.Thread(target=feed, daemon=True).start()
        self.assertEqual(self.ipc.get_tree()["name"], "x" * 500)

    def test_bad_magic_is_rejected(self):
        self.server.sendall(b"XXXXXX" + HEADER.pack(2, 4) + b"{}")
        with self.assertRaises(OSError) as ctx:
            self.ipc.get_tree()
        self.assertIn("magic", str(ctx.exception))

    def test_closed_connection_raises(self):
        self.server.close()
        with self.assertRaises(OSError):
            self.ipc.get_tree()

    def test_subscribe_skips_the_acknowledgement_and_yields_events(self):
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(
            frame({"change": "new", "container": {"id": 3}}, ipc.EVENT_FLAG | 3)
        )
        events = ipc.SwaySocket.subscribe(self.ipc, ["window"])
        self.assertEqual(next(events)["change"], "new")

    def test_subscribing_sends_the_request_before_any_event_is_read(self):
        # sway sends events only to a connection that has already
        # subscribed, and the SUBSCRIBE went out on the consumer's first
        # next() -- so a caller that created the iterator, read the window
        # tree and only then started consuming had not been listening while
        # it looked. SwayBackend.wait_for_window is exactly that caller.
        # The send and its acknowledgement are now done by the call itself.
        self.server.settimeout(1)
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        ipc.SwaySocket.subscribe(self.ipc, ["window"])
        sent = self.server.recv(4096)
        length, message_type = HEADER.unpack(sent[len(MAGIC) : len(MAGIC) + 8])
        self.assertEqual(message_type, ipc.SUBSCRIBE)
        self.assertEqual(json.loads(sent[len(MAGIC) + 8 :][:length]), ["window"])

    def test_no_deadline_genuinely_blocks_past_the_ambient_default_timeout(self):
        # Regression: every socket carries DEFAULT_TIMEOUT from __init__ (a
        # real, auto-connected one; simulated here since the sock= test path
        # bypasses that). subscribe(deadline=None) must override it with an
        # explicit settimeout(None) before each read, or "waits
        # indefinitely" silently becomes "waits DEFAULT_TIMEOUT" -- exactly
        # the bug this whole timeout feature was added to fix, reintroduced
        # on the one path advertised as unbounded.
        self.ipc._sock.settimeout(0.05)
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))

        def send_after_delay():
            import time

            time.sleep(0.2)  # longer than the simulated ambient timeout
            self.server.sendall(
                frame({"change": "new", "container": {"id": 3}}, ipc.EVENT_FLAG | 3)
            )

        threading.Thread(target=send_after_delay, daemon=True).start()
        events = ipc.SwaySocket.subscribe(self.ipc, ["window"])
        self.assertEqual(next(events)["change"], "new")

    def test_default_timeout_is_restored_after_subscribing(self):
        # A request() made on the same connection afterwards must stay
        # protected by DEFAULT_TIMEOUT, not be left permanently blocking.
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(
            frame({"change": "new", "container": {"id": 3}}, ipc.EVENT_FLAG | 3)
        )
        events = ipc.SwaySocket.subscribe(self.ipc, ["window"], deadline=0)
        list(events)  # deadline=0 (already past) ends the generator at once
        self.assertEqual(self.ipc._sock.gettimeout(), ipc.DEFAULT_TIMEOUT)

    def test_a_queued_event_is_not_read_as_a_requests_reply(self):
        # Measured against live sway 1.12: subscribe on a connection, make
        # sway emit one event, then send GET_TREE on that same connection --
        # and the first frame back is the *event*, with keys "change",
        # "current" and "old" where a tree has "nodes". `request()` returned
        # it as the window tree, so `SwayBackend.wait_for_window`'s scan saw
        # no windows at all on the one path that shares a socket with its
        # own subscription (`_subscription_transport`'s fallback), and the
        # event that confused it was consumed as a reply and lost.
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        events = ipc.SwaySocket.subscribe(self.ipc, ["window"])
        self.server.sendall(
            frame({"change": "new", "container": {"id": 3}}, ipc.EVENT_FLAG | 3)
        )
        self.server.sendall(frame({"id": 1, "nodes": []}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"id": 1, "nodes": []})
        # And the event is not swallowed by the request that overtook it.
        self.assertEqual(next(events)["change"], "new")

    def test_a_stale_reply_left_by_an_abandoned_read_is_not_a_tree(self):
        # The other frame a shared connection can be holding: a reply to a
        # read that gave up -- the subscribe acknowledgement a handshake
        # abandoned on its deadline, below. Matching the reply type is what
        # keeps it from being handed back as the tree.
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(frame({"id": 1, "nodes": []}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"id": 1, "nodes": []})

    def test_the_subscribe_acknowledgement_is_bounded_by_the_deadline(self):
        # Regression: the handshake read used the socket's ambient
        # DEFAULT_TIMEOUT, so `wait_for_window(..., timeout=0.1)` against a
        # compositor that never acknowledged blocked for ten seconds and
        # then raised TimeoutError -- where the whole call is documented as
        # bounded by `timeout` and as returning None when it expires. The
        # ambient timeout is shortened here to keep the test quick; what
        # matters is that the deadline is the shorter of the two and that
        # expiry is an empty event stream rather than an exception.
        self.ipc._sock.settimeout(1.0)
        start = time.monotonic()
        events = ipc.SwaySocket.subscribe(
            self.ipc, ["window"], deadline=time.monotonic() + 0.05
        )
        self.assertEqual(list(events), [])
        self.assertLess(time.monotonic() - start, 0.5)

    def test_a_request_is_not_bounded_by_the_subscriptions_own_read_timeout(self):
        # A caller holding a live subscription on this connection and
        # asking it a question lands here -- `SwayBackend.wait_for_window`
        # re-reading the window list to check a queued match, or any
        # caller calling windows() inside a `window_events` loop. `_events`
        # sets the socket's timeout from its own deadline before each read
        # and is then suspended at a yield with that value still in force:
        # a few milliseconds at the end of a bounded subscription, which
        # made a request() raise TimeoutError against a compositor that
        # answered perfectly well, and None for an unbounded one, which
        # left it blocking forever -- the "no timeouts anywhere" gap
        # DEFAULT_TIMEOUT exists to close. Each request applies it itself.
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(
            frame({"change": "new", "container": {"id": 3}}, ipc.EVENT_FLAG | 3)
        )
        events = ipc.SwaySocket.subscribe(
            self.ipc, ["window"], deadline=time.monotonic() + 0.05
        )
        self.assertEqual(next(events)["change"], "new")

        def reply_after_the_subscription_would_have_expired():
            time.sleep(0.2)
            self.server.sendall(frame({"id": 1, "nodes": []}, ipc.GET_TREE))

        threading.Thread(
            target=reply_after_the_subscription_would_have_expired, daemon=True
        ).start()
        self.assertEqual(self.ipc.get_tree(), {"id": 1, "nodes": []})

    def test_closing_an_event_stream_whose_socket_has_gone_is_quiet(self):
        # Observed live (headless sway 1.12): the subscription's socket is
        # closed first -- `SwayBackend._release` does exactly that -- and
        # `_events`' own `finally` then restored DEFAULT_TIMEOUT on a
        # closed file descriptor, raising OSError(EBADF) out of the close
        # and printing "Exception ignored while closing generator" over
        # every run that abandoned a subscription. A timeout on a
        # connection nobody can read is of no consequence; failing to
        # release the generator is.
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(
            frame({"change": "new", "container": {"id": 3}}, ipc.EVENT_FLAG | 3)
        )
        events = ipc.SwaySocket.subscribe(self.ipc, ["window"])
        self.assertEqual(next(events)["change"], "new")
        self.ipc.close()
        events.close()

    def test_an_already_expired_deadline_sends_no_subscription_at_all(self):
        # Nothing is half-done: no SUBSCRIBE goes out, so the connection is
        # left with no acknowledgement pending for a later request() to
        # trip over.
        self.ipc._sock.settimeout(0.2)  # so a read that should not happen fails
        self.server.settimeout(0.2)
        events = ipc.SwaySocket.subscribe(self.ipc, ["window"], deadline=0)
        self.assertEqual(list(events), [])
        with self.assertRaises(TimeoutError):
            self.server.recv(4096)


class TestDiscovery(unittest.TestCase):
    def test_a_failed_connect_closes_the_socket_rather_than_leaking_it(self):
        # Regression: a socket() that failed to connect() was never closed.
        import os
        from unittest import mock

        created = []
        real_socket = socket.socket

        def recording_socket(*a, **kw):
            sock = real_socket(*a, **kw)
            created.append(sock)
            return sock

        with mock.patch.dict(
            os.environ, {"SWAYSOCK": "/nonexistent/path.sock"}, clear=True
        ):
            with mock.patch("socket.socket", side_effect=recording_socket):
                with self.assertRaises(OSError):
                    ipc.SwaySocket()

        self.assertEqual(len(created), 1)
        self.assertTrue(created[0]._closed)

    def test_sway_socket_needs_an_environment_variable(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(OSError):
                ipc.SwaySocket()

    def test_hyprland_needs_an_instance_signature(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(OSError):
                ipc._hypr_dir()

    def test_connect_returns_none_when_nothing_is_available(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("shutil.which", return_value=None):
                self.assertIsNone(ipc.connect_sway())
                self.assertIsNone(ipc.connect_hyprland())
                self.assertIsNone(ipc.connect_niri())

    def test_niri_socket_needs_an_environment_variable(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(OSError):
                ipc.NiriSocket()

    def test_niri_cli_fallback_is_refused_without_the_env_signature(self):
        # Same rule as swaymsg: the tool being installed proves nothing
        # about which compositor is actually running.
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("shutil.which", return_value="/usr/bin/niri"):
                self.assertIsNone(ipc.connect_niri())

    def test_niri_cli_fallback_works_once_the_socket_is_advertised(self):
        import os
        from unittest import mock

        env = {"NIRI_SOCKET": "/nonexistent/niri.sock"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("shutil.which", return_value="/usr/bin/niri"):
                self.assertIsInstance(ipc.connect_niri(), ipc.NiriCLI)

    def test_sway_cli_fallback_is_refused_without_sway_env_signature(self):
        # Regression: swaymsg merely being on PATH was enough to fall back
        # to it, even on a Hyprland session where sway is not the running
        # compositor and swaymsg would just fail on every call.
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("shutil.which", return_value="/usr/bin/swaymsg"):
                self.assertIsNone(ipc.connect_sway())

    def test_sway_cli_fallback_works_once_the_socket_is_advertised(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"SWAYSOCK": "/run/sway.sock"}, clear=True):
            with mock.patch("shutil.which", return_value="/usr/bin/swaymsg"):
                self.assertIsInstance(ipc.connect_sway(), ipc.SwayCLI)


class TestNiriWire(unittest.TestCase):
    """niri's line protocol, over a real socketpair."""

    def _transport(self, *reply_lines):
        """A NiriSocket wired to a server that answers with `reply_lines`."""
        server, client = socket.socketpair()
        self.addCleanup(server.close)
        self.received = []

        def serve():
            buffer = b""
            while b"\n" not in buffer:
                chunk = server.recv(4096)
                if not chunk:
                    return
                buffer += chunk
            self.received.append(buffer)
            for line in reply_lines:
                server.sendall(line)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)

        transport = ipc.NiriSocket(path="<pair>")
        transport._connect = lambda: client
        return transport

    def test_a_request_is_one_json_line_and_the_reply_is_unwrapped(self):
        transport = self._transport(b'{"Ok":{"Windows":[{"id":7}]}}\n')
        self.assertEqual(transport.windows(), [{"id": 7}])
        # Bare enum variants go on the wire as bare strings, not objects.
        self.assertEqual(self.received[0], b'"Windows"\n')

    def test_an_action_is_externally_tagged(self):
        transport = self._transport(b'{"Ok":"Handled"}\n')
        self.assertEqual(transport.action("FocusWindow", id=7), "Handled")
        self.assertEqual(
            json.loads(self.received[0]), {"Action": {"FocusWindow": {"id": 7}}}
        )

    def test_the_error_arm_raises_rather_than_returning_a_payload(self):
        transport = self._transport(b'{"Err":"no such window"}\n')
        with self.assertRaises(OSError) as caught:
            transport.windows()
        self.assertIn("no such window", str(caught.exception))

    def test_a_reply_split_across_reads_is_reassembled(self):
        # A long window list does not arrive in one recv(), and splitting
        # mid-token would make json.loads fail on a valid reply.
        transport = self._transport(b'{"Ok":{"Win', b'dows":[{"id":7}]}}\n')
        self.assertEqual(transport.windows(), [{"id": 7}])

    def test_two_events_arriving_in_one_read_are_yielded_separately(self):
        transport = self._transport(
            b'{"Ok":"Handled"}\n',
            b'{"WindowClosed":{"id":1}}\n{"WindowClosed":{"id":2}}\n',
        )
        events = []
        for event in transport.event_stream():
            events.append(event)
            if len(events) == 2:
                break
        self.assertEqual(
            events,
            [{"WindowClosed": {"id": 1}}, {"WindowClosed": {"id": 2}}],
        )
        self.assertEqual(self.received[0], b'"EventStream"\n')

    def test_an_unrecognisable_reply_is_an_error_not_a_silent_none(self):
        transport = self._transport(b'{"Something":1}\n')
        with self.assertRaises(OSError):
            transport.windows()


class TestNiriCLI(unittest.TestCase):
    def test_json_output_is_already_unwrapped(self):
        # `niri msg --json` prints the payload, not the Ok envelope, so the
        # CLI transport must not try to unwrap it a second time.
        calls = []

        def runner(argv):
            calls.append(argv)
            return json.dumps([{"id": 7}])

        transport = ipc.NiriCLI(runner=runner)
        self.assertEqual(transport.windows(), [{"id": 7}])
        self.assertEqual(calls[0], ["niri", "msg", "--json", "windows"])

    def test_actions_are_spelled_in_kebab_case_with_long_options(self):
        calls = []
        transport = ipc.NiriCLI(runner=lambda argv: calls.append(argv) or "")
        transport.action("FocusWindow", id=7)
        self.assertEqual(
            calls[0], ["niri", "msg", "action", "focus-window", "--id", "7"]
        )

    def test_malformed_event_lines_are_skipped(self):
        lines = ['{"WindowClosed":{"id":1}}\n', "\n", "not json\n"]
        transport = ipc.NiriCLI(streamer=lambda argv, deadline=None: iter(lines))
        self.assertEqual(list(transport.event_stream()), [{"WindowClosed": {"id": 1}}])

    def test_a_size_change_becomes_a_positional_argument(self):
        # Regression: SizeChange is an externally tagged enum over the
        # socket ({"SetFixed": 800}) and every argument here was
        # stringified into a long option, so resize_window emitted
        # `--change "{'SetFixed': 800}"` -- an argument no CLI parses.
        # niri takes the change positionally, in its own spelling.
        calls = []
        transport = ipc.NiriCLI(runner=lambda argv: calls.append(argv) or "")
        transport.action("SetWindowWidth", id=7, change={"SetFixed": 800})
        self.assertEqual(
            calls[0],
            ["niri", "msg", "action", "set-window-width", "--id", "7", "800"],
        )

    def test_every_size_change_variant_has_a_cli_spelling(self):
        for variant, amount, expected in (
            ("SetFixed", 800, "800"),
            ("SetProportion", 50, "50%"),
            ("AdjustFixed", 10, "+10"),
            ("AdjustFixed", -10, "-10"),
            ("AdjustProportion", 5, "+5%"),
        ):
            with self.subTest(variant=variant, amount=amount):
                self.assertEqual(ipc._size_change({variant: amount}), expected)

    def test_an_unknown_enum_argument_is_refused_rather_than_stringified(self):
        # Stringifying it is precisely the bug above; failing loudly is
        # the only other honest option.
        with self.assertRaises(ValueError):
            ipc._size_change({"NoSuchVariant": 1})


class TestCLIFallback(unittest.TestCase):
    def test_sway_cli_parses_json_output(self):
        transport = ipc.SwayCLI(runner=lambda argv: json.dumps({"id": 1}))
        self.assertEqual(transport.get_tree(), {"id": 1})

    def test_stream_closes_stdout_when_the_process_ends(self):
        # Regression: _stream terminated the process without closing its
        # stdout pipe.
        import subprocess
        from unittest import mock

        created = []
        real_popen = subprocess.Popen

        def recording_popen(*a, **kw):
            process = real_popen(*a, **kw)
            created.append(process)
            return process

        with mock.patch("subprocess.Popen", side_effect=recording_popen):
            list(ipc.SwayCLI._stream(["printf", "hello\n"]))

        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].stdout.closed)

    def test_hyprland_cli_parses_json_output(self):
        transport = ipc.HyprlandCLI(
            runner=lambda argv: json.dumps([{"address": "0x1"}])
        )
        self.assertEqual(transport.clients(), [{"address": "0x1"}])

    def test_hyprland_cli_sends_a_dispatch_as_one_argument(self):
        # A Lua dispatch split on whitespace survives hyprctl's rejoin only
        # by luck; the request is what the backend built, verbatim.
        seen = []

        def runner(argv):
            seen.append(argv)
            return "ok"

        transport = ipc.HyprlandCLI(runner=runner)
        request = 'hl.dsp.focus({ window = "address:0x1" })'
        self.assertEqual(transport.dispatch(request), "ok")
        self.assertEqual(seen, [["hyprctl", "dispatch", request]])

    def test_hyprland_cli_returns_a_refused_dispatch_as_the_reply(self):
        # Measured on 0.56.2: hyprctl exits 7 with the daemon's complaint on
        # stdout. The backend tells the Lua syntax from the legacy one by
        # reading that text, so it has to come back as the reply the way the
        # socket transport returns it, not vanish into an OSError.
        refusal = "')' expected near 'address'"

        def runner(argv):
            raise OSError(f"{' '.join(argv)} failed: {refusal}")

        transport = ipc.HyprlandCLI(runner=runner)
        self.assertIn(refusal, transport.dispatch("focuswindow address:0x1"))

    def test_run_names_stdout_when_stderr_is_empty(self):
        # The same hyprctl behaviour, one layer down: the complaint is on
        # stdout, and a failure message built from stderr alone was empty.
        with self.assertRaises(OSError) as ctx:
            ipc.SwayCLI._run(["sh", "-c", "echo the reason; exit 7"])
        self.assertIn("the reason", str(ctx.exception))

    def test_sway_cli_subscribe_skips_malformed_lines(self):
        lines = [
            TICK_LINE,
            '{"change":"new"}\n',
            "\n",
            "garbage\n",
            '{"change":"close"}\n',
        ]
        transport = ipc.SwayCLI(streamer=lambda argv, deadline=None: iter(lines))
        changes = [e["change"] for e in transport.subscribe(["window"])]
        self.assertEqual(changes, ["new", "close"])

    def test_the_cli_subscription_is_confirmed_before_it_is_handed_back(self):
        # A started `swaymsg -t subscribe` is not a registered subscription:
        # measured against live sway 1.12, `swaymsg -t subscribe -m
        # '["window"]'` prints nothing at all until the first real event, so
        # the parent could finish its tree scan before the child had
        # connected -- and a window opening in between was in neither
        # answer. `tick` is the i3 IPC's own answer: a client that
        # subscribes to it is sent `{"first": true, "payload": ""}` at once
        # (measured: 0.6 ms after Popen), which is a registration
        # acknowledgement on a transport that otherwise has none. It is
        # consumed here, not yielded: a caller subscribed to "window".
        read = []
        argvs = []

        def streamer(argv, deadline=None):
            argvs.append(argv)

            def lines():
                yield None  # the priming sentinel the real _stream consumes
                for line in (TICK_LINE, '{"change":"new"}\n'):
                    read.append(line)
                    yield line

            started = lines()
            next(started)
            return started

        transport = ipc.SwayCLI(streamer=streamer)
        events = transport.subscribe(["window"])
        self.assertEqual(read, [TICK_LINE])  # before a consumer read anything
        self.assertEqual(json.loads(argvs[0][-1]), ["window", "tick"])
        self.assertEqual([e["change"] for e in events], ["new"])

    def test_a_server_that_will_not_take_tick_still_gets_a_subscription(self):
        # i3 gained the tick event in 4.15 and sway has always had it, but a
        # server without it answers SUBSCRIBE with success: false and
        # swaymsg exits -- which would leave an unconfirmed subscription
        # yielding nothing at all. Falling back to the plain subscription
        # keeps the events, with the gap above, rather than losing them.
        argvs = []

        def streamer(argv, deadline=None):
            argvs.append(argv)
            requested = json.loads(argv[-1])
            lines = [] if "tick" in requested else ['{"change":"new"}\n']
            return iter(lines)

        transport = ipc.SwayCLI(streamer=streamer)
        events = transport.subscribe(["window"])
        self.assertEqual([e["change"] for e in events], ["new"])
        self.assertEqual(
            [json.loads(argv[-1]) for argv in argvs], [["window", "tick"], ["window"]]
        )

    def test_closing_the_payloads_closes_the_reader_that_owns_the_process(self):
        # The parser is a generator over the reader, and a generator that
        # has never been started runs no cleanup when it is closed -- so
        # `SwayBackend.wait_for_window`'s early return, and
        # `NiriBackend._changes`' explicit `closing(stream)`, both dropped
        # the primed reader that owns the `swaymsg`/`niri msg` child without
        # closing it. The child was then reaped by refcount finalization
        # alone, which is what both call sites say they are avoiding.
        closed = []

        def streamer(argv, deadline=None):
            def lines():
                try:
                    yield None  # the priming sentinel
                    yield TICK_LINE
                    yield '{"change":"new"}\n'
                finally:
                    closed.append(argv[0])

            started = lines()
            next(started)
            return started

        events = ipc.SwayCLI(streamer=streamer).subscribe(["window"])
        events.close()
        self.assertEqual(closed, ["swaymsg"])

        closed.clear()
        stream = ipc.NiriCLI(streamer=streamer).event_stream()
        stream.close()
        self.assertEqual(closed, ["niri"])


if __name__ == "__main__":
    unittest.main()
