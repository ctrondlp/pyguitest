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

    def test_a_title_that_is_not_utf8_does_not_cost_the_reply(self):
        body = b'{"name": "caf\xe9"}'
        self.server.sendall(MAGIC + HEADER.pack(len(body), ipc.GET_TREE) + body)
        self.assertEqual(self.ipc.get_tree(), {"name": "caf\ufffd"})

    def test_a_reply_that_is_not_json_is_an_oserror_every_time(self):
        # It was recorded as a reply still to come, and the next one was
        # thrown away in its place: that call then waited for its timeout.
        body = b"not json"
        self.server.sendall(MAGIC + HEADER.pack(len(body), ipc.GET_TREE) + body)
        with self.assertRaises(OSError) as caught:
            self.ipc.get_tree()
        self.assertIn("not JSON", str(caught.exception))
        self.server.sendall(frame({}, ipc.GET_TREE))
        with self.assertRaises(OSError):
            self.ipc.get_tree()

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

    def test_a_subscription_spends_the_credit_for_a_reply_it_swallows(self):
        """From PR #91 review: the credit must be spent wherever it is used.

        `_events` reads frames too and drops anything that is not an event.
        A stale reply swallowed there left the credit unspent, so the next
        request of that type discarded its *own* good reply as stale and
        then waited for one that would never arrive.
        """
        with mock.patch.object(ipc, "DEFAULT_TIMEOUT", 0.05):
            with self.assertRaises((TimeoutError, OSError)):
                self.ipc.get_tree()
        self.assertEqual(self.ipc._abandoned.get(ipc.GET_TREE), 1)
        # The stale reply now arrives and a subscription reads past it.
        self.server.sendall(frame({"stale": True}, ipc.GET_TREE))
        list(self.ipc._events(deadline=time.monotonic() + 0.2))
        self.assertEqual(self.ipc._abandoned.get(ipc.GET_TREE, 0), 0)
        # So the next request believes its own reply instead of discarding it.
        self.server.sendall(frame({"fresh": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"fresh": True})

    def test_a_body_that_never_starts_still_desyncs_the_connection(self):
        # From the same review: the header is already consumed, so even a
        # body read that takes zero bytes leaves the stream out of step.
        # `_recv_exactly`'s guard only fires on a *partial* read.
        body = json.dumps({"nodes": []}).encode()
        self.server.sendall(MAGIC + HEADER.pack(len(body), ipc.GET_TREE))
        with mock.patch.object(ipc, "DEFAULT_TIMEOUT", 0.05):
            with self.assertRaises((TimeoutError, OSError)):
                self.ipc.get_tree()
        self.assertIsNotNone(self.ipc._desynced)
        self.assertIn("before the", self.ipc._desynced)
        with self.assertRaises(OSError) as caught:
            self.ipc.get_tree()
        self.assertIn("no longer synchronised", str(caught.exception))

    def test_a_late_reply_does_not_confirm_a_subscribe(self):
        """From PR #91 review: the event bit alone is not the ack.

        On the shared-socket fallback a `get_tree()` that gave up still has
        its reply coming. Accepting any non-event frame took that reply as
        the SUBSCRIBE acknowledgement, so `subscribe` believed it was
        listening while the compositor had not answered the SUBSCRIBE at
        all -- and the events the caller was waiting for went nowhere.
        """
        with mock.patch.object(ipc, "DEFAULT_TIMEOUT", 0.05):
            with self.assertRaises((TimeoutError, OSError)):
                self.ipc.get_tree()
        # The stale GET_TREE reply arrives, and a real window event behind
        # it. The event is what makes the assertion below discriminating:
        # an empty stream is also what a *confirmed* handshake with nothing
        # to report looks like, so without an event waiting to be yielded
        # this passed whether the reply was taken as the acknowledgement or
        # not. A handshake that accepted it reads the event and hands it
        # over; one still waiting for a SUBSCRIBE frame drops it and times
        # out empty.
        self.server.sendall(frame({"stale": True}, ipc.GET_TREE))
        self.server.sendall(frame({"change": "new"}, ipc.EVENT_FLAG | 3))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.2)
        self.assertEqual(list(events), [], "a GET_TREE reply confirmed the subscribe")
        # And the stale reply was consumed, so its credit is spent.
        self.assertEqual(self.ipc._abandoned.get(ipc.GET_TREE, 0), 0)

    def test_a_real_acknowledgement_still_confirms_the_subscribe(self):
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(frame({"change": "new"}, ipc.EVENT_FLAG | 3))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.3)
        self.assertEqual(next(iter(events)), {"change": "new"})

    def test_a_spent_budget_does_not_take_a_live_subscription_down(self):
        """From PR #91 review: nothing was sent, so nothing should be undone.

        A `subscribe` whose deadline has already passed sends no SUBSCRIBE
        -- but it took the "unsubscribed" exit, which clears the flag and
        the queue. The i3 IPC has no unsubscribe, so the connection was
        still subscribed and sway still sending: the earlier
        subscription's queued events were discarded and `request` stopped
        collecting more. One `wait_for_window` running out of time took
        the previous one's stream down with it.
        """
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.3)
        # An event reaches the socket ahead of a request's reply, so
        # `request` reads it and queues it for the subscription above.
        self.server.sendall(frame({"change": "new"}, ipc.EVENT_FLAG | 3))
        self.server.sendall(frame({"ok": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"ok": True})
        self.assertEqual(self.ipc._queued_events, [{"change": "new"}])
        # Now a second subscribe with nothing left to spend.
        spent = self.ipc.subscribe(["window"], deadline=time.monotonic() - 1)
        self.assertEqual(list(spent), [])
        self.assertTrue(self.ipc._subscribed, "a live subscription was marked off")
        self.assertEqual(next(iter(events)), {"change": "new"})

    def test_an_abandoned_acknowledgement_cannot_confirm_the_next_subscribe(self):
        # Ours is still in the socket when the deadline expires, so without
        # the credit it would confirm the next handshake -- which would then
        # be listening to a subscription the compositor never registered.
        empty = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.05)
        self.assertEqual(list(empty), [])
        self.assertEqual(self.ipc._abandoned.get(ipc.SUBSCRIBE), 1)
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        again = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.2)
        self.assertEqual(list(again), [], "the stale ack confirmed a new subscribe")
        # The stale one was spent, and this handshake then abandoned its own
        # acknowledgement in turn -- so the credit is back to exactly one,
        # not zero and not two.
        self.assertEqual(self.ipc._abandoned.get(ipc.SUBSCRIBE), 1)

    def test_events_are_not_queued_for_a_consumer_that_has_gone(self):
        """From PR #91 review: the shared socket stayed subscribed forever.

        The i3 IPC has no unsubscribe, so once this connection has sent
        SUBSCRIBE sway keeps sending it events. A consumer that stopped
        reading -- a `wait_for_window` returning on its first match -- left
        every later `request()` queueing those events for nobody: the list
        grew for the life of the connection, and a *later* subscription was
        handed that backlog as though it had just happened.
        """
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.2)
        list(events)  # the consumer reads to the end and goes away
        self.assertFalse(self.ipc._subscribed)
        # Now an event and a reply arrive on the same socket.
        self.server.sendall(frame({"change": "new"}, ipc.EVENT_FLAG | 3))
        self.server.sendall(frame({"ok": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"ok": True})
        self.assertEqual(self.ipc._queued_events, [], "queued for nobody")

    def test_an_event_is_still_kept_while_someone_is_subscribed(self):
        # The behaviour this must not break: an event a request overtakes on
        # its way to its own reply is exactly the one the subscription is
        # waiting for, and is handed over first.
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 1)
        self.server.sendall(frame({"change": "new"}, ipc.EVENT_FLAG | 3))
        self.server.sendall(frame({"ok": True}, ipc.GET_TREE))
        self.assertEqual(self.ipc.get_tree(), {"ok": True})
        self.assertEqual(next(iter(events)), {"change": "new"})

    def test_an_unread_iterator_still_releases_the_subscription(self):
        """From the second review: an unstarted generator runs no `finally`.

        `wait_for_window` finds its match in the existing-window scan and
        closes this iterator without reading an event -- the common case --
        so the subscription stayed marked live and every later `request()`
        went on keeping event frames for a consumer that had gone.
        """
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 1)
        self.assertTrue(self.ipc._subscribed)
        events.close()  # never read from
        self.assertFalse(self.ipc._subscribed, "closing unread left it live")

    def test_frames_from_before_the_acknowledgement_are_not_delivered(self):
        # The previous consumer's events are still in the socket, because the
        # i3 IPC has no unsubscribe. sway answers in order, so anything ahead
        # of this SUBSCRIBE's acknowledgement predates the subscription.
        self.server.sendall(frame({"change": "stale"}, ipc.EVENT_FLAG | 3))
        self.server.sendall(frame({"success": True}, ipc.SUBSCRIBE))
        self.server.sendall(frame({"change": "fresh"}, ipc.EVENT_FLAG | 3))
        events = self.ipc.subscribe(["window"], deadline=time.monotonic() + 0.4)
        self.assertEqual([e["change"] for e in events], ["fresh"])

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

        self.server_thread = threading.Thread(target=serve, daemon=True)
        self.server_thread.start()
        self.addCleanup(self.server_thread.join, 2)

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

    def test_an_unanswered_event_stream_respects_the_deadline(self):
        """From PR #91 review: the acknowledgement read ignored the budget.

        The read that consumes niri's "Handled" reply ran under whatever
        timeout `_connect` left on the socket -- DEFAULT_TIMEOUT -- so a
        `wait_for_window(..., timeout=0.1)` against a compositor slow to
        answer blocked for ten seconds, where that call is documented as
        bounded by its own timeout.
        """
        transport = self._transport()  # a server that answers nothing
        start = time.monotonic()
        events = list(transport.event_stream(deadline=time.monotonic() + 0.2))
        elapsed = time.monotonic() - start
        self.assertEqual(events, [])
        self.assertLess(elapsed, 3, f"waited {elapsed:.1f}s for the acknowledgement")

    def test_an_already_expired_deadline_sends_nothing_at_all(self):
        transport = self._transport()
        self.assertEqual(
            list(transport.event_stream(deadline=time.monotonic() - 1)), []
        )
        # Joined before the assertion, not asserted against a worker still
        # running: `self.received` is appended to by the server thread, so
        # reading it straight after the call would have passed on the race
        # alone -- a request that *was* sent might simply not have been
        # recorded yet. `event_stream` closes the client socket on its way
        # out, which ends the server's recv() and so the thread, whether it
        # saw a request or not.
        self.server_thread.join(2)
        self.assertFalse(self.server_thread.is_alive())
        self.assertEqual(self.received, [], "it asked for a stream it could not read")

    def _dribbling(self, ack):
        """A NiriSocket whose server sends `ack`, then bytes with no newline.

        The shape a per-line timeout cannot bound: every fragment arrives
        well inside the budget, and no line is ever completed, so a timeout
        reset once per line is a fresh full budget for each of them.
        """
        server, client = socket.socketpair()
        self.addCleanup(server.close)
        stop = threading.Event()
        self.addCleanup(stop.set)
        self.received = []

        def serve():
            buffer = b""
            while b"\n" not in buffer:
                chunk = server.recv(4096)
                if not chunk:
                    return
                buffer += chunk
            self.received.append(buffer)
            server.sendall(ack)
            while not stop.wait(0.02):
                try:
                    server.sendall(b"x")
                except OSError:
                    return

        self.server_thread = threading.Thread(target=serve, daemon=True)
        self.server_thread.start()
        transport = ipc.NiriSocket(path="<pair>")
        transport._connect = lambda: client
        return transport

    def test_a_fragment_dribble_cannot_outlast_the_deadline(self):
        """From PR #91 review: the deadline belongs on every recv().

        It was recomputed once per *line*, and one `next()` on the line
        reader can cost several recv() calls. A peer sending bytes with no
        newline among them therefore got a full fresh budget per fragment,
        and the read stayed open indefinitely under a deadline that had
        long passed -- which is the one thing the deadline exists to stop.

        Read on a thread because the failure is a hang, not a wrong
        answer: a straight `list()` here would never return.
        """
        transport = self._dribbling(b'{"Ok":"Handled"}\n')
        events = []
        done = threading.Event()

        def drain():
            events.extend(transport.event_stream(deadline=time.monotonic() + 0.3))
            done.set()

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        self.assertTrue(
            done.wait(6), "still reading fragments six seconds past a 0.3s deadline"
        )
        self.assertEqual(events, [])

    def test_a_buffered_event_is_not_handed_over_past_the_deadline(self):
        """A line already in hand is still bounded by the deadline.

        The acknowledgement and both events arrive in one recv(), so the
        second event is sitting in the reader's buffer while the caller
        works through the first. Draining the buffer regardless delivered
        it well past the budget the caller asked to be bounded by.
        """
        transport = self._transport(
            b'{"Ok":"Handled"}\n{"WindowClosed":{"id":1}}\n{"WindowClosed":{"id":2}}\n'
        )
        events = []
        for event in transport.event_stream(deadline=time.monotonic() + 0.2):
            events.append(event)
            time.sleep(0.25)  # the budget runs out while the caller works
        self.assertEqual(events, [{"WindowClosed": {"id": 1}}])

    def test_a_protocol_refusal_still_raises_rather_than_going_quiet(self):
        # The budget must not swallow a real refusal: niri answering with an
        # error is a fault to report, not an empty stream.
        transport = self._transport(b'{"Err":"no such request"}\n')
        with self.assertRaises(OSError) as caught:
            list(transport.event_stream(deadline=time.monotonic() + 2))
        self.assertIn("refused the request", str(caught.exception))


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

    def test_sway_cli_ends_options_before_the_command(self):
        # Regression: a negative coordinate -- what `move_window` builds for
        # an output laid out left of or above the origin -- was parsed as
        # swaymsg's own option. Measured on swaymsg 1.12: `swaymsg [con_id=7]
        # floating enable, move absolute position -100 -50` answered
        # `swaymsg: invalid option -- '1'` and a usage dump, since GNU getopt
        # permutes and finds an option anywhere in the argv.
        seen = []

        def runner(argv):
            seen.append(argv)
            return "ok"

        ipc.SwayCLI(runner=runner).run_command(
            "[con_id=7] floating enable, move absolute position -100 -50"
        )
        self.assertEqual(seen[0][:2], ["swaymsg", "--"])
        self.assertIn("-100", seen[0])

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


