"""Compositor IPC over unix sockets.

Speaking the documented socket protocol directly is better than shelling out to
the compositor's CLI on every axis that matters: no runtime tool requirement, no
process spawn per query, a versioned wire format instead of scraped output, and
a persistent connection that can stream events.

Stdlib only -- `socket`, `struct`, `json`. The CLI adapters remain as fallbacks
for setups where the socket is not reachable but the tool is.
"""

import codecs
import contextlib
import json
import os
import re
import select
import socket
import struct
import subprocess
import time

__all__ = [
    "SwaySocket",
    "SwayCLI",
    "HyprlandSocket",
    "HyprlandCLI",
    "NiriSocket",
    "NiriCLI",
    "connect_sway",
    "connect_hyprland",
    "connect_niri",
]

_AF_UNIX: int = getattr(socket, "AF_UNIX", -1)
"""The Unix socket address family, looked up rather than named.

CPython does not define `socket.AF_UNIX` on Windows, and mypy's Windows view of
`socket` agrees, so naming it made a Windows type check fail for a code path no
Windows machine runs: sway, i3, Hyprland and niri are Unix-socket compositors.
Where it is missing this is -1, which makes the connection attempt fail with an
`OSError` -- the failure `connect()` already treats as "no compositor there" --
rather than an `AttributeError` from inside the backend."""

DEFAULT_TIMEOUT = 10
"""Seconds before an unbounded socket read or subprocess call gives up.

Applied everywhere a request has no caller-supplied deadline of its own, so
a compositor that stops answering fails loudly instead of hanging the
process -- the "no timeouts anywhere" gap the request/subscribe paths had.
"""

_MIN_TIMEOUT = 0.001
"""The smallest read bound a spent budget is allowed to become.

Not zero: `socket.settimeout(0)` puts the socket in *non-blocking* mode and
leaves it there for every later request on the same connection, so a budget
that had run out would stop being one call's problem and become the
connection's. A millisecond fails fast and keeps the socket blocking."""


def _bounded_timeout(deadline, default=DEFAULT_TIMEOUT):
    """`default`, or what is left of `deadline`, whichever is nearer.

    `deadline` is a `time.monotonic()` value, or None for "no budget but
    the default". Clamped to `_MIN_TIMEOUT` so an expired budget never
    reaches `settimeout` as zero or a negative.
    """
    if deadline is None:
        return default
    return max(_MIN_TIMEOUT, min(default, deadline - time.monotonic()))


# -- sway / i3 -------------------------------------------------------------

_MAGIC = b"i3-ipc"
_HEADER = struct.Struct("=II")  # payload length, message type
_HEADER_SIZE = len(_MAGIC) + _HEADER.size

RUN_COMMAND = 0
SUBSCRIBE = 2
GET_OUTPUTS = 3
GET_TREE = 4
EVENT_FLAG = 0x80000000

_TICK = "tick"
"""The i3 IPC event a subscription is acknowledged by. See `SwayCLI.subscribe`."""

_GONE = object()
"""`next()`'s default where the difference from a real payload has to be told."""


