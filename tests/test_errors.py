"""The message contract of the typed failures.

`errors.py` explains why every failure here is typed: a bare zero cannot say
whether a click missed or a desktop cannot click at all. This covers the other
half of that -- what the message says -- because for most callers the message
is the entire encounter with the type.
"""

import unittest

from pyguitest import Capability
from pyguitest.errors import (
    CapabilityUnsupported,
    ElementNotActionable,
    PermissionRequired,
    PortalTimeout,
    PyGUITestError,
    WindowNotFound,
)


class TestUnsupportedMessagesNameTheFix(unittest.TestCase):
    def test_the_ordinary_case_points_at_the_report(self):
        """A capability no backend here serves is the commonest one there is.

        It used to name the capability, the backend and the reason, and stop
        there -- everything except the one thing a reader needs. Found in the
        recorder's generated `gui.require(...)` preambles, which are written
        to fail on exactly this exception on a weaker desktop.
        """
        message = str(
            CapabilityUnsupported(Capability.WINDOW_LOWER, backend="gnomeshell")
        )
        self.assertIn("WINDOW_LOWER is unsupported on gnomeshell", message)
        self.assertIn("pyguitest doctor", message)

    def test_a_reason_still_reads_as_one_sentence(self):
        message = str(
            CapabilityUnsupported(Capability.POINTER_QUERY, reason="no readback")
        )
        self.assertTrue(
            message.startswith("POINTER_QUERY is unsupported: no readback."),
            message,
        )

    def test_a_missing_grant_names_the_grant(self):
        """The one case no install closes, so it gets the other tail."""
        message = str(PermissionRequired(Capability.POINTER_BUTTON, backend="portal"))
        self.assertIn("Grant it", message)

    def test_a_call_site_can_replace_the_tail(self):
        message = str(
            CapabilityUnsupported(Capability.CLIPBOARD, hint=". Install wl-clipboard.")
        )
        self.assertIn("Install wl-clipboard", message)
        self.assertNotIn("pyguitest doctor", message)

    def test_the_attributes_a_caller_catches_on_are_still_all_there(self):
        error = CapabilityUnsupported(
            Capability.SCREEN_CAPTURE, backend="x11", reason="no capture tool"
        )
        self.assertIs(error.capability, Capability.SCREEN_CAPTURE)
        self.assertEqual(error.backend, "x11")
        self.assertEqual(error.reason, "no capture tool")
        self.assertIsInstance(error, PyGUITestError)

    def test_the_hierarchy_is_unchanged(self):
        self.assertTrue(issubclass(PermissionRequired, CapabilityUnsupported))
        self.assertTrue(issubclass(CapabilityUnsupported, PyGUITestError))
        self.assertFalse(issubclass(WindowNotFound, CapabilityUnsupported))


class TestEveryErrorSurvivesPickling(unittest.TestCase):
    """An exception has to cross a process boundary intact.

    pytest-xdist, multiprocessing and concurrent.futures all carry a failure
    to the parent by pickling it. Five of these could not be unpickled --
    their constructors take arguments `BaseException.args` does not hold --
    so the parent saw a worker crash in place of the message.

    Every class in `errors` is built here, so one added later cannot be
    left out: the first test fails until it has a sample.
    """

    SAMPLES = {
        "PyGUITestError": ("plain",),
        "BackendUnavailable": ("no backend",),
        "VersionTooOld": ("0.41.0", "0.40.0"),
        "CapabilityUnsupported": (Capability.POINTER_MOVE, "x11", "no pointer", None),
        "PermissionRequired": (Capability.KEY_EVENT, "uinput", "not granted", None),
        "CaptureRegionUnsupported": ("spans two outputs",),
        "PortalTimeout": ("CreateSession", 60),
        "BackendCallTimeout": ("find_elements", 20),
        "ElementNotFound": ("no button",),
        "ElementGone": ("it closed",),
        "WindowNotFound": ("no window",),
        "FocusMismatch": ("focus elsewhere",),
        "AccessibilityViolation": ("unnamed button",),
        "ClipboardMismatch": ("clipboard differs",),
        "ImageNotFound": ("no match",),
        "ElementNotActionable": ("push button", "Save", None),
    }

    @staticmethod
    def _classes():
        from pyguitest import errors

        return {
            name: value
            for name, value in vars(errors).items()
            if isinstance(value, type)
            and issubclass(value, BaseException)
            and value.__module__ == errors.__name__
        }

    def test_every_error_class_has_a_sample(self):
        self.assertEqual(sorted(self._classes()), sorted(self.SAMPLES))

    def test_each_round_trips_with_its_message_and_attributes(self):
        import pickle

        for name, cls in self._classes().items():
            with self.subTest(error=name):
                original = cls(*self.SAMPLES[name])
                copy = pickle.loads(pickle.dumps(original))
                self.assertIs(type(copy), cls)
                self.assertEqual(str(copy), str(original))
                self.assertEqual(vars(copy), vars(original))

    def test_a_custom_hint_and_reason_survive(self):
        import pickle

        original = ElementNotActionable("push button", "Save", "it is off screen")
        copy = pickle.loads(pickle.dumps(original))
        self.assertEqual(str(copy), "it is off screen")
        hinted = CapabilityUnsupported(Capability.KEY_EVENT, hint=". Plug one in.")
        copy = pickle.loads(pickle.dumps(hinted))
        self.assertEqual(str(copy), str(hinted))
        self.assertEqual(copy.hint, ". Plug one in.")

    def test_what_was_attached_afterwards_survives_too(self):
        import pickle

        original = PortalTimeout("Start", 30)
        original.attempt = 2
        copy = pickle.loads(pickle.dumps(original))
        self.assertEqual(copy.attempt, 2)
        self.assertEqual((copy.method, copy.timeout), ("Start", 30))


class TestARefusalNamesOnlyWhatExists(unittest.TestCase):
    """A message that says what to ask first has to name something askable.

    Two AT-SPI refusals ended "`focusable` is the question asked first" and
    "`editable` is the question asked first". No backend has either
    property, so the one piece of advice in the message sent a caller
    straight to an AttributeError.
    """

    def test_every_property_a_backend_says_to_ask_first_is_on_element(self):
        import pathlib
        import re

        from pyguitest.backends import base

        source = pathlib.Path(base.__file__).parent
        pattern = re.compile(r"`(\w+)`\s+is\s+the\s+question\s+asked\s+first")
        named = set()
        for path in sorted(source.glob("*.py")):
            # Adjacent string literals are joined first, so a sentence that
            # wraps across two of them is still read as one.
            text = re.sub(r'"\s*\n\s*"', "", path.read_text(encoding="utf-8"))
            named.update(pattern.findall(text))
        self.assertIn("selectable", named)  # the scan does find them
        for name in sorted(named):
            with self.subTest(prop=name):
                self.assertTrue(hasattr(base.Element, name))


if __name__ == "__main__":
    unittest.main()
