"""InputCaptureBackend tests against a stand-in libei.portal module.

Not exercised against a real portal anywhere in this file, and never will
be by a unit test: verifying it needs a user to click through a real
consent dialog and accept that their pointer will be diverted from their
own desktop for the length of the test, so it was run live instead --
2026-09-12, recorded in `docs/validation.md`. This file proves
InputCaptureBackend's own orchestration: negotiation, error translation,
the barrier-perimeter arithmetic, and the release-before-anything-else
ordering the module docstring promises.
"""

from __future__ import annotations

import enum
import types
import unittest
from typing import NamedTuple
from unittest import mock

from pyguitest.capabilities import Capability
from pyguitest.errors import BackendUnavailable, PermissionRequired, PyGUITestError


class FakePortalError(Exception):
    """Stands in for libei.portal.PortalError, the base of the hierarchy."""


class FakePortalDeniedError(FakePortalError):
    def __init__(self, step, message=None):
        super().__init__(message or f"{step} was not approved")
        self.step = step
        self.message = message


class FakePortalTimeoutError(FakePortalError):
    def __init__(self, step, timeout):
        super().__init__(f"{step} did not answer within {timeout:g}s")
        self.step = step
        self.timeout = timeout


class FakeDeviceType(enum.IntFlag):
    ALL_DEVICES = 0
    KEYBOARD = 1
    POINTER = 2
    TOUCHSCREEN = 4


class FakePersistMode(enum.IntEnum):
    NONE = 0
    WHILE_RUNNING = 1
    UNTIL_REVOKED = 2


class FakeActivation(NamedTuple):
    activation_id: int
    cursor_position: tuple[float, float] | None
    barrier_id: int | None


class FakeInputCaptureSession:
    """A negotiated session: zones, barriers, and activation on request."""

    def __init__(
        self,
        zones=None,
        zone_set=1,
        activation=None,
        restore_token=None,
        timeout_on_wait=False,
        failed_barriers=(),
        fail_on=(),
        capabilities=None,
    ):
        self.fail_on = set(fail_on)
        """Steps that answer with a raw libei PortalError.

        Every one of these can fail against a real compositor -- a session
        closed under it, a malformed reply, a barrier request refused at
        the protocol level -- and only `wait_for_activation` was ever
        wrapped, so the rest leaked `libei.portal`'s own exception type
        straight through this module's stated contract."""
        self.restore_token = restore_token
        self.capabilities = capabilities
        """What the portal granted, as python-libei 0.8.6+ reports it.

        None models both a portal that said nothing and every older
        python-libei, which could not report this at all."""
        self._zones = [(1920, 1080, 0, 0)] if zones is None else zones
        self._zone_set = zone_set
        self._activation = (
            FakeActivation(5, (960.0, 540.0), 1) if activation is None else activation
        )
        self._timeout_on_wait = timeout_on_wait
        self._failed_barriers = list(failed_barriers)
        self.calls: list[tuple] = []
        self.closed = False

    def _maybe_fail(self, step):
        """Raise libei's own error for a step a test asked to fail."""
        if step in self.fail_on:
            raise FakePortalError(f"the compositor rejected {step}")

    def zones(self, timeout=60.0):
        self.calls.append(("zones",))
        self._maybe_fail("zones")
        return self._zone_set, list(self._zones)

    def set_pointer_barriers(self, barriers, zone_set, timeout=60.0):
        self.calls.append(("set_pointer_barriers", barriers, zone_set))
        self._maybe_fail("set_pointer_barriers")
        return list(self._failed_barriers)

    def enable(self, timeout=60.0):
        self.calls.append(("enable",))
        self._maybe_fail("enable")

    def disable(self, timeout=60.0):
        self.calls.append(("disable",))
        self._maybe_fail("disable")

    def release(self, activation_id, cursor_position=None, timeout=60.0):
        self.calls.append(("release", activation_id, cursor_position))
        self._maybe_fail("release")

    def wait_for_activation(self, timeout=None):
        self.calls.append(("wait_for_activation", timeout))
        if self._timeout_on_wait:
            raise FakePortalTimeoutError("Activated", timeout or 0)
        if getattr(self, "_protocol_error_on_wait", False):
            raise FakePortalError("Activated arrived with a malformed payload")
        if getattr(self, "_interrupt_on_wait", False):
            raise KeyboardInterrupt
        return self._activation

    def close(self):
        self.closed = True


