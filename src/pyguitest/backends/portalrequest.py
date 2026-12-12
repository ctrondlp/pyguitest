"""The XDG portal request/response dance, shared by every portal backend.

Every portal method that can show UI works the same way: the immediate D-Bus
reply is only a handle, and the real result -- including whether the user
clicked Allow -- arrives later as a Response signal on that handle. Two
backends here need it against two different interfaces (RemoteDesktop for
injection, Screenshot for pixels), and the interesting part is a race that
is easy to reintroduce, so it lives in one place rather than being copied.

The race: subscribing only *after* the call returns loses a fast,
non-interactive response, which can be emitted before the subscription
exists -- the wait then blocks forever on a signal that already came and
went. It was reproduced repeatedly in eiinput.py, which performs the same
negotiation. The fix is the one xdg-desktop-portal documents: pick the
`handle_token` yourself, derive the request object path from it, and
subscribe *before* issuing the call.
"""

from __future__ import annotations

import contextlib
import uuid

from ..errors import BackendUnavailable, PortalTimeout

__all__ = [
    "gio",
    "available",
    "BUS_NAME",
    "OBJECT_PATH",
    "DEFAULT_TIMEOUT",
    "call",
    "request",
    "close_session",
]

BUS_NAME = "org.freedesktop.portal.Desktop"
OBJECT_PATH = "/org/freedesktop/portal/desktop"
REQUEST_INTERFACE = "org.freedesktop.portal.Request"
SESSION_INTERFACE = "org.freedesktop.portal.Session"

DEFAULT_TIMEOUT = 60
"""Seconds to wait for a Response before giving up, for requests that can
show UI -- generous, since a user has to see and answer the dialog.

Bounded at all because the alternative is worse than a late answer: a portal
that accepts the call and then dies (or a Response delivered to a path
nobody is listening on) sends nothing, and an unbounded `loop.run()` then
blocks the calling thread forever, with no fd to poll and no way to
interrupt it. A caller who genuinely wants to wait indefinitely can pass
`timeout=None`.
"""


def gio():
    """Import Gio and GLib, or return None.

    Same PyGObject dependency the atspi extra already needs -- see
    docs/developers/adr-001-dependencies.md.
    """
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
        return None
    return Gio, GLib


def available():
    """Whether the library the portal backends need is importable."""
    return gio() is not None


def call(modules, connection, interface, method, signature, args):
    """Call one portal method, returning its raw GVariant reply.

    Raises BackendUnavailable, not a raw GLib.Error, when the call itself
    fails -- most notably when the running portal backend does not
    implement `interface` at all. `Environment.has_portal` only means a
    portal *service* is reachable, not that a given interface is behind
    it -- xdg-desktop-portal-gtk, the fallback used where a desktop ships no
    interface-specific backend of its own, was found to implement neither
    RemoteDesktop nor Screenshot -- so a caller who trusted that heuristic
    needs a clean, typed failure here rather than an unwrapped D-Bus
    exception escaping the package's own error model.

    Deliberately catches every failure the same way, transient or not:
    `CompositeBackend._grab` treats a `PyGUITestError` from a member as
    permanent and blacklists that member for the rest of the composite's
    lifetime, which now also happens for a momentary portal hiccup, not
    just a genuinely missing interface. Accepted, not fixed here -- it
    widens a tradeoff `_grab` already makes deliberately ("the failure is
    a property of the installation, not of the moment"), and the
    alternative -- a raw `GLib.Error` crashing the whole composite capture
    outright, which is what happened before this wrapping existed -- is
    worse.
    """
    Gio, GLib = modules
    parameters = GLib.Variant(signature, args)
    try:
        return connection.call_sync(
            BUS_NAME,
            OBJECT_PATH,
            interface,
            method,
            parameters,
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )
    except Exception as exc:
        raise BackendUnavailable(
            f"the portal call {interface}.{method} failed: {exc}"
        ) from exc