class SwaySocket:
    """The i3/sway IPC protocol.

    Framing is a 6-byte magic string, then payload length and message type as
    native-endian uint32s, then the payload. Replies use the same frame; event
    messages are distinguished by the high bit of the type.
    """

    def __init__(self, path=None, sock=None):
        # `sock` is for tests: an already-connected socket bypasses discovery.
        """Connect to the sway IPC socket, or use an already-connected `sock`."""
        self._abandoned: dict[int, int] = {}
        """Replies this connection asked for and never read, per message type.

        A request that gives up on its deadline leaves its reply in the
        socket. Type matching alone cannot skip it when the *retry* asks for
        the same type -- `reply_type == message_type` matches the stale frame
        and returns it, so a `get_tree()` that timed out and was retried
        answered with the window list from before the timeout, silently. The
        count here is how many frames of that type to discard before
        believing one. Raised by `request`, spent in its read loop.
        """
        self._desynced: str | None = None
        """Why this connection can no longer be framed, or None while it can.

        Set when a read gives up *after* consuming a frame header: the body
        bytes stay in the socket with nothing to attribute them to, so the
        next read takes payload for a header and fails with "bad IPC magic",
        which describes neither the cause nor the fix. Counting cannot
        recover it -- the byte stream itself is out of step -- so the
        connection says so and refuses rather than guessing.
        """
        self._subscribed = False
        """Whether a consumer is reading events from this connection.

        Only meaningful on the shared-socket fallback, and it exists
        because the i3 IPC has no *unsubscribe*: once this connection
        has sent SUBSCRIBE, sway goes on sending it events for as long
        as it is open. A consumer that stopped reading -- a
        `wait_for_window` that returned on its first match -- used to
        leave every later `request()` queueing those events for
        nobody, so the list grew for the life of the connection and a
        *later* subscription was handed that whole stale backlog as
        its first events. Kept only while somebody will read them.
        """
        self._queued_events: list = []
        """Event payloads `request()` read while looking for its own reply.

        One connection carries both directions, so a subscription's events
        arrive interleaved with replies -- see `request` for the
        measurement. Held here rather than dropped, because the event a
        request overtakes is exactly the one a `wait_for_window` on this
        connection is waiting for; `_events` yields these first.
        """
        if sock is not None:
            self.path, self._sock = path, sock
            return
        self.path = path or os.environ.get("SWAYSOCK") or os.environ.get("I3SOCK")
        if not self.path:
            raise OSError("no SWAYSOCK or I3SOCK in the environment")
        self._sock = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(DEFAULT_TIMEOUT)
        try:
            self._sock.connect(self.path)
        except OSError:
            self._sock.close()
            raise

    def close(self):
        """Close the socket."""
        self._sock.close()

    def __enter__(self):
        """Return self; the socket is connected already."""
        return self

    def __exit__(self, *exc):
        """Close the socket on the way out, and never swallow the exception."""
        self.close()
        return False

    def _recv_exactly(self, count):
        """Read exactly `count` bytes, looping over short reads.

        A failure *after* some of them have been consumed desynchronises the
        connection: the bytes are gone from the socket and nothing will ever
        account for them, so the next read takes the middle of a frame for a
        frame header. Recorded here rather than at either call site, because
        it is equally true of the header and of the body -- a live test cut a
        reply ten bytes into its fourteen-byte header, which a body-only
        guard did not notice, and the next request then failed with "bad IPC
        magic" describing neither the cause nor the fix.
        """
        chunks = []
        remaining = count
        while remaining:
            try:
                chunk = self._sock.recv(remaining)
            except Exception as exc:
                if remaining != count:
                    self._desynced = (
                        f"a read gave up after {count - remaining} of {count} "
                        f"bytes ({type(exc).__name__}), so the rest of that "
                        "frame is still in the socket with nothing to account "
                        "for it"
                    )
                raise
            if not chunk:
                raise OSError("compositor closed the IPC connection")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _send(self, message_type, payload=b""):
        """Send one framed message."""
        if isinstance(payload, str):
            payload = payload.encode()
        self._sock.sendall(_MAGIC + _HEADER.pack(len(payload), message_type) + payload)

    def _read(self):
        """Read one framed message and return (type, parsed payload).

        A read that gives up after consuming part of a frame -- header or
        body -- desynchronises the connection for good; `_recv_exactly`
        records that rather than leaving it to surface later as "bad IPC
        magic" on an unrelated call. See `_desynced`.
        """
        self._require_synced()
        header = self._recv_exactly(_HEADER_SIZE)
        if not header.startswith(_MAGIC):
            raise OSError("bad IPC magic; not a sway socket")
        length, message_type = _HEADER.unpack(header[len(_MAGIC) :])
        try:
            body = self._recv_exactly(length)
        except Exception as exc:
            # Even a body read that consumed *nothing* desynchronises here:
            # the header is already out of the socket, so whatever follows
            # has no frame in front of it. `_recv_exactly`'s own guard only
            # fires on a partial read, which is why this one stays.
            if self._desynced is None:
                self._desynced = (
                    f"a read gave up before the {length}-byte body of a frame "
                    "whose header had already been consumed "
                    f"({type(exc).__name__})"
                )
            raise
        try:
            # "replace", because a window title is whatever bytes its
            # application set, and one title that is not UTF-8 must not cost
            # the whole window list.
            return message_type, json.loads(body.decode("utf-8", "replace") or "null")
        except ValueError as exc:
            # Consumed whole, so the framing is intact, but the callers record
            # a reply they did not get as still to come and would throw the
            # next one away for it.
            self._desynced = f"a reply was not JSON ({exc})"
            raise OSError(
                f"the compositor sent a reply that is not JSON: {exc}"
            ) from exc

    def _keep_event(self, body):
        """Hold an event frame for the subscription, or drop it.

        Dropped when nothing is subscribed: see `_subscribed`. An event
        nobody will ever read is not data, it is a leak -- and worse, a
        later subscription would be handed it as though it had just
        happened.
        """
        if self._subscribed:
            self._queued_events.append(body)

    def _abandon(self, message_type):
        """Record that a reply of this type was asked for and never read.

        Whoever reads next must skip it, or they take ours for theirs.
        """
        self._abandoned[message_type] = self._abandoned.get(message_type, 0) + 1

    def _spend_abandoned(self, message_type):
        """Consume one abandoned-reply credit for `message_type`.

        True when this frame belonged to an earlier request, so the
        caller should read past it. Shared by `request` and `_events`
        because either can be the one that consumes it -- a subscription
        on this connection reads frames too, and dropping one there
        without spending the credit left the next request discarding its
        own reply and waiting for one that never came.
        """
        stale = self._abandoned.get(message_type, 0)
        if not stale:
            return False
        self._abandoned[message_type] = stale - 1
        return True

    def _require_synced(self):
        """Refuse to frame anything on a connection known to be out of step."""
        if self._desynced is not None:
            raise OSError(
                f"this sway IPC connection is no longer synchronised: "
                f"{self._desynced}. Open a new connection."
            )

    def request(self, message_type, payload=b"", deadline=None):
        """Send a request and return the reply to *this* request.

        The frame type is checked rather than assumed, because one
        connection can be carrying a subscription at the same time: the
        high bit marks an event, and anything else is some earlier
        request's reply. Measured against live sway 1.12 -- subscribe on a
        connection, make sway emit one event, then send GET_TREE on that
        same connection, and the first frame back is the *event*, a payload
        with keys "change", "current" and "old" where a tree has "nodes".
        Returned unexamined, that was the window list
        `SwayBackend.wait_for_window` scanned, so it found no windows at
        all and the event that overtook the reply was consumed as one and
        lost. `_subscription_transport` opens a second socket precisely to
        keep the two apart, and falls back to sharing this one when it
        cannot -- which is the path this makes safe rather than merely
        survivable.

        Events read on the way are kept for the subscription to yield.
        A reply of some other type is discarded: the only way one is
        waiting is a read that gave up, which is the subscribe
        acknowledgement `subscribe` abandons on its deadline, and reading
        past it is how this connection resynchronises.

        `deadline` caps the wait: a caller working to a budget of its own
        passes a `time.monotonic()` value and the reads are bounded by
        whichever of it and DEFAULT_TIMEOUT is nearer, which is what stops
        a 100 ms `wait_for_window` from spending ten seconds inside the
        liveness check it makes once a title has matched. Never a
        non-positive timeout: a spent budget becomes the smallest positive
        one, so the read fails fast rather than `settimeout(0)` leaving the
        socket non-blocking for every later request on it.

        DEFAULT_TIMEOUT is applied here rather than inherited, because a
        subscription on this same connection leaves its *own* read timeout
        in force: `_events` recomputes one from its deadline before every
        read and is then suspended at a yield with that value still set --
        a few milliseconds at the end of a bounded subscription, which
        made this raise TimeoutError against a compositor that answered
        perfectly well, and None for an unbounded one, which left it
        blocking forever. Each request bounds its own reads; `_events`
        recomputes its own before each of its, so neither disturbs the
        other.
        """
        self._require_synced()
        self._sock.settimeout(_bounded_timeout(deadline))
        self._send(message_type, payload)
        pending = True
        try:
            while True:
                reply_type, body = self._read()
                if reply_type & EVENT_FLAG:
                    self._keep_event(body)
                elif reply_type != message_type:
                    # Another request's reply, abandoned on its deadline, and
                    # reading past it is how this connection resynchronises.
                    # Its credit is spent here too: a timed-out SUBSCRIBE
                    # acknowledgement consumed by a `get_tree()` without
                    # spending one left the next `subscribe()` discarding its
                    # own fresh acknowledgement as stale.
                    self._spend_abandoned(reply_type)
                else:
                    if self._spend_abandoned(message_type):
                        # An earlier request of this type gave up and left
                        # its reply behind; this frame is that one, not ours.
                        continue
                    pending = False
                    return body
        finally:
            if pending:
                # We asked and did not read the answer; see `_abandon`.
                self._abandon(message_type)

    def get_tree(self, deadline=None):
        """The full window tree, optionally bounded by the caller's budget."""
        return self.request(GET_TREE, deadline=deadline)

    def get_outputs(self):
        """Every output sway knows about."""
        return self.request(GET_OUTPUTS)

    def run_command(self, command):
        """Run a sway command string."""
        return self.request(RUN_COMMAND, command)

    def subscribe(self, events=("window",), deadline=None):
        """Subscribe now, and return a generator of event payloads.

        Not itself a generator, and that is the whole point: a generator
        body does not run until the first `next()`, so the SUBSCRIBE
        message used to go out only once a consumer started reading. sway
        sends an event to a connection that has already subscribed and to
        no other, so a caller that created the iterator, read the window
        tree and *then* began consuming had not been listening while it
        looked -- and a window that opened in between was in neither
        answer. `SwayBackend.wait_for_window` is exactly that caller, and
        is split the same way for the same reason. The request and its
        acknowledgement happen here; only the reading is deferred.

        **`deadline` bounds the handshake too.** It used to bound only the
        reading, so the acknowledgement was read under the socket's ambient
        DEFAULT_TIMEOUT: a `wait_for_window(..., timeout=0.1)` against a
        compositor that answered the SUBSCRIBE slowly or not at all blocked
        for ten seconds and then raised `TimeoutError`, where that call is
        documented as bounded by its own timeout and as returning None once
        it expires. An expired deadline is an empty event stream rather than
        an exception, which is how the wait reaches its normal "no window"
        answer -- and the existing-window scan it does either way still
        runs. Measured on live sway 1.12 the acknowledgement takes 0.07 ms,
        so this costs a working compositor nothing.
        """
        if self._expired(deadline):
            # Nothing is sent at all: a half-done handshake would leave an
            # acknowledgement pending for the next request() to trip over.
            # And nothing is torn down either -- see `_no_stream`.
            return self._no_stream()
        self._send(SUBSCRIBE, json.dumps(list(events)))
        self._subscribed = True
        if not self._acknowledged(deadline):
            return self._unsubscribed()
        stream = self._subscription(deadline)
        next(stream)  # the priming sentinel; see `_subscription`
        return stream

    @staticmethod
    def _expired(deadline):
        """Whether `deadline` (a time.monotonic() value) has already passed."""
        return deadline is not None and deadline - time.monotonic() <= 0

    def _unsubscribed(self):
        """An empty event stream, with the socket left as `request` needs it.

        The timeout is restored on this path too, for the reason `_events`
        restores it on its own: a request() made on this connection
        afterwards must still be protected by DEFAULT_TIMEOUT.

        Nothing is reading events after this, so anything already held for
        a consumer is dropped -- see `_subscribed`.
        """
        self._subscribed = False
        self._queued_events.clear()
        self._sock.settimeout(DEFAULT_TIMEOUT)
        return iter(())

    def _no_stream(self):
        """An empty stream that leaves an existing subscription alone.

        `_unsubscribed`'s counterpart, for the one path that sends no
        SUBSCRIBE at all: a call whose budget was already spent. The two
        looked interchangeable -- both answer with no events -- but the i3
        IPC has no unsubscribe, so a connection that subscribed earlier is
        still subscribed, and sway goes on sending to it. `_subscribed` is
        what makes `request` queue the events it reads instead of dropping
        them, so tearing that state down because *this* call had no budget
        left silenced a live subscription and discarded what it had
        already collected -- a `wait_for_window` whose timeout had run out
        taking the previous one down with it.

        The timeout is still restored, for the reason `_unsubscribed`
        gives: a request() afterwards must be protected by
        DEFAULT_TIMEOUT.
        """
        self._sock.settimeout(DEFAULT_TIMEOUT)
        return iter(())

    def _acknowledged(self, deadline):
        """Read the SUBSCRIBE acknowledgement, bounded by `deadline`.

        False where it did not arrive in time, which `subscribe` turns into
        an empty stream. An event frame read here is kept rather than
        mistaken for the acknowledgement -- a connection subscribing a
        second time can have one waiting -- the same way `request` keeps
        them.

        **The frame type is matched, not just the event bit.** Accepting any
        non-event frame meant a late reply to an earlier, timed-out request
        confirmed this handshake: on the shared-socket fallback a `GET_TREE`
        that gave up still has its reply coming, and taking that as the
        acknowledgement left `subscribe` believing it was listening when the
        SUBSCRIBE had not been answered yet. Such a frame belongs to another
        request, so its abandoned-reply credit is spent here exactly as
        `_events` spends one, and reading continues.

        **An acknowledgement abandoned on the deadline is recorded**, for
        the same reason `request` records its own: ours is still in the
        socket, and without the credit it would confirm the *next*
        SUBSCRIBE -- which would then be listening to a subscription the
        compositor had never registered.
        """
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self._abandon(SUBSCRIBE)
                        return False
                    self._sock.settimeout(remaining)
                message_type, _body = self._read()
                if message_type & EVENT_FLAG:
                    # Dropped, not kept. sway answers in order, so anything
                    # arriving *before* this SUBSCRIBE's acknowledgement was
                    # generated before the subscription existed -- the
                    # previous consumer's, still in the socket because the i3
                    # IPC has no unsubscribe. Queueing them handed the new
                    # subscription a stale backlog as its first events, which
                    # clearing `_queued_events` could not prevent because the
                    # frames had not been read yet. The acknowledgement is
                    # the boundary.
                    continue
                if message_type == SUBSCRIBE:
                    if not self._spend_abandoned(SUBSCRIBE):
                        return True
                    # An earlier handshake's acknowledgement, not ours.
                else:
                    self._spend_abandoned(message_type)
        except TimeoutError:
            self._abandon(SUBSCRIBE)
            return False
        finally:
            self._sock.settimeout(DEFAULT_TIMEOUT)

    def _subscription(self, deadline):
        """`_events`, with cleanup that survives an unread iterator.

        Primed one step before it is handed over, which is what arms the
        `finally` below: a generator that has never started runs no
        cleanup at all when it is closed or collected. That is exactly
        the common case here -- `SwayBackend.wait_for_window` finds its
        match in the existing-window scan and closes this iterator
        without reading a single event -- and the subscription then
        stayed marked live, so every later `request()` went on keeping
        event frames for a consumer that had gone.
        """
        try:
            yield None  # consumed by `subscribe`
            yield from self._events(deadline)
        finally:
            self._subscribed = False
            self._queued_events.clear()

    def _events(self, deadline):
        """Yield event payloads until `deadline` (a time.monotonic() value).

        `deadline=None` blocks indefinitely, as before -- explicitly, via
        settimeout(None) before every read: the socket already carries
        DEFAULT_TIMEOUT from __init__, so leaving that ambient timeout in
        place here would silently cap "indefinitely" at DEFAULT_TIMEOUT
        instead of genuinely waiting forever. The socket's timeout is
        recomputed before every read, so a real deadline is a true
        wall-clock bound across the whole subscription -- not a per-event
        one that resets whenever an unrelated event arrives. Either way,
        DEFAULT_TIMEOUT is restored on exit so a request() made on this same
        connection afterwards stays protected too.

        Anything a `request()` on this connection read on its way to its own
        reply comes out here first, in arrival order -- see `request`.
        """
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    self._sock.settimeout(remaining)
                else:
                    self._sock.settimeout(None)
                if self._queued_events:
                    yield self._queued_events.pop(0)
                    continue
                message_type, body = self._read()
                if message_type & EVENT_FLAG:
                    yield body
                else:
                    # Not an event, so it is some earlier request's reply,
                    # abandoned on its deadline -- and reading past it here is
                    # what resynchronises this connection. The credit
                    # `request` raised for that reply has to be spent *here*
                    # too: otherwise the next request of the same type
                    # discards its own good reply as stale and then waits for
                    # one that will never arrive.
                    self._spend_abandoned(message_type)
        except TimeoutError:
            return
        finally:
            # The consumer is done, so events kept for it are not data any
            # more -- see `_subscribed`. sway goes on sending them (the i3
            # IPC has no unsubscribe), and queueing them for nobody grew the
            # list for the life of the connection and handed a later
            # subscription a stale backlog as its first events.
            self._subscribed = False
            self._queued_events.clear()
            # OSError suppressed because the connection is already closed
            # on the ordinary order of a release: `SwayBackend._release`
            # closes the subscription's socket, and this generator is
            # closed or finalised after it. Restoring a timeout on a
            # descriptor nobody can read is of no consequence -- but
            # raising here printed "Exception ignored while closing
            # generator" over every such run (seen on live headless sway
            # 1.12), and on an explicit close() it propagated to whoever
            # called it.
            with contextlib.suppress(OSError):
                self._sock.settimeout(DEFAULT_TIMEOUT)