def install_fake_portal(session=None, error=None):
    """Patch _portal() to return a stand-in libei.portal module.

    Mirrors test_eiinput.py's install_fake_portal exactly: patching the
    probe rather than sys.modules keeps `from libei import portal` out of
    it, and it is the *only* thing that reached the real portal in this
    package's history -- see the incident recorded in python-libei's own
    tests/test_inputcapture.py for what skipping this looks like.
    """
    portal = types.ModuleType("libei.portal")
    portal.DeviceType = FakeDeviceType
    portal.PersistMode = FakePersistMode
    portal.PortalError = FakePortalError
    portal.PortalDeniedError = FakePortalDeniedError
    portal.PortalTimeoutError = FakePortalTimeoutError
    portal.is_available = lambda: True
    portal.calls = []

    def negotiate(**kwargs):
        portal.calls.append(kwargs)
        if error is not None:
            raise error
        return session if session is not None else FakeInputCaptureSession()

    portal.InputCaptureSession = types.SimpleNamespace(negotiate=negotiate)
    return (
        mock.patch("pyguitest.backends.inputcapture._portal", return_value=portal),
        portal,
    )


class TestAvailability(unittest.TestCase):
    def test_available_when_portal_is_available(self):
        portal_patcher, _portal = install_fake_portal()
        with portal_patcher:
            from pyguitest.backends import inputcapture

            self.assertTrue(inputcapture.available())

    def test_unavailable_when_portal_probe_returns_none(self):
        with mock.patch("pyguitest.backends.inputcapture._portal", return_value=None):
            from pyguitest.backends import inputcapture

            self.assertFalse(inputcapture.available())

    def test_unavailable_when_python_libei_is_too_old(self):
        # A python-libei installed before 0.5.0 imports libei.portal fine
        # and answers is_available() truthfully -- InputCaptureSession is
        # what it lacks, and that has to be checked for by name, not
        # inferred from is_available() alone.
        portal_patcher, portal = install_fake_portal()
        del portal.InputCaptureSession
        with portal_patcher:
            from pyguitest.backends import inputcapture

            self.assertFalse(inputcapture.available())