def close_session(modules, connection, session_handle):
    """End a portal session, swallowing whatever goes wrong.

    A session lives in xdg-desktop-portal, not in this process, and stays
    there until `Session.Close()` or until the D-Bus connection that
    created it drops -- and that connection is GLib's *shared* session-bus
    singleton, which outlives any one session. So nothing reclaims a
    session on its own: a process that negotiates and walks away leaves a
    standing input grant behind, and one that negotiates repeatedly
    accumulates them until it exits.

    Failures are swallowed deliberately. This runs during cleanup, usually
    on a session the portal may already have dropped (it restarted, or the
    user revoked the grant), and there is nothing a caller could do with
    the failure -- least of all when it would be raised over the top of an
    exception already unwinding.
    """
    Gio, _GLib = modules
    with contextlib.suppress(Exception):
        connection.call_sync(
            BUS_NAME,
            session_handle,
            SESSION_INTERFACE,
            "Close",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )


def request(
    modules, connection, interface, method, signature, args, timeout=DEFAULT_TIMEOUT
):
    """Call a method that returns a Request handle, and await its reply.

    `args` must end with the options dict; a `handle_token` is added to it
    here, since the token is what makes subscribing before the call
    possible at all.

    The handle the call actually returns is subscribed to as well when it
    differs from the derived path -- the spec says it should not, but a
    portal is free to hand back something else, and the fake in
    tests/test_portal_dbusmock.py does exactly that. Listening on both is
    strictly safer than trusting either alone.

    Waits at most `timeout` seconds for the Response, raising
    `PortalTimeout` if none arrives; `timeout=None` waits indefinitely,
    which is what this did unconditionally before -- see DEFAULT_TIMEOUT for
    why that is no longer the default.

    Returns `(code, results)`: the portal's own response code (0 is
    success) and its results dictionary.
    """
    Gio, GLib = modules
    *leading, options = args
    token = uuid.uuid4().hex
    options = dict(options)
    options["handle_token"] = GLib.Variant("s", token)
    sender = connection.get_unique_name()[1:].replace(".", "_")
    expected = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

    loop = GLib.MainLoop()
    result: dict = {}
    subscriptions: list = []
    timed_out = False

    def on_response(_conn, _sender, _path, _iface, _signal, params, *_):
        """Record the first reply and quit the loop; later replies are ignored."""
        if result:  # both subscriptions may fire; first reply wins
            return
        result["code"], result["results"] = params.unpack()
        loop.quit()

    def on_timeout():
        """Stop the loop and record that it timed out rather than finished."""
        # Recorded rather than inferred from an empty `result` afterwards: a
        # Response carrying no results is legitimate (SelectDevices answers
        # with an empty dict), so "did this end because it timed out" has to
        # be a fact, not a deduction.
        nonlocal timed_out
        timed_out = True
        loop.quit()
        return False  # one-shot; GLib drops the source when this is False

    def subscribe(path):
        """Subscribe to Response on one path, keeping the handle alive."""
        subscriptions.append(
            connection.signal_subscribe(
                BUS_NAME,
                REQUEST_INTERFACE,
                "Response",
                path,
                None,
                Gio.DBusSignalFlags.NONE,
                on_response,
                None,
            )
        )

    subscribe(expected)
    try:
        (handle,) = call(
            modules, connection, interface, method, signature, (*leading, options)
        ).unpack()
        if handle != expected:
            subscribe(handle)
        # A fake connection may answer synchronously, before run() is ever
        # reached; running the loop then would block with nothing left to
        # deliver it.
        if not result:
            source = None
            if timeout is not None:
                source = GLib.timeout_add_seconds(timeout, on_timeout)
            try:
                loop.run()
            finally:
                # Leaving a live source holds a reference to this closure
                # and fires it into a dead loop on some later request, so
                # it has to go -- but only if it is still there. on_timeout
                # returns False, which makes GLib drop the source itself,
                # and removing it again is not merely redundant: GLib logs
                # "Source ID N was not found when attempting to remove it"
                # every time, which is noise on the one path where the
                # output is being read for a reason.
                if source is not None and not timed_out:
                    GLib.source_remove(source)
    finally:
        for subscription in subscriptions:
            connection.signal_unsubscribe(subscription)
    # `not result`, not `timed_out` alone: both sources can be ready in one
    # main-context iteration -- the portal answers as the clock runs out,
    # GLib dispatches the Response and the timeout without handing control
    # back in between -- and the timeout then won an argument it had already
    # lost. A recorded reply was discarded and the caller was told the
    # portal never answered, which for Start() reads as an unanswered
    # consent dialog the user had in fact just approved.
    if timed_out and not result:
        raise PortalTimeout(method, timeout)
    return result["code"], result["results"]