class TestTheCliLineBuffer(unittest.TestCase):
    """From PR #91 review: select() watches the pipe, readline() the buffer.

    When two lines reach stdout in one write, a single read takes both. The
    second then sits in the reader's buffer where `select` cannot see it, so
    a pipe that goes quiet stranded it until the deadline -- and the caller
    waited out a notification it had already been sent.
    """

    def test_two_lines_written_at_once_are_both_yielded(self):
        # printf emits both in one write, and then the process exits, so
        # nothing further ever makes the pipe readable.
        lines = list(ipc.SwayCLI._stream(["printf", "first\nsecond\n"], deadline=None))
        self.assertEqual([line.strip() for line in lines], ["first", "second"])

    def test_a_quiet_pipe_does_not_strand_a_buffered_line(self):
        """The same shape with a deadline, and a writer that stays open.

        `printf` alone exits, and its exit closes the pipe -- and EOF *is*
        readability, so `select` returns at once and the end-of-stream
        branch flushes the buffer. That made this pass against the reader
        it was written to catch. The `sleep` holds the pipe open and quiet
        instead, which is the real subscription's shape: a compositor that
        sent two events in one write and then had nothing more to say.
        """
        stream = ipc.SwayCLI._stream(
            ["sh", "-c", "printf 'tick\nevent\n'; sleep 5"],
            deadline=time.monotonic() + 5,
        )
        self.addCleanup(stream.close)
        start = time.monotonic()
        got = [next(stream).strip(), next(stream).strip()]
        elapsed = time.monotonic() - start
        self.assertEqual(got, ["tick", "event"])
        self.assertLess(elapsed, 3, "the second line waited on a quiet pipe")

    def test_a_buffered_line_is_not_handed_over_past_the_deadline(self):
        """Handing the buffer over early must not mean handing it over late.

        Both lines arrive in one write, so the second is in the reader's
        buffer while the caller works through the first. Draining it
        regardless delivered an event the caller's budget no longer
        covered -- and the caller acts on every line it is handed.
        """
        stream = ipc.SwayCLI._stream(
            ["sh", "-c", "printf 'tick\nevent\n'; sleep 5"],
            deadline=time.monotonic() + 0.2,
        )
        self.addCleanup(stream.close)
        got = []
        for line in stream:
            got.append(line.strip())
            time.sleep(0.25)  # the budget runs out while the caller works
        self.assertEqual(got, ["tick"])

    def test_a_final_line_with_no_newline_is_still_yielded(self):
        lines = list(ipc.SwayCLI._stream(["printf", "no-newline"], deadline=None))
        self.assertEqual([line.strip() for line in lines], ["no-newline"])


class TestTheCliDecoder(unittest.TestCase):
    """From the second review: `os.read` splits wherever the pipe flushes."""

    def test_a_multibyte_character_split_across_reads_survives(self):
        """A chunk boundary inside e-acute gave two replacement characters.

        Octal escapes, so printf writes the raw bytes: passing the
        characters instead would hand subprocess an already-decoded string
        and test nothing about a split.

        Two writes with a pause between them, because one `printf` put both
        bytes in a single write -- and a single write is a single `os.read`,
        where even a chunk-by-chunk decoder gets the pair together and
        decodes them correctly. The split has to fall at a read boundary to
        be the split this is about.
        """
        lines = list(
            ipc.SwayCLI._stream(
                ["sh", "-c", r"printf 'caf\303'; sleep 0.3; printf '\251\n'"],
                deadline=None,
            )
        )
        self.assertEqual([line.strip() for line in lines], ["café"])


if __name__ == "__main__":
    unittest.main()