class TestNegotiation(unittest.TestCase):
    def test_successful_construction_reads_the_restore_token(self):
        portal_patcher, _portal = install_fake_portal(
            session=FakeInputCaptureSession(restore_token="tok-next")
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            gui = inputcapture.InputCaptureBackend()
        self.assertEqual(gui.restore_token, "tok-next")

    def test_capabilities_persist_mode_and_restore_token_are_forwarded(self):
        portal_patcher, portal = install_fake_portal()
        with portal_patcher:
            from pyguitest.backends import inputcapture

            inputcapture.InputCaptureBackend(
                capabilities=FakeDeviceType.POINTER,
                persist_mode=2,
                restore_token="tok-old",
            )
        (call,) = portal.calls
        self.assertEqual(call["capabilities"], FakeDeviceType.POINTER)
        self.assertEqual(call["persist_mode"], FakePersistMode.UNTIL_REVOKED)
        self.assertEqual(call["restore_token"], "tok-old")

    def test_default_capabilities_is_pointer_alone(self):
        # This backend has exactly one operation; asking for KEYBOARD or
        # TOUCHSCREEN too would only widen what the consent dialog lists.
        portal_patcher, portal = install_fake_portal()
        with portal_patcher:
            from pyguitest.backends import inputcapture

            inputcapture.InputCaptureBackend()
        (call,) = portal.calls
        self.assertEqual(call["capabilities"], FakeDeviceType.POINTER)

    def test_a_grant_that_misses_the_request_withholds_the_capability(self):
        # Asked for POINTER, granted KEYBOARD: this backend's one operation
        # is a pointer wait, so declaring INPUT_CAPTURE would promise what
        # the session can never deliver.
        portal_patcher, _portal = install_fake_portal(
            session=FakeInputCaptureSession(capabilities=FakeDeviceType.KEYBOARD)
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            backend = inputcapture.InputCaptureBackend()
        self.assertNotIn(Capability.INPUT_CAPTURE, backend.capabilities)

    def test_a_keyboard_grant_against_a_wider_request_still_withholds(self):
        # Asked for keyboard AND pointer, granted the keyboard alone. An
        # overlap test would keep INPUT_CAPTURE here, and the session cannot
        # honour it: wait_for_pointer_activation is this backend's only
        # operation and it needs the pointer bit specifically.
        portal_patcher, _portal = install_fake_portal(
            session=FakeInputCaptureSession(capabilities=FakeDeviceType.KEYBOARD)
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            backend = inputcapture.InputCaptureBackend(
                capabilities=FakeDeviceType.KEYBOARD | FakeDeviceType.POINTER
            )
        self.assertNotIn(Capability.INPUT_CAPTURE, backend.capabilities)

    def test_a_grant_covering_the_request_declares_the_capability(self):
        portal_patcher, _portal = install_fake_portal(
            session=FakeInputCaptureSession(capabilities=FakeDeviceType.POINTER)
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            backend = inputcapture.InputCaptureBackend()
        self.assertIn(Capability.INPUT_CAPTURE, backend.capabilities)

    def test_a_grant_of_nothing_withholds_the_capability(self):
        # Answered, and granted nothing -- distinct from having said
        # nothing, which is the next test.
        portal_patcher, _portal = install_fake_portal(
            session=FakeInputCaptureSession(capabilities=0)
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            backend = inputcapture.InputCaptureBackend()
        self.assertNotIn(Capability.INPUT_CAPTURE, backend.capabilities)

    def test_a_portal_that_said_nothing_keeps_the_capability(self):
        # None covers both a portal without the field and every
        # python-libei before 0.8.6, which could not report it. Withholding
        # capture from a session that works is the worse error.
        portal_patcher, _portal = install_fake_portal(
            session=FakeInputCaptureSession(capabilities=None)
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            backend = inputcapture.InputCaptureBackend()
        self.assertIn(Capability.INPUT_CAPTURE, backend.capabilities)

    def test_a_session_object_without_the_attribute_keeps_the_capability(self):
        # An older python-libei's session has no such attribute at all, and
        # that must read as "said nothing" rather than raising.
        session = FakeInputCaptureSession()
        del session.capabilities
        portal_patcher, _portal = install_fake_portal(session=session)
        with portal_patcher:
            from pyguitest.backends import inputcapture

            backend = inputcapture.InputCaptureBackend()
        self.assertIn(Capability.INPUT_CAPTURE, backend.capabilities)

    def test_a_declined_dialog_raises_permission_required(self):
        portal_patcher, _portal = install_fake_portal(
            error=FakePortalDeniedError("Start")
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            with self.assertRaises(PermissionRequired) as ctx:
                inputcapture.InputCaptureBackend()
        self.assertIs(ctx.exception.capability, Capability.INPUT_CAPTURE)

    def test_any_other_portal_error_raises_backend_unavailable(self):
        portal_patcher, _portal = install_fake_portal(
            error=FakePortalError("no session bus")
        )
        with portal_patcher:
            from pyguitest.backends import inputcapture

            with self.assertRaises(BackendUnavailable):
                inputcapture.InputCaptureBackend()

    def test_a_token_issued_before_the_failure_is_on_the_error(self):
        from pyguitest.backends import inputcapture

        for error, expected in (
            (FakePortalError("ConnectToEIS failed"), BackendUnavailable),
            (FakePortalTimeoutError("ConnectToEIS", 60), PermissionRequired),
        ):
            with self.subTest(expected=expected.__name__):
                error.restore_token = "new"
                patcher, _portal = install_fake_portal(error=error)
                with patcher, self.assertRaises(expected) as ctx:
                    inputcapture.InputCaptureBackend()
                self.assertEqual(ctx.exception.restore_token, "new")

    def test_missing_portal_raises_backend_unavailable(self):
        with mock.patch("pyguitest.backends.inputcapture._portal", return_value=None):
            from pyguitest.backends import inputcapture

            with self.assertRaises(BackendUnavailable):
                inputcapture.InputCaptureBackend()

    def test_too_old_python_libei_raises_a_clear_backend_unavailable(self):
        portal_patcher, portal = install_fake_portal()
        del portal.InputCaptureSession
        with portal_patcher:
            from pyguitest.backends import inputcapture

            with self.assertRaises(BackendUnavailable) as ctx:
                inputcapture.InputCaptureBackend()
        self.assertIn("0.5.0", str(ctx.exception))


class InputCaptureTestCase(unittest.TestCase):
    def setUp(self):
        portal_patcher, self.portal = install_fake_portal()
        portal_patcher.start()
        self.addCleanup(portal_patcher.stop)
        from pyguitest.backends import inputcapture

        self.module = inputcapture
        self.session = FakeInputCaptureSession()
        with mock.patch.object(
            self.portal.InputCaptureSession, "negotiate", return_value=self.session
        ):
            self.gui = inputcapture.InputCaptureBackend()


class TestCapabilities(InputCaptureTestCase):
    def test_declares_input_capture_only(self):
        self.assertEqual(set(self.gui.capabilities), {Capability.INPUT_CAPTURE})


class TestWaitForPointerActivation(InputCaptureTestCase):
    def test_returns_the_cursor_position(self):
        position = self.gui.wait_for_pointer_activation(timeout=5.0)
        self.assertEqual(position, (960.0, 540.0))

    def test_calls_happen_in_the_documented_order(self):
        self.gui.wait_for_pointer_activation(timeout=5.0)
        names = [call[0] for call in self.session.calls]
        self.assertEqual(
            names,
            [
                "zones",
                "set_pointer_barriers",
                "enable",
                "wait_for_activation",
                "release",
                "disable",
            ],
        )

    def test_release_happens_before_disable(self):
        # The module docstring's promise: release the instant the answer
        # has been read, before anything else -- not folded into cleanup.
        self.gui.wait_for_pointer_activation(timeout=5.0)
        names = [call[0] for call in self.session.calls]
        self.assertLess(names.index("release"), names.index("disable"))

    def test_release_is_called_with_the_activation_id_and_position(self):
        self.gui.wait_for_pointer_activation(timeout=5.0)
        release_call = next(c for c in self.session.calls if c[0] == "release")
        self.assertEqual(release_call[1:], (5, (960.0, 540.0)))

    def test_a_single_zone_gets_a_barrier_on_each_of_its_own_edges(self):
        self.gui.wait_for_pointer_activation(timeout=5.0)
        barriers_call = next(
            c for c in self.session.calls if c[0] == "set_pointer_barriers"
        )
        barriers, zone_set = barriers_call[1], barriers_call[2]
        self.assertEqual(zone_set, 1)
        positions = {b[1:] for b in barriers}
        self.assertEqual(
            positions,
            {
                (0, 0, 1919, 0),  # top
                (0, 1080, 1919, 1080),  # bottom
                (0, 0, 0, 1079),  # left
                (1920, 0, 1920, 1079),  # right
            },
        )
        # Every barrier_id is non-zero, and no two collide.
        ids = [b[0] for b in barriers]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(ids))

    def test_two_zones_get_the_bounding_box_perimeter(self):
        self.session._zones = [(1920, 1080, 0, 0), (1280, 1024, 1920, 0)]
        self.gui.wait_for_pointer_activation(timeout=5.0)
        barriers_call = next(
            c for c in self.session.calls if c[0] == "set_pointer_barriers"
        )
        positions = {b[1:] for b in barriers_call[1]}
        # Bounding box: x in [0, 3200), y in [0, 1080) (1024 < 1080).
        self.assertEqual(
            positions,
            {
                (0, 0, 3199, 0),
                (0, 1080, 3199, 1080),
                (0, 0, 0, 1079),
                (3200, 0, 3200, 1079),
            },
        )

    def test_a_timeout_returns_none_rather_than_raising(self):
        self.session._timeout_on_wait = True
        self.assertIsNone(self.gui.wait_for_pointer_activation(timeout=0.01))

    def test_every_barrier_refused_raises_instead_of_waiting_out_the_timeout(self):
        # Found live: the first two real runs timed out with nothing to say
        # why, because set_pointer_barriers()'s return value was discarded
        # entirely -- a caller with no barrier standing would otherwise
        # wait the full timeout for an activation that could never come.
        self.session._failed_barriers = [1, 2, 3, 4]
        with self.assertRaises(PyGUITestError) as ctx:
            self.gui.wait_for_pointer_activation(timeout=5.0)
        self.assertIn("refused", str(ctx.exception))

    def test_every_barrier_refused_never_calls_enable(self):
        self.session._failed_barriers = [1, 2, 3, 4]
        with self.assertRaises(PyGUITestError):
            self.gui.wait_for_pointer_activation(timeout=5.0)
        names = [call[0] for call in self.session.calls]
        self.assertNotIn("enable", names)
        self.assertNotIn("wait_for_activation", names)

    def test_a_partial_barrier_refusal_still_waits(self):
        # Some edges standing is still a real chance of activation -- only
        # a *total* refusal means nothing could ever trigger.
        self.session._failed_barriers = [2]  # only the bottom barrier
        position = self.gui.wait_for_pointer_activation(timeout=5.0)
        self.assertEqual(position, (960.0, 540.0))
        names = [call[0] for call in self.session.calls]
        self.assertIn("enable", names)

    def test_any_other_portal_error_mid_wait_is_wrapped_and_disables(self):
        # A malformed signal (python-libei's PortalProtocolError) or the
        # session closing mid-wait: the raw libei exception is not part of
        # this package's API, and the pointer barriers must not stay armed
        # past the failure.
        self.session._protocol_error_on_wait = True
        with self.assertRaises(PyGUITestError) as ctx:
            self.gui.wait_for_pointer_activation(timeout=5.0)
        self.assertIn("malformed", str(ctx.exception))
        names = [call[0] for call in self.session.calls]
        self.assertIn("disable", names)
        self.assertNotIn("release", names)

    def test_a_ctrl_c_during_the_wait_disables_capture_before_propagating(self):
        # wait_for_activation sits in a main loop until someone physically
        # crosses a barrier, so interrupting the wait is the expected way
        # out, not an exotic one. The PortalError clauses cannot catch it,
        # and without a BaseException reach the barriers stayed armed and
        # capture stayed enabled -- leaving the user's own pointer diverted
        # from their desktop after the test they just aborted.
        self.session._interrupt_on_wait = True
        with self.assertRaises(KeyboardInterrupt):
            self.gui.wait_for_pointer_activation(timeout=5.0)
        names = [call[0] for call in self.session.calls]
        self.assertIn("enable", names)
        self.assertIn("disable", names)
        self.assertNotIn("release", names)

    def test_a_timeout_disables_but_never_releases(self):
        # Nothing was ever activated, so there is nothing to hand back --
        # calling release() on a timeout would be a Release with no real
        # activation_id.
        self.session._timeout_on_wait = True
        self.gui.wait_for_pointer_activation(timeout=0.01)
        names = [call[0] for call in self.session.calls]
        self.assertIn("disable", names)
        self.assertNotIn("release", names)

    def test_no_cursor_position_raises_rather_than_returning_none_silently(self):
        # None already means "timed out" -- reusing it for "activated but
        # the compositor sent no position" would make the two outcomes
        # indistinguishable to a caller.
        self.session._activation = FakeActivation(5, None, None)
        with self.assertRaises(PyGUITestError):
            self.gui.wait_for_pointer_activation(timeout=5.0)

    def test_no_zones_means_no_barriers_and_no_crash(self):
        self.session._zones = []
        self.gui.wait_for_pointer_activation(timeout=5.0)
        barriers_call = next(
            c for c in self.session.calls if c[0] == "set_pointer_barriers"
        )
        self.assertEqual(barriers_call[1], [])


class TestNoRawLibeiErrorEscapes(InputCaptureTestCase):
    """A raw libei exception is not part of this API -- for every call.

    The module says so in `wait_for_pointer_activation`'s own handler, and
    `negotiate()` keeps it too, but the five other session calls that
    method makes were unguarded: a `libei.portal.PortalError` from
    `zones()`, `set_pointer_barriers()`, `enable()`, `release()` or
    `disable()` went straight past this package's error model to the
    caller, who cannot catch what they were never told about -- and for
    `release()` it also skipped the `disable()` on the next line, leaving
    the user's pointer captured away from their own desktop after a
    failure.
    """

    def _gui(self, **kwargs):
        session = FakeInputCaptureSession(**kwargs)
        with mock.patch.object(
            self.portal.InputCaptureSession, "negotiate", return_value=session
        ):
            return self.module.InputCaptureBackend(), session

    def test_a_portal_error_from_any_step_is_this_packages_own_error(self):
        for step in (
            "zones",
            "set_pointer_barriers",
            "enable",
            "release",
            "disable",
        ):
            with self.subTest(step=step):
                gui, _session = self._gui(fail_on={step})
                with self.assertRaises(PyGUITestError) as ctx:
                    gui.wait_for_pointer_activation(timeout=5.0)
                self.assertNotIsInstance(ctx.exception, FakePortalError)
                self.assertIn(step, str(ctx.exception))

    def test_a_failing_release_still_hands_input_back(self):
        # Release is the call that ends the capture for this activation and
        # disable is what unarms the barriers; one failing must not skip
        # the other, or the pointer stays diverted from the desktop.
        gui, session = self._gui(fail_on={"release"})
        with self.assertRaises(PyGUITestError):
            gui.wait_for_pointer_activation(timeout=5.0)
        self.assertIn("disable", [call[0] for call in session.calls])

    def test_a_release_failure_is_what_the_caller_hears_about(self):
        # Both calls failing: the one that actually broke is release, and a
        # plain `finally` would have replaced it with disable's error --
        # the same trap `type_text`'s unwinding avoids in uinput.py.
        gui, _session = self._gui(fail_on={"release", "disable"})
        with self.assertRaises(PyGUITestError) as ctx:
            gui.wait_for_pointer_activation(timeout=5.0)
        self.assertIn("release", str(ctx.exception))

    def test_a_barrier_refusal_at_the_protocol_level_never_enables(self):
        # Distinct from the compositor refusing the barriers it was given
        # (reported in the return value, covered above): here the call
        # itself failed, so there is nothing armed and nothing to wait for.
        gui, session = self._gui(fail_on={"set_pointer_barriers"})
        with self.assertRaises(PyGUITestError):
            gui.wait_for_pointer_activation(timeout=5.0)
        self.assertNotIn("enable", [call[0] for call in session.calls])


class TestClose(InputCaptureTestCase):
    def test_close_delegates_to_the_session(self):
        self.gui.close()
        self.assertTrue(self.session.closed)


if __name__ == "__main__":
    unittest.main()