class SwayCLI:
    """Fallback transport using swaymsg, for when the socket is unreachable."""

    def __init__(self, runner=None, streamer=None):
        """Wrap swaymsg, optionally with injected runner and streamer."""
        self._runner = runner or self._run
        self._streamer = streamer or self._stream

    @staticmethod
    def _run(argv):
        """Run `argv` and return stdout, raising if it fails or hangs."""
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=DEFAULT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise OSError(f"{' '.join(argv)} timed out") from exc
        if result.returncode != 0:
            # hyprctl prints a refused dispatch to stdout and exits non-zero
            # with stderr empty (0.56.2, measured), so a message built from
            # stderr alone said "failed: " and nothing more.
            detail = result.stderr.strip() or result.stdout.strip()
            raise OSError(f"{' '.join(argv)} failed: {detail}")
        return result.stdout

    @staticmethod
    def _stream(argv, deadline=None):
        """Start `argv` now, and return a generator of its stdout lines.

        `deadline` is a time.monotonic() value; None blocks indefinitely.

        Spawned here rather than inside the generator, for the reason
        `SwaySocket.subscribe` gives one layer up: a `swaymsg -t subscribe`
        that has not been started is not a subscription, however early the
        iterator was created, so a caller that created it and then read the
        window tree was listening to nothing while it looked.

        The reader is primed one step before it is handed back, which is
        what arms its cleanup: a generator that has never started runs no
        `finally`, so a caller that dropped the iterator unread would
        otherwise have left the process running and its pipe open.
        """
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        # stdout=PIPE guarantees a pipe, but Popen's own type only promises
        # one when text/bytes mode is known statically, which it is not
        # here -- assert once rather than re-deriving "not None" every use.
        assert process.stdout is not None
        lines = SwayCLI._lines(process, process.stdout, deadline)
        next(lines)  # the priming sentinel; see above
        return lines

    @staticmethod
    def _lines(process, stdout, deadline):
        """Yield stdout lines until `deadline`, then stop the process.

        Uses select() rather than iterating the pipe directly, since a plain
        readline() blocks with no way to bound how long it waits.

        **The line buffer is this generator's own, not the file object's**,
        because the two readiness questions are not the same one. `select`
        watches the *pipe*; `readline` reads whatever Python has already
        pulled off it. When the startup tick and a window event reach stdout
        together, one read takes both -- the tick is returned and the event
        sits in the file object's buffer, where the next `select` cannot see
        it, so a pipe that then goes quiet stranded that event until the
        deadline and the caller waited out a notification it had already
        been sent. Whole lines held here are handed over *before* the pipe is
        waited on, which is the only order that cannot lose one.

        Yields `None` once before anything else, which `_stream` consumes:
        that is what starts this generator, and only a started generator
        runs the `finally` that terminates the process.
        """
        try:
            yield None
            buffer = ""
            # An incremental decoder, because `os.read` splits wherever the
            # pipe happens to flush: a two-byte character arriving as
            # b"\xc3" then b"\xa9" decoded chunk-by-chunk gives two
            # replacement characters instead of "e-acute". The decoder keeps
            # the half-character until its partner arrives.
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            descriptor = stdout.fileno()
            while True:
                while "\n" in buffer:
                    if deadline is not None and deadline - time.monotonic() <= 0:
                        # "Until `deadline`" has to hold for a line already
                        # in hand, too. One read can take a backlog of
                        # several, and the consumer acts on each one it is
                        # handed -- so draining the buffer regardless let a
                        # busy stream deliver events well past the budget
                        # the caller asked to be bounded by.
                        return
                    line, buffer = buffer.split("\n", 1)
                    yield line + "\n"
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    ready, _, _ = select.select([descriptor], [], [], remaining)
                    if not ready:
                        return
                chunk = os.read(descriptor, 65536)
                if not chunk:
                    # End of stream: flush whatever the decoder still holds,
                    # then a final line with no newline behind it is still a
                    # line -- dropping it would lose the last event of a
                    # subscription the compositor closed cleanly.
                    buffer += decoder.decode(b"", True)
                    if buffer:
                        yield buffer
                    return
                buffer += decoder.decode(chunk)
        finally:
            process.terminate()
            process.wait()
            stdout.close()

    def close(self):
        """Nothing to release; each call is its own process."""
        pass

    def get_tree(self, deadline=None):
        """The full window tree, refused outright once `deadline` has passed.

        `deadline` cannot *cap* the call the way `SwaySocket.get_tree`
        caps its reads: the runner is an injection seam taking an argv and
        nothing else -- every fake in the suite, and `HyprlandCLI` and
        `NiriCLI`, share it -- so threading a per-call timeout through it
        would change that protocol for all of them, which is the cost
        `SwayBackend._still_open` used to decline the whole bound over.
        What it can do is not start a ten-second subprocess on behalf of a
        caller that has no time left to wait for it, and say so in the
        currency a bounded caller already handles.

        So on this fallback path a budget that is spent is honored
        exactly and a budget that is merely *short* is not: a swaymsg
        begun with a millisecond left still runs under DEFAULT_TIMEOUT.
        The socket transport, which is what a real sway session uses,
        honors both.
        """
        if deadline is not None and deadline - time.monotonic() <= 0:
            raise TimeoutError("the wait's budget was spent before swaymsg ran")
        return json.loads(self._runner(["swaymsg", "-t", "get_tree", "-r"]))

    def get_outputs(self):
        """Every output sway knows about."""
        return json.loads(self._runner(["swaymsg", "-t", "get_outputs", "-r"]))

    def run_command(self, command):
        """Run a sway command string.

        `--` first, because a sway command can begin a word with a minus and
        swaymsg parses its own options out of the whole argv with GNU getopt
        -- which permutes, so it finds one anywhere. `move absolute position
        -100 -50`, which `WindowBackend.move_window` builds for an output
        laid out left of or above the origin, came back as `swaymsg: invalid
        option -- '1'` and a usage dump; the socket transport, which sends
        the string rather than an argv, was unaffected. Measured against
        swaymsg 1.12: the same command with positive coordinates reaches the
        socket lookup, with negative ones dies in argument parsing, and with
        `--` in front reaches the socket lookup again.
        """
        return self._runner(["swaymsg", "--", *command.split()])

    def subscribe(self, events=("window",), deadline=None):
        """Start the subscription now, and return its event payloads.

        Split like `SwaySocket.subscribe`, and for the same reason: the
        default streamer spawns `swaymsg -t subscribe` when it is called,
        so by the time this returns the subscription exists rather than
        waiting on a consumer's first read.

        **A spawned `swaymsg` is not yet a registered subscription**, and
        that gap needed closing separately: the child still has to connect
        to sway and send SUBSCRIBE, and measured against live sway 1.12
        `swaymsg -t subscribe -m '["window"]'` prints nothing whatever
        until the first real event -- so there was no way to tell
        registration from silence, and `SwayBackend.wait_for_window`'s tree
        scan (1.5 ms through `swaymsg -t get_tree`, against 0.6 ms for the
        child to register) could finish first, leaving a window that opened
        in between in neither answer.

        `tick` is the i3 IPC's own answer to that. A client subscribing to
        it is sent `{"first": true, "payload": ""}` the moment its
        subscription is registered -- measured on stdout 0.6 ms after
        Popen, and as an event frame on the socket -- so asking for it
        alongside whatever the caller wanted turns a silent transport into
        one that acknowledges. The tick is consumed here, and later ones
        (any IPC client can SEND_TICK) are filtered out by `_parse`: a
        caller subscribed to "window" is not handed tick payloads.

        A server that will not take `tick` at all answers SUBSCRIBE with
        `success: false`, which makes swaymsg exit -- i3 gained the event in
        4.15, so this is only a very old i3. That is the one case the
        confirmation cannot be had, and it falls back to the plain
        subscription rather than to no subscription at all.
        """
        requested = list(events)
        payloads = self._payloads(
            self._streamer(self._subscribe_argv([*requested, _TICK]), deadline),
            confirm=True,
        )
        if payloads is not None:
            return payloads
        return self._payloads(self._streamer(self._subscribe_argv(requested), deadline))

    @staticmethod
    def _subscribe_argv(events):
        """The `swaymsg -t subscribe` command line for `events`."""
        return ["swaymsg", "-t", "subscribe", "-m", json.dumps(list(events))]

    @staticmethod
    def _payloads(lines, confirm=False):
        """Start the parser over `lines`, and return its payload generator.

        Primed one step before it is handed back, for the reason `_stream`
        primes its reader: only a started generator runs its `finally`, and
        this one's `finally` is what closes `lines` -- the primed reader
        that owns the child process and its pipe. Unprimed, closing or
        dropping this parser reached neither, so the child outlived the
        call that spawned it until the interpreter's own reference counting
        happened to collect the chain -- which is exactly what
        `SwayBackend.wait_for_window`'s early return and
        `NiriBackend._changes`' `closing(stream)` each say they are not
        relying on.

        With `confirm`, the subscription's own first `tick` is waited for
        here too -- see `subscribe` -- and None comes back if the stream
        ended before one arrived, meaning there is no subscription to hand
        over.
        """
        payloads = SwayCLI._parse(lines, awaiting_tick=confirm)
        next(payloads)  # the priming sentinel
        if confirm and next(payloads, _GONE) is _GONE:
            return None
        return payloads

    @staticmethod
    def _parse(lines, awaiting_tick=False):
        """Yield one parsed payload per line, skipping blank and malformed.

        `None` comes out once before anything else -- the priming sentinel
        `_payloads` consumes -- and once more when the subscription's first
        `tick` arrives, if one is being waited for.

        Tick payloads are never yielded as events: `{"first": ..., "payload":
        ...}` is the shape sway sends for them (measured), and it is not
        something a caller subscribed to "window" asked about.
        """
        try:
            yield None
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if isinstance(payload, dict) and "first" in payload:
                    if awaiting_tick:
                        awaiting_tick = False
                        yield None  # the subscription is registered
                    continue
                yield payload
        finally:
            close = getattr(lines, "close", None)
            if close is not None:
                close()


