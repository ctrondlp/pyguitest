"""Read where the pointer is, via `org.freedesktop.portal.InputCapture`.

The read half of what `eiinput.py` is for the write direction. Every other
input capability in this package injects; this is the one that receives
real input from the user's own devices, which the portal only ever hands
over when the compositor decides to -- see `Session.
wait_for_pointer_activation` for exactly what that means and why it is not
a query.

The protocol driving is `libei.portal.InputCaptureSession`, not here, for
the same reason `RemoteDesktopSession` lives there rather than in
`eiinput.py`: it is ~700 lines of Request/Response plumbing that belongs to
one library, reusable by any caller of python-libei, not only this one.
What is here is the translation into pyguitest's own error vocabulary and
the one piece of business logic InputCaptureSession does not own --
choosing where to put the pointer barriers.

**Live-validated 2026-09-12**, on GNOME Shell 51.rc/Wayland: the session
negotiated, `wait_for_pointer_activation()` returned on a real edge
crossing with a `cursor_position` the compositor supplied, and
`release()`/`disable()`/`close()` all completed -- see `docs/validation.md`
for that run and the independent C client that agreed with it. Chances to
run it are still the scarce thing: verifying it needs a user to click
through the consent dialog and then accept that their pointer will be
diverted away from their own desktop for the length of the test, which is
why it went unrun for as long as it did. Unit-tested against a fake backend
as well; see `tests/test_inputcapture.py`.
"""

from __future__ import annotations

import contextlib

from ..capabilities import Capability, CapabilitySet
from ..errors import BackendUnavailable, PermissionRequired, PyGUITestError
from .base import GUIBackend

# eiinput's probe, not a copy of it: the two backends must agree on which
# sessions python-libei is usable on, and a fix to the probe (a tightened
# except, a new is_available() signature when the python-libei floor moves)
# applied to one hand copy and not the other would advertise INPUT_CAPTURE
# and refuse injection -- or the reverse -- on the same box. See that
# function's docstring for why both failure modes (python-libei absent,
# PyGObject absent) collapse to the same None.
from .eiinput import _portal

__all__ = ["InputCaptureBackend", "available"]

_POINTER = 2
"""The POINTER bit of libei.portal.DeviceType's mask.

Named rather than spelled 2 twice: it is both what this backend asks for
and the one bit its single operation needs granted."""

_DEFAULT_CAPABILITIES = _POINTER


def available():
    """Whether python-libei's portal module is usable here.

    Also checks for `InputCaptureSession` itself, not only that `libei.
    portal` imports: the module has carried `RemoteDesktopSession` since
    0.3.0, so an installed-but-too-old python-libei would otherwise pass
    this check and only fail once this backend actually tried to negotiate
    -- an `AttributeError` from deep inside `__init__` instead of a clear
    answer here. `pyproject.toml`'s `eiinput` extra floor is newer
    than that, to make this the untaken path, not the only guard against it.
    """
    portal = _portal()
    return portal is not None and hasattr(portal, "InputCaptureSession")


class InputCaptureBackend(GUIBackend):
    """One negotiated InputCapture session, serving `Capability.INPUT_CAPTURE`.

    Opt-in only, like `PortalBackend` and `LibeiBackend` -- construction can
    raise a real, interactive consent dialog, so a plain `connect()` must
    never reach this by surprise. Name it explicitly: ``connect(backend=
    "inputcapture")``.
    """

    name = "inputcapture"

    def __init__(
        self,
        connection=None,
        capabilities=_DEFAULT_CAPABILITIES,
        persist_mode=0,
        restore_token=None,
    ):
        """Negotiate an InputCapture portal session.

        `capabilities`/`persist_mode`/`restore_token` are the same three
        knobs `LibeiBackend`/`PortalBackend` already expose, with the same
        meaning -- see `LibeiBackend.__init__` for the persistence
        round-trip. `capabilities` defaults to POINTER alone: this backend
        has exactly one operation, and asking for KEYBOARD or TOUCHSCREEN
        too would only make the consent dialog list permissions nothing
        here uses.
        """
        portal = _portal()
        if portal is None:
            raise BackendUnavailable(
                "python-libei[portal] is not installed, or PyGObject is "
                "missing; pip install 'pyguitest[eiinput]' supplies both "
                "(see README)"
            )
        if not hasattr(portal, "InputCaptureSession"):
            raise BackendUnavailable(
                "this python-libei is too old for InputCaptureSession "
                "(needs 0.5.0+); pip install --upgrade "
                "'python-libei[portal]'"
            )
        self._portal = portal
        self._requested = int(capabilities)
        """The device-type mask this session asked the portal for.

        Recorded for the debug line and for anyone reading a session back;
        the capability itself turns on the *pointer* grant alone, since that
        is the only device `wait_for_pointer_activation` can use."""
        self.restore_token = None
        """The token to reuse next time, or None if the portal issued none."""
        try:
            self._session = portal.InputCaptureSession.negotiate(
                connection=connection,
                capabilities=portal.DeviceType(capabilities),
                persist_mode=portal.PersistMode(persist_mode),
                restore_token=restore_token,
            )
        except portal.PortalDeniedError as exc:
            raise PermissionRequired(
                Capability.INPUT_CAPTURE, self.name, str(exc)
            ) from exc
        except portal.PortalTimeoutError as exc:
            # Nobody answered the dialog, which is not a missing portal.
            error = PermissionRequired(Capability.INPUT_CAPTURE, self.name, str(exc))
            error.restore_token = getattr(exc, "restore_token", None)
            raise error from exc
        except portal.PortalError as exc:
            # PortalVersionError, an unreachable session bus, or any other
            # portal-side failure -- none of them the user having said no.
            unavailable = BackendUnavailable(str(exc))
            unavailable.restore_token = getattr(exc, "restore_token", None)
            raise unavailable from exc
        self.restore_token = self._session.restore_token
        # Read once, here, rather than per `capabilities` call: the grant
        # cannot change for the life of a session, and keeping the
        # declaration a plain attribute comparison is what lets
        # scripts/capability-audit.py model it -- a `getattr` in that
        # expression made the audit report the declaration as unreadable
        # and its guard test fail, which is the guard doing its job.
        #
        # getattr rather than a floor bump: a python-libei before 0.8.6
        # cannot answer this, which is exactly what None already means, so
        # the `[eiinput]` extra's `>=0.8.5` keeps working instead of this
        # becoming a hard requirement before 0.8.6 reaches PyPI.
        self._granted = getattr(self._session, "capabilities", None)
        """What the portal granted, or None where it (or libei) said nothing."""

    @property
    def capabilities(self):
        """Just the one -- and only if the portal granted it.

        The session is asked for device types and the portal answers with
        what it actually granted, which can be less: a compositor that
        cannot capture a pointer does not grant one. Declaring
        INPUT_CAPTURE regardless would promise `wait_for_pointer_activation`
        against a session that can never deliver it -- the shape
        `scripts/capability-audit.py` exists to find, and the one this
        backend was the last live instance of.

        Keyed on the **POINTER** bit, not on overlap with whatever was
        requested: this backend has exactly one operation and it is a
        pointer wait, so a caller that asked for keyboard *and* pointer and
        was granted only the keyboard holds a session this capability cannot
        honor. Overlap would have kept the claim there.

        Three-valued, following `InputCaptureSession.capabilities`: a grant
        without that bit withholds the capability, and `None` -- the portal
        said nothing, including every python-libei before 0.8.6, which could
        not report it -- keeps it. Reading silence as a refusal would
        withhold capture from a portal that works, so the unknown case stays
        optimistic and documented, narrowing as implementations and the
        floor catch up.
        """
        if self._granted is not None and not self._granted & _POINTER:
            return CapabilitySet(set())
        return CapabilitySet({Capability.INPUT_CAPTURE})

    def close(self):
        """Release the portal session and its EIS fd."""
        self._session.close()

    def _step(self, step, call, *args):
        """Run one session call, in this package's own error vocabulary.

        `wait_for_activation` was wrapped from the start and every other
        call was not, which left `libei.portal.PortalError` escaping from
        five of them -- a type this module's own handler calls "not part
        of this API", and one a caller has no reason to import or catch.
        They are all equally able to fail against a real compositor: a
        session closed under the call, a malformed reply, a barrier
        request rejected at the protocol level rather than in the return
        value.

        The step is named in the message because the failures are not
        interchangeable -- "zones" failing means nothing was armed, while
        "release" failing means something still is -- and the raw error
        is kept as the cause.
        """
        try:
            return call(*args)
        except self._portal.PortalError as exc:
            raise PyGUITestError(f"input capture failed at {step}: {exc}") from exc

    def _disable_quietly(self):
        """Unarm capture, best-effort. Never raises; see the callers."""
        with contextlib.suppress(Exception):
            self._session.disable()

    def _perimeter_barriers(self, zones):
        """Pointer barriers around the bounding box of every zone.

        Correct for the common case -- one zone, or several arranged as a
        simple rectangle -- and an approximation otherwise: the true outer
        boundary of a non-rectangular multi-monitor layout needs real
        polygon-boundary math, which the live runs have not exercised
        either -- both used a single 1920x1080 zone -- so a multi-monitor
        session is still unverified, and is where the spec's placement rule
        bites: a barrier must sit at the outside boundary of a zone and be
        fully contained within one, and GNOME refused the two interior
        lines of a four-barrier set for failing the first half, per
        barrier, when the set was handed to `SetPointerBarriers`. A
        bounding box still places a barrier the pointer will cross on any
        edge movement in the common case; it can place one a screen-width
        early past an L-shaped layout's inner corner, which is flagged here
        rather than silently assumed away.
        """
        if not zones:
            return []
        min_x = min(x for _w, _h, x, _y in zones)
        min_y = min(y for _w, _h, _x, y in zones)
        max_x = max(x + w for w, _h, x, _y in zones)
        max_y = max(y + h for _w, h, x, y in zones)
        return [
            (1, min_x, min_y, max_x - 1, min_y),  # top
            (2, min_x, max_y, max_x - 1, max_y),  # bottom
            (3, min_x, min_y, min_x, max_y - 1),  # left
            (4, max_x, min_y, max_x, max_y - 1),  # right
        ]

    def wait_for_pointer_activation(self, timeout):
        """Block for one real crossing of a screen edge; see the Session docstring.

        Sets barriers around every zone's outer edge, enables capture,
        waits for the compositor to activate it, then hands input back to
        the desktop immediately -- `release()` is the very next call after
        reading the position, before anything else runs, to keep the
        exclusive-capture window as short as this can make it. A timeout
        (the ordinary outcome if nobody moves the pointer there) returns
        None rather than raising, matching every other `wait_for_*` method
        on Session; it never armed a real capture, so only `disable()` is
        needed on the way out, not `release()`.

        Raises PyGUITestError immediately, without ever calling `enable()`,
        if the compositor refused every barrier just requested --
        `set_pointer_barriers()` reports which ids it rejected, and a
        caller with none left standing would otherwise wait out the full
        timeout for an activation that could never come. Found live: the
        first real run of this method timed out twice in a row with
        nothing to say why, because this return value used to be
        discarded outright.
        """
        self.require(Capability.INPUT_CAPTURE)
        zone_set, zones = self._step("zones", self._session.zones)
        barriers = self._perimeter_barriers(zones)
        failed = self._step(
            "set_pointer_barriers",
            self._session.set_pointer_barriers,
            barriers,
            zone_set,
        )
        if barriers and len(failed) == len(barriers):
            raise PyGUITestError(
                f"the compositor refused every pointer barrier "
                f"(failed_barriers={sorted(failed)} of "
                f"{sorted(b[0] for b in barriers)}); nothing could ever "
                f"trigger capture with none standing"
            )
        self._step("enable", self._session.enable)
        try:
            activation = self._session.wait_for_activation(timeout)
        except self._portal.PortalTimeoutError:
            self._step("disable", self._session.disable)
            return None
        except self._portal.PortalError as exc:
            # A malformed signal (PortalProtocolError) or the compositor
            # closing the session mid-wait. Disable best-effort so the
            # pointer barriers do not stay armed past the failure, and
            # surface it as this package's own error -- a raw libei
            # exception is not part of this API, same as negotiate()'s
            # wrapping above.
            self._disable_quietly()
            raise PyGUITestError(str(exc)) from exc
        except BaseException:
            # `wait_for_activation` runs a main loop until someone physically
            # crosses a barrier, so it can legitimately sit here for minutes
            # -- which makes a Ctrl-C during the wait the expected way out,
            # not an exotic one. The clauses above catch only PortalError, so
            # that interrupt used to leave the barriers armed and capture
            # enabled: the user's own pointer stays diverted from their
            # desktop after the test they just aborted. Same reason, and the
            # same BaseException reach, as the constructor's teardown in
            # eiinput.py.
            self._disable_quietly()
            raise
        try:
            self._step(
                "release",
                self._session.release,
                activation.activation_id,
                activation.cursor_position,
            )
        except BaseException:
            # Capture is still enabled at this point, and release failing
            # used to skip the disable on the next line entirely -- which
            # leaves the user's own pointer diverted from their desktop
            # after the call that was meant to hand it back. Not a plain
            # `finally`, for the reason uinput's type_text unwinding is
            # not one either: a disable that fails the same way would
            # replace the error that actually explains the failure.
            self._disable_quietly()
            raise
        self._step("disable", self._session.disable)
        if activation.cursor_position is None:
            # The spec permits an Activated with no cursor_position; this
            # method has nothing else to answer with if that happens.
            raise PyGUITestError(
                "the compositor activated input capture but reported no cursor position"
            )
        return activation.cursor_position