# -- Hyprland --------------------------------------------------------------


def _hypr_dir():
    """Locate the running Hyprland instance's socket directory."""
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not signature:
        raise OSError("HYPRLAND_INSTANCE_SIGNATURE is not set")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    for base in ([f"{runtime}/hypr"] if runtime else []) + ["/tmp/hypr"]:
        path = f"{base}/{signature}"
        if os.path.isdir(path):
            return path
    raise OSError("no Hyprland instance directory found")


class HyprlandSocket:
    """Hyprland's request socket: write a command, read until EOF."""

    def __init__(self, path=None):
        """Locate the Hyprland request socket."""
        self.path = path or f"{_hypr_dir()}/.socket.sock"

    def close(self):
        """Nothing to release; each request opens its own socket."""
        pass

    def _request(self, command):
        """Send a command and read the reply until end of stream."""
        with socket.socket(_AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(DEFAULT_TIMEOUT)
            sock.connect(self.path)
            sock.sendall(command.encode())
            chunks = []
            while True:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")

    def json(self, command):
        """Run a command in JSON mode and parse the reply."""
        return json.loads(self._request(f"j/{command}") or "null")

    def dispatch(self, command):
        """Run a dispatch command."""
        return self._request(f"dispatch {command}")

    def clients(self):
        """Every open window."""
        return self.json("clients")

    def active_window(self):
        """The focused window, as raw JSON."""
        return self.json("activewindow")

    def monitors(self):
        """Every monitor."""
        return self.json("monitors")

    def active_workspace(self):
        """The currently focused workspace, as raw JSON."""
        return self.json("activeworkspace")


class HyprlandCLI:
    """Fallback transport using hyprctl."""

    def __init__(self, runner=None):
        """Wrap hyprctl, optionally with an injected runner."""
        self._runner = runner or SwayCLI._run

    def close(self):
        """Nothing to release; each call is its own process."""
        pass

    def json(self, command):
        """Run a command in JSON mode and parse the reply."""
        return json.loads(self._runner(["hyprctl", "-j", command]) or "null")

    def dispatch(self, command):
        """Run a dispatch command and return the daemon's reply text.

        The request goes as one argument: hyprctl joins what it is given
        with spaces regardless, and a Lua dispatch split on whitespace and
        rejoined is only accidentally the same string. A non-zero exit is
        not raised here: hyprctl exits 7 with the daemon's complaint on
        stdout when a dispatch is refused (0.56.2, measured), and the socket
        transport hands that same text back as the reply, which is what
        `HyprlandBackend._dispatch` reads to tell the two syntaxes apart and
        to refuse with a reason. Raising instead hid the text behind
        "failed: " and made the CLI transport unusable on a modern daemon.

        A *missing* `hyprctl` is the exception, and keeps its own error. It
        is an `OSError` too, so it used to come back as a reply string and
        `HyprlandBackend._checked` reported "hyprland refused" -- a refusal
        attributed to a daemon that was never asked, which sends whoever
        reads it looking at window rules instead of at the PATH.
        """
        try:
            return self._runner(["hyprctl", "dispatch", command])
        except FileNotFoundError:
            raise
        except OSError as exc:
            return str(exc)

    def clients(self):
        """Every open window."""
        return self.json("clients")

    def active_window(self):
        """The focused window, as raw JSON."""
        return self.json("activewindow")

    def monitors(self):
        """Every monitor."""
        return self.json("monitors")

    def active_workspace(self):
        """The currently focused workspace, as raw JSON."""
        return self.json("activeworkspace")


# -- selection -------------------------------------------------------------


def connect_sway():
    """Prefer the socket; fall back to swaymsg; None if neither works.

    The CLI fallback still requires SWAYSOCK or I3SOCK to be set: swaymsg
    being on PATH proves nothing by itself -- it could be a leftover
    install, or present alongside a different running compositor -- so it
    is only trusted once sway/i3 is the one actually advertising a socket.
    """
    try:
        return SwaySocket()
    except OSError:
        pass
    if not (os.environ.get("SWAYSOCK") or os.environ.get("I3SOCK")):
        return None
    import shutil

    return SwayCLI() if shutil.which("swaymsg") else None


def connect_hyprland():
    """Open a Hyprland transport: socket first, then hyprctl, else None."""
    try:
        socket_path = f"{_hypr_dir()}/.socket.sock"
        if os.path.exists(socket_path):
            return HyprlandSocket(socket_path)
    except OSError:
        pass
    import shutil

    return HyprlandCLI() if shutil.which("hyprctl") else None


# -- niri ------------------------------------------------------------------


def _niri_reply(reply):
    """Unwrap one niri Reply, raising on the error arm.

    A Reply is `{"Ok": <response>}` or `{"Err": "message"}`, and a Response
    is an externally tagged enum -- `{"Windows": [...]}` -- or a bare string
    for the payload-free `"Handled"`. Unwrapping the single key here keeps
    every caller working in plain payloads rather than envelopes, and makes
    the two transports agree: `niri msg --json` prints the payload already
    unwrapped, so only the socket sees the envelope at all.
    """
    if not isinstance(reply, dict) or ("Ok" not in reply and "Err" not in reply):
        raise OSError(f"unexpected niri reply: {reply!r}")
    if "Err" in reply:
        raise OSError(f"niri refused the request: {reply['Err']}")
    body = reply["Ok"]
    if isinstance(body, dict) and len(body) == 1:
        return next(iter(body.values()))
    return body


class NiriSocket:
    """niri's IPC socket: one JSON line out, one JSON line back.

    A connection per request, like HyprlandSocket and unlike SwaySocket.
    niri documents that requests are processed separately with time passing
    between them, so holding one connection open buys no atomicity -- and a
    held connection cannot serve requests once an event stream has started,
    which is the trap the sway backend needs a second socket to avoid.
    """

    def __init__(self, path=None):
        """Locate the niri socket, from `path` or $NIRI_SOCKET."""
        resolved = path or os.environ.get("NIRI_SOCKET")
        if not resolved:
            raise OSError("NIRI_SOCKET is not set")
        self.path: str = resolved

    def close(self):
        """Nothing to release; each request opens its own socket."""
        pass

    def _connect(self):
        """Open a connection to the niri socket."""
        sock = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(DEFAULT_TIMEOUT)
        try:
            sock.connect(self.path)
        except OSError:
            sock.close()
            raise
        return sock

    @staticmethod
    def _send(sock, request):
        """Write one request as a single JSON line."""
        sock.sendall(json.dumps(request).encode() + b"\n")

    @staticmethod
    def _lines(sock, pending=b"", deadline=None):
        """Yield complete lines from `sock`, buffering partial reads.

        Every reply and every event is one line, but nothing guarantees a
        recv() lands on that boundary -- a long window list arrives in
        several chunks, and two events can arrive in one.

        `deadline` is a time.monotonic() value, and it is **this
        generator** that applies it, before every recv() and before every
        line handed over. Its caller cannot: one `next()` here can cost
        several recv() calls, so a timeout the caller set per line was a
        fresh full budget for each fragment, and a peer dribbling bytes
        with no newline among them could hold the read open indefinitely
        under a deadline that had long passed. None leaves the socket's
        own timeout alone, which is what `request` wants -- whatever
        `_connect` set -- and lets `event_stream` block indefinitely when
        it was given no budget.
        """
        while True:
            while b"\n" in pending:
                if deadline is not None and deadline - time.monotonic() <= 0:
                    return
                line, pending = pending.split(b"\n", 1)
                if line.strip():
                    yield line
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                sock.settimeout(remaining)
            chunk = sock.recv(8192)
            if not chunk:
                if pending.strip():
                    yield pending
                return
            pending += chunk

    def request(self, request):
        """Send one request and return its unwrapped payload."""
        with self._connect() as sock:
            self._send(sock, request)
            for line in self._lines(sock):
                return _niri_reply(json.loads(line))
        raise OSError("niri closed the connection without replying")

    def windows(self):
        """Every open window."""
        return self.request("Windows")

    def outputs(self):
        """Every output, as a name -> output mapping."""
        return self.request("Outputs")

    def workspaces(self):
        """Every workspace."""
        return self.request("Workspaces")

    def action(self, name, **arguments):
        """Perform one niri action, named as in the IPC enum."""
        return self.request({"Action": {name: arguments}})

    def event_stream(self, deadline=None):
        """Yield events until `deadline`, a time.monotonic() value.

        Requesting the stream ends this connection's request/reply life --
        niri stops reading requests and writes events forever -- so this
        opens its own socket and never shares one with request().

        **`deadline` bounds the acknowledgement too**, not just the events
        after it. The read that consumes niri's "Handled" reply used to run
        under whatever timeout `_connect` left on the socket -- DEFAULT_TIMEOUT
        -- so a `wait_for_window(..., timeout=0.1)` against a compositor slow
        to answer the EventStream request blocked for ten seconds, where that
        call is documented as bounded by its own timeout. An expired budget is
        an empty stream, which is how the wait reaches its ordinary "no
        window" answer; a genuine protocol refusal still raises out of
        `_niri_reply`, and the socket is closed either way.
        """
        sock = self._connect()
        try:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                sock.settimeout(remaining)
            self._send(sock, "EventStream")
            # One generator across both reads below, not two. Its buffer
            # holds whatever arrived alongside the acknowledgement, and
            # events do arrive in the same recv() as it -- a second
            # generator built for the event loop would start with an empty
            # buffer and those events would be gone. It also owns the
            # socket timeout from here on, recomputing it before every
            # recv(): see `_lines`.
            lines = self._lines(sock, deadline=deadline)
            try:
                line = next(lines, None)
            except TimeoutError:
                return
            if line is None:
                return
            _niri_reply(json.loads(line))  # the "Handled" acknowledgement
            while True:
                if deadline is None:
                    # No budget means wait indefinitely for events, where
                    # `_connect` left DEFAULT_TIMEOUT on the socket for the
                    # request/reply life it was opened for. Lowered only
                    # here, past the handshake, so an unbounded caller is
                    # still not left hanging on a compositor that never
                    # acknowledges the subscription at all.
                    sock.settimeout(None)
                try:
                    line = next(lines)
                except (StopIteration, TimeoutError):
                    return
                yield json.loads(line)
        finally:
            sock.close()


class NiriCLI:
    """Fallback transport using `niri msg`.

    `niri msg --json` prints the response payload already unwrapped, so
    these return exactly what NiriSocket does after _niri_reply.
    """

    def __init__(self, runner=None, streamer=None):
        """Wrap `niri msg`, optionally with injected runner and streamer."""
        self._runner = runner or SwayCLI._run
        self._streamer = streamer or SwayCLI._stream

    def close(self):
        """Nothing to release; each call is its own process."""
        pass

    def _json(self, *arguments):
        """Run one `niri msg --json` subcommand and parse its output."""
        return json.loads(self._runner(["niri", "msg", "--json", *arguments]) or "null")

    def windows(self):
        """Every open window."""
        return self._json("windows")

    def outputs(self):
        """Every output, as a name -> output mapping."""
        return self._json("outputs")

    def workspaces(self):
        """Every workspace."""
        return self._json("workspaces")

    def action(self, name, **arguments):
        """Perform one niri action.

        The CLI spells actions in kebab case and takes their scalar fields
        as long options, so FocusWindow{id: 7} becomes
        `action focus-window --id 7`.

        Not every field is a scalar, though, and treating them all as one
        emitted an argument nothing could parse. niri's SizeChange is an
        externally tagged enum over the socket -- `{"SetFixed": 800}` --
        and `str()` on that dict produced
        `--change "{'SetFixed': 800}"`, so `resize_window` was broken on
        this transport for as long as it has existed. The CLI takes the
        change as a *positional* argument in its own spelling instead
        (`set-window-width --id 7 800`), which `_size_change` renders;
        positionals are collected and appended after the options, since
        that is the only place clap accepts them.

        Still unexercised against a live niri, like the rest of this
        transport -- see docs/developers/structure.md.
        """
        argv = ["niri", "msg", "action", _kebab(name)]
        positional = []
        for key, value in arguments.items():
            if isinstance(value, dict):
                positional.append(_size_change(value))
                continue
            argv += [f"--{_kebab(key)}", str(value)]
        return self._runner(argv + positional)

    def event_stream(self, deadline=None):
        """Start the stream now, and return its events.

        One JSON object per line, blank and malformed ones skipped, and the
        reader closed with the parser, which is `SwayCLI._payloads` --
        borrowed rather than copied, the way this
        class already borrows `SwayCLI._run` and `_stream`. Not a generator
        itself, for the reason `SwaySocket.subscribe` gives: the streamer
        spawns `niri msg event-stream` when it is called, so by the time
        this returns the subscription exists rather than waiting on a
        consumer's first read -- which is what lets the stream's opening
        snapshot be `NiriBackend.wait_for_window`'s existing-window source.
        """
        argv = ["niri", "msg", "--json", "event-stream"]
        return SwayCLI._payloads(self._streamer(argv, deadline))


_SIZE_CHANGE = {
    "SetFixed": "{}",
    "SetProportion": "{}%",
    "AdjustFixed": "{:+}",
    "AdjustProportion": "{:+}%",
}
"""niri's SizeChange variants, as its CLI spells them.

The socket takes the enum as JSON (`{"SetFixed": 800}`); the CLI parses
one string per variant instead -- a bare number is SetFixed, a trailing
`%` makes it a proportion, and a leading sign makes it an adjustment.
Transcribed from the `niri-ipc` crate's own FromStr, same as the rest of
this transport."""


def _size_change(value):
    """One niri enum argument in the CLI's own spelling.

    Raises rather than guessing at a variant this does not know: an
    unrecognized one would otherwise be stringified into an argument niri
    rejects, which is exactly the failure this function exists to end.
    """
    if len(value) == 1:
        ((variant, amount),) = value.items()
        if variant in _SIZE_CHANGE:
            return _SIZE_CHANGE[variant].format(amount)
    raise ValueError(
        f"cannot spell {value!r} for `niri msg action`; known variants are "
        + ", ".join(sorted(_SIZE_CHANGE))
    )


def _kebab(name):
    """CamelCase or snake_case to the kebab case the niri CLI expects."""
    if "_" in name:
        return name.replace("_", "-")
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


def connect_niri():
    """Prefer the socket; fall back to `niri msg`; None if neither works.

    Same rule as connect_sway: `niri` being on PATH proves nothing on its
    own, so the CLI is only trusted once NIRI_SOCKET says niri is the
    compositor actually running.
    """
    try:
        transport = NiriSocket()
        if os.path.exists(transport.path):
            return transport
    except OSError:
        pass
    if not os.environ.get("NIRI_SOCKET"):
        return None
    import shutil

    return NiriCLI() if shutil.which("niri") else None
