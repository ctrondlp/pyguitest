"""Backend selection, composition, and what a composed session exposes.

Priority decides who wins a contested capability, composition decides which
member answers a given call, and the tier-six operations are checked for
what they raise when nothing in the session can serve them.
"""

import dataclasses
import json
import math
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

from pyguitest import Capability, backends, connect, tools
from pyguitest.backends import NullBackend, available, select
from pyguitest.backends import input as input_module
from pyguitest.backends.base import numeric_value
from pyguitest.errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    PyGUITestError,
)
from pyguitest.session import Compositor, SessionType, detect


def nothing_registered(case):
    """Empty the backend registry for `case`, and put it back afterwards.

    Cleanups run last-added-first, and that is the whole trick: the clear has
    to be added *last* so that it runs *first*, dropping whatever the test
    registered, with the extend then restoring the real registrations. Written
    the other way round the pair reads like a restore and is in fact a wipe --
    of the module-level registry, for every test that follows in the same
    process, which is how the name `macos` came to be missing from a full-suite
    run on a Mac that had it registered while this file passed on its own.

    The tests that need the real registry are the live ones, so this lives in
    one place rather than as the two lines copied into each new setUp.
    """
    original = list(backends._REGISTRY)
    backends._REGISTRY.clear()
    case.addCleanup(backends._REGISTRY.extend, original)
    case.addCleanup(backends._REGISTRY.clear)


class TestNullBackend(unittest.TestCase):
    def setUp(self):
        self.backend = NullBackend()

    def test_supports_only_tier_one(self):
        self.assertTrue(self.backend.supports(Capability.PROCESS_LAUNCH))
        self.assertTrue(self.backend.supports(Capability.TIMING))
        self.assertEqual(len(self.backend.capabilities), 2)

    def test_unsupported_operations_raise_rather_than_return_zero(self):
        # The failure mode the audit singled out in the Perl module: every
        # error was a zero, indistinguishable from "the click missed".
        for call in (
            lambda: self.backend.windows(),
            lambda: self.backend.move_mouse(10, 10),
            lambda: self.backend.geometry(None),
            lambda: self.backend.type_text("x"),
            # Tier 6: GUIBackend's raising stub for these, added alongside
            # Session's own written-out spellings, so a backend that never
            # overrides them (NullBackend included) fails the same typed
            # way as every operation above -- not the AttributeError a
            # dynamic Session.__getattr__ forward used to give.
            lambda: self.backend.pointer_position(),
            lambda: self.backend.set_window_title(None, "x"),
        ):
            with self.subTest(call=call):
                with self.assertRaises(CapabilityUnsupported):
                    call()

    def test_error_carries_capability_and_reason(self):
        with self.assertRaises(CapabilityUnsupported) as ctx:
            self.backend.windows()
        self.assertIs(ctx.exception.capability, Capability.WINDOW_LIST)
        self.assertEqual(ctx.exception.backend, "null")
        self.assertTrue(ctx.exception.reason)


class TestSelection(unittest.TestCase):
    def setUp(self):
        # Selection is a question asked about a registry, so this class owns
        # the one it asks the question of.
        nothing_registered(self)

    def test_falls_back_to_null_when_nothing_registered(self):
        backend = select(detect())
        self.assertIsInstance(backend, NullBackend)

    def test_unknown_backend_name_is_an_error(self):
        with self.assertRaises(BackendUnavailable):
            select(detect(), "no-such-backend")

    def test_available_is_a_list(self):
        self.assertIsInstance(available(), list)

    def test_opt_in_backend_is_excluded_from_automatic_composition(self):
        # A backend whose construction can raise an interactive consent
        # dialog (the portal, in real use) must never be reached by a plain
        # connect() -- only by naming it explicitly.
        from pyguitest import backends
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class FakeOptIn(GUIBackend):
            name = "fake-optin"
            capabilities = property(lambda self: CapabilitySet())

        built = []

        def factory(env):
            built.append(1)
            return FakeOptIn()

        backends.register(factory, "fake-optin", priority=100, opt_in=True)

        automatic = select(detect())
        self.assertIsInstance(automatic, NullBackend)
        self.assertEqual(built, [])

        named = select(detect(), "fake-optin")
        self.assertIsInstance(named, FakeOptIn)
        self.assertEqual(built, [1])

    def test_already_built_members_are_closed_if_composing_them_fails(self):
        # Regression: select() instantiates every registered backend before
        # deciding how to combine them. If combining them failed, the
        # already-built members -- an open X display, a uinput device, a
        # live IPC socket in the real case -- were dropped without close().
        from pyguitest import backends
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class FakeBackend(GUIBackend):
            def __init__(self, name):
                self._name = name
                self.closed = False

            name = property(lambda self: self._name)
            capabilities = property(lambda self: CapabilitySet())

            def close(self):
                self.closed = True

        first, second = FakeBackend("a"), FakeBackend("b")
        backends.register(lambda env: first, "fake-a", priority=100)
        backends.register(lambda env: second, "fake-b", priority=90)

        with mock.patch.object(
            backends.CompositeBackend, "__init__", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                select(detect())

        self.assertTrue(first.closed)
        self.assertTrue(second.closed)

    def test_cleanup_continues_past_a_member_that_fails_to_close(self):
        # The unwinding path above when the first member's close() itself
        # raises: the second member must still be closed, and the error the
        # caller sees must stay the composing failure, not the cleanup's.
        from pyguitest import backends
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class FakeBackend(GUIBackend):
            def __init__(self, name, explodes=False):
                self._name = name
                self.explodes = explodes
                self.closed = False

            name = property(lambda self: self._name)
            capabilities = property(lambda self: CapabilitySet())

            def close(self):
                if self.explodes:
                    raise OSError("device already gone")
                self.closed = True

        first = FakeBackend("a", explodes=True)
        second = FakeBackend("b")
        backends.register(lambda env: first, "fake-a", priority=100)
        backends.register(lambda env: second, "fake-b", priority=90)

        with mock.patch.object(
            backends.CompositeBackend, "__init__", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                select(detect())

        self.assertTrue(second.closed)


class TestSelectionLogging(unittest.TestCase):
    """Backend selection is the one place a backend can drop out silently.

    No exception reaches connect(), nothing about a declined or absent
    factory shows up in the final capability set -- "why doesn't this
    desktop have window listing" had no answer without a debug log at
    exactly this point. Uses assertLogs rather than mocking the logger, so
    a change to the message text does not need a change here too, only a
    change to what is actually asserted.
    """

    def setUp(self):
        from pyguitest import backends

        self.backends = backends
        nothing_registered(self)

    def test_a_declining_factory_is_logged_with_its_reason(self):
        def factory(env):
            raise BackendUnavailable("no display server")

        self.backends.register(factory, "declines", priority=100)
        with self.assertLogs("pyguitest.backends", level="DEBUG") as ctx:
            select(detect())
        self.assertTrue(
            any("declines" in m and "no display server" in m for m in ctx.output)
        )

    def test_a_factory_returning_none_is_logged(self):
        self.backends.register(lambda env: None, "not-applicable", priority=100)
        with self.assertLogs("pyguitest.backends", level="DEBUG") as ctx:
            select(detect())
        self.assertTrue(any("not-applicable" in m for m in ctx.output))

    def test_a_successful_composition_is_logged_at_info(self):
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Fake(GUIBackend):
            name = "fake"
            capabilities = property(lambda self: CapabilitySet())

        self.backends.register(lambda env: Fake(), "fake", priority=100)
        with self.assertLogs("pyguitest.backends", level="INFO") as ctx:
            select(detect())
        self.assertTrue(any("fake" in m for m in ctx.output))

    def test_falling_back_to_null_is_logged_as_a_warning(self):
        with self.assertLogs("pyguitest.backends", level="WARNING") as ctx:
            backend = select(detect())
        self.assertIsInstance(backend, NullBackend)
        self.assertTrue(any("no backend for" in m for m in ctx.output))

    def test_a_named_backend_is_logged_too(self):
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Fake(GUIBackend):
            name = "fake"
            capabilities = property(lambda self: CapabilitySet())

        self.backends.register(lambda env: Fake(), "fake", priority=100)
        with self.assertLogs("pyguitest.backends", level="DEBUG") as ctx:
            select(detect(), "fake")
        self.assertTrue(any("fake" in m for m in ctx.output))


class TestNamedComposition(unittest.TestCase):
    """`select(env, ["a", "b"])` -- composing exactly the backends named.

    The case this exists for: pairing an opt-in input backend with the
    element and window access a plain connect() would have given you.
    Automatic composition skips opt-in factories so a consent dialog is
    never raised by surprise, which used to leave callers opening two
    sessions and remembering which one answered what.
    """

    def setUp(self):
        from pyguitest import backends

        self.backends = backends
        nothing_registered(self)
        self.built: dict = {}

    def _fake(self, name, caps=(), builds=True, reports=None):
        """Register a fake backend, and hand back the instances it builds.

        `reports` is the name the backend gives for itself when that differs
        from the name it is registered under -- the `imagesearch:compare`
        convention four real backends follow.
        """
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Fake(GUIBackend):
            def __init__(self, **options):
                self._name = reports or name
                self.options = options
                self.closed = False

            name = property(lambda self: self._name)
            capabilities = property(lambda self: CapabilitySet(set(caps)))

            def close(self):
                self.closed = True

        def factory(environment, **options):
            if not builds:
                return None
            self.built[name] = Fake(**options)
            return self.built[name]

        return factory

    def _register(self, *entries):
        """Register (name, priority, kwargs-for-_fake) in the given order."""
        for name, priority, kwargs in entries:
            self.backends.register(self._fake(name, **kwargs), name, priority=priority)

    def test_a_named_list_composes_exactly_those_backends(self):
        self._register(("a", 90, {}), ("b", 80, {}), ("c", 70, {}))
        backend = select(detect(), ["a", "c"])
        self.assertEqual([m.name for m in backend.members], ["a", "c"])

    def test_the_callers_order_is_the_precedence_not_the_registry_priority(self):
        # The whole point of naming an order: "b" is registered lower than
        # "a" and would lose this capability under automatic composition.
        self._register(
            ("a", 90, {"caps": (Capability.WINDOW_LIST,)}),
            ("b", 10, {"caps": (Capability.WINDOW_LIST,)}),
        )
        first = select(detect(), ["b", "a"])
        self.assertEqual(first.provider(Capability.WINDOW_LIST).name, "b")
        second = select(detect(), ["a", "b"])
        self.assertEqual(second.provider(Capability.WINDOW_LIST).name, "a")

    def test_automatic_composition_still_orders_by_priority(self):
        self._register(
            ("a", 90, {"caps": (Capability.WINDOW_LIST,)}),
            ("b", 10, {"caps": (Capability.WINDOW_LIST,)}),
        )
        self.assertEqual(select(detect()).provider(Capability.WINDOW_LIST).name, "a")

    def test_one_name_in_a_list_is_the_backend_itself_not_a_composite(self):
        # Same object select(env, "a") hands back: a composite of one only
        # adds a layer of dispatch to reach the only member there is.
        self._register(("a", 90, {}))
        self.assertIs(type(select(detect(), ["a"])), type(select(detect(), "a")))

    def test_a_named_backend_that_cannot_build_raises(self):
        # Where automatic composition reads None as "not applicable here"
        # and moves on, a name is a request: dropping it would hand back a
        # session missing the capability that motivated asking for it.
        self._register(("a", 90, {}), ("gone", 80, {"builds": False}))
        with self.assertRaises(BackendUnavailable) as ctx:
            select(detect(), ["a", "gone"])
        self.assertIn("gone", str(ctx.exception))
        self.assertIsInstance(select(detect()), object)  # automatic still fine

    def test_an_earlier_member_is_closed_when_a_later_one_fails(self):
        self._register(("a", 90, {}), ("gone", 80, {"builds": False}))
        with self.assertRaises(BackendUnavailable):
            select(detect(), ["a", "gone"])
        self.assertTrue(self.built["a"].closed)

    def test_an_earlier_member_failing_to_close_does_not_leak_the_others(self):
        # The same unwinding path when the first already-built member's
        # close() raises: the second must still be closed, and the caller
        # must still see the BackendUnavailable that started the unwind,
        # not the cleanup's own error.
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Explosive(GUIBackend):
            name = "explosive"
            capabilities = property(lambda self: CapabilitySet())

            def close(self):
                raise OSError("device already gone")

        self.backends.register(
            lambda environment, **options: Explosive(), "explosive", priority=95
        )
        self._register(("b", 90, {}), ("gone", 80, {"builds": False}))
        with self.assertRaises(BackendUnavailable):
            select(detect(), ["explosive", "b", "gone"])
        self.assertTrue(self.built["b"].closed)

    def test_an_unknown_name_in_a_list_is_an_error(self):
        self._register(("a", 90, {}))
        with self.assertRaises(BackendUnavailable) as ctx:
            select(detect(), ["a", "no-such-backend"])
        self.assertIn("no-such-backend", str(ctx.exception))

    def test_a_repeated_name_is_an_error(self):
        self._register(("a", 90, {}))
        with self.assertRaises(ValueError) as ctx:
            select(detect(), ["a", "a"])
        self.assertIn("repeat", str(ctx.exception))

    def test_an_empty_sequence_is_an_error_rather_than_automatic_detection(self):
        with self.assertRaises(ValueError) as ctx:
            select(detect(), [])
        self.assertIn("empty", str(ctx.exception))

    def test_options_are_keyed_by_backend_name(self):
        self._register(("a", 90, {}), ("b", 80, {}))
        select(detect(), ["a", "b"], {"b": {"persist_mode": 2}})
        self.assertEqual(self.built["a"].options, {})
        self.assertEqual(self.built["b"].options, {"persist_mode": 2})

    def test_a_flat_options_dict_with_a_list_is_refused_not_guessed(self):
        # Guessing would hand persist_mode to whichever factory happened to
        # accept it, which is the wrong backend half the time and silent.
        self._register(("a", 90, {}), ("b", 80, {}))
        with self.assertRaises(ValueError) as ctx:
            select(detect(), ["a", "b"], {"persist_mode": 2})
        self.assertIn("keyed by backend name", str(ctx.exception))

    def test_a_single_name_still_takes_a_flat_dict_even_of_dicts(self):
        # Regression guard: the keyed form must not be inferred from the
        # contents, or an option whose value is itself a dict would be read
        # as a per-backend mapping and rejected.
        self._register(("a", 90, {}))
        select(detect(), "a", {"config": {"nested": True}})
        self.assertEqual(self.built["a"].options, {"config": {"nested": True}})

    def test_member_reaches_one_backends_own_extras(self):
        self._register(("a", 90, {}), ("b", 80, {}))
        backend = select(detect(), ["a", "b"])
        self.assertIs(backend.member("b"), self.built["b"])

    def test_member_takes_the_registry_name_of_a_tool_backed_backend(self):
        # Four backends report the tool they found as part of their name --
        # imagesearch:compare, input:wtype, capture:grim, clipboard:wl-paste
        # -- so asking for them by the name you selected them with must work
        # without knowing which tool the machine happened to have.
        self._register(
            ("a", 90, {}),
            ("imagesearch", 80, {"reports": "imagesearch:compare"}),
        )
        backend = select(detect(), ["a", "imagesearch"])
        found = self.built["imagesearch"]
        self.assertIs(backend.member("imagesearch"), found)
        self.assertIs(backend.member("imagesearch:compare"), found)

    def test_member_names_what_is_actually_there_when_it_misses(self):
        self._register(("a", 90, {}), ("b", 80, {}))
        backend = select(detect(), ["a", "b"])
        with self.assertRaises(PyGUITestError) as ctx:
            backend.member("eiinput")
        self.assertIn("a, b", str(ctx.exception))

    def test_connect_accepts_a_list_end_to_end(self):
        self._register(("a", 90, {"caps": (Capability.WINDOW_LIST,)}), ("b", 80, {}))
        with connect(backend=["b", "a"]) as gui:
            self.assertEqual(gui.backend.name, "b+a")
            self.assertTrue(gui.supports(Capability.WINDOW_LIST))


class TestOptionsWithNoBackendNamed(TestNamedComposition):
    """`backend_options` reaches automatic composition, keyed by name.

    It was read only when a backend was named, so the call
    `docs/troubleshooting.md` prescribes for a slow accessibility bus --
    `connect(backend_options={"atspi": {"call_timeout": 45}})` -- changed
    nothing and said nothing.
    """

    def test_options_reach_the_backend_they_are_keyed_to(self):
        self._register(("a", 90, {}), ("b", 80, {}))
        select(detect(), None, {"b": {"call_timeout": 45}})
        self.assertEqual(self.built["a"].options, {})
        self.assertEqual(self.built["b"].options, {"call_timeout": 45})

    def test_a_name_that_is_no_backend_is_refused(self):
        self._register(("a", 90, {}))
        with self.assertRaises(ValueError) as raised:
            select(detect(), None, {"atsp": {"call_timeout": 45}})
        self.assertIn("'atsp'", str(raised.exception))
        self.assertNotIn("a", self.built)

    def test_a_flat_dict_is_refused_the_same_way(self):
        # With nothing named there is no backend a flat option belongs to.
        self._register(("a", 90, {}))
        with self.assertRaises(ValueError):
            select(detect(), None, {"call_timeout": 45})

    def test_options_for_an_opt_in_backend_say_to_name_it(self):
        self._register(("a", 90, {}))
        self.backends.register(self._fake("asks"), "asks", priority=50, opt_in=True)
        with self.assertRaises(ValueError) as raised:
            select(detect(), None, {"asks": {"persist_mode": 2}})
        self.assertIn("backend=", str(raised.exception))
        self.assertNotIn("asks", self.built)

    def test_options_for_a_backend_this_desktop_lacks_are_not_an_error(self):
        # One script, several desktops: {"atspi": ...} on Windows configures
        # a member that session does not have.
        self._register(("a", 90, {}), ("elsewhere", 80, {"builds": False}))
        backend = select(detect(), None, {"elsewhere": {"call_timeout": 45}})
        self.assertEqual(backend.name, "a")

    def test_an_option_the_factory_has_no_parameter_for_is_a_type_error(self):
        self.backends.register(lambda environment: None, "strict", priority=90)
        with self.assertRaises(TypeError):
            select(detect(), None, {"strict": {"nope": 1}})


class TestNoFactoryDropsAnOption(unittest.TestCase):
    """Every registered factory refuses an option it does not understand.

    `select` promises a TypeError for one, "since the alternative is
    silently ignoring what the caller asked for" -- and three factories
    did exactly that, taking `**options` and reading none or one of them.
    `connect(backend="x11", backend_options={"display": ":99"})` drove the
    ambient `$DISPLAY`.

    Compared across the whole registry rather than fixed where it was
    noticed: a factory either has no `**options` at all, so Python refuses
    the extra itself, or hands the whole dict on to a constructor that
    does.
    """

    def test_a_factory_taking_arbitrary_options_forwards_all_of_them(self):
        import inspect

        for _priority, name, factory, _opt_in in backends._REGISTRY:
            parameters = inspect.signature(factory).parameters.values()
            if not any(p.kind is p.VAR_KEYWORD for p in parameters):
                continue
            with self.subTest(backend=name):
                self.assertIn("**options)", inspect.getsource(factory))

    def test_the_factories_that_dropped_options_now_refuse_them(self):
        environment = _env(session_type=SessionType.X11)
        for factory in (
            backends._x11_factory,
            backends._win32_factory,
            backends._uia_factory,
            backends._atspi_factory,
        ):
            with self.subTest(factory=factory.__name__), self.assertRaises(TypeError):
                factory(environment, display=":99")

    def test_x11_builds_on_a_named_display_whatever_the_session_type(self):
        # A headless login detects as neither X11 nor XWayland, and that is
        # where a virtual X server gets driven.
        with (
            mock.patch("pyguitest.backends.x11.available", return_value=True),
            mock.patch("pyguitest.backends.x11.X11Backend") as built,
        ):
            environment = _env(session_type=SessionType.WAYLAND)
            backends._x11_factory(environment, display_name=":99")
        built.assert_called_once_with(environment, display_name=":99")

    def test_atspi_hands_call_timeout_to_the_backend(self):
        with (
            mock.patch("pyguitest.backends._atspi.available", return_value=True),
            mock.patch("pyguitest.backends._atspi.AtspiBackend") as built,
        ):
            environment = _env()
            backends._atspi_factory(environment, call_timeout=45)
            backends._atspi_factory(environment)
        self.assertEqual(
            built.call_args_list,
            [mock.call(environment, call_timeout=45), mock.call(environment)],
        )


class TestSessionFacade(unittest.TestCase):
    def setUp(self):
        # Every test here is about a session with *few* capabilities -- one of
        # them says so in its name -- so the registry this machine can fill is
        # emptied rather than composed. Left populated, a Windows or macOS run
        # builds a real backend and `require()` below stops being the
        # whole-declared-set question it is written as.
        nothing_registered(self)

    def test_connect_never_raises_on_a_limited_desktop(self):
        with connect() as gui:
            self.assertTrue(gui.supports(Capability.PROCESS_LAUNCH))
            self.assertIn("backend", gui.report())

    def test_tier_one_operations_work_without_a_display_server(self):
        with connect() as gui:
            result = gui.run_app([sys.executable, "-c", ""])
            self.assertEqual(result.returncode, 0)

    def test_require_raises_for_the_whole_declared_set(self):
        with connect() as gui:
            gui.require(Capability.PROCESS_LAUNCH)  # fine
            with self.assertRaises(CapabilityUnsupported):
                gui.require(Capability.PROCESS_LAUNCH, Capability.WINDOW_LIST)

    def test_private_attributes_still_raise_attribute_error(self):
        with connect() as gui:
            with self.assertRaises(AttributeError):
                gui._nonexistent

    def test_a_missing_backend_attribute_raises_rather_than_recursing(self):
        # Regression: __getattr__ read self.backend, which re-enters
        # __getattr__ when "backend" itself is absent -- unpickling,
        # copy.copy, or a subclass that skipped __init__ all hit this and
        # got RecursionError instead of the real AttributeError.
        import pyguitest

        broken = object.__new__(pyguitest.Session)
        with self.assertRaises(AttributeError):
            broken.windows()


class TestTierSixOnSession(unittest.TestCase):
    """Session's own spelling of the six ops only X11Backend serves.

    Regression: before this, `gui.pointer_position()` and friends worked
    only through Session.__getattr__'s dynamic forward -- correct, since
    an X11 session composes by default, but invisible to an editor and a
    type checker. Now each has a real, written-out Session method; this
    checks it still reaches the same backend call with the same arguments
    and return value, the way TestTierSixDispatch in test_composite.py
    already checks CompositeBackend does one layer down.
    """

    def _session(self):
        import pyguitest
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Tier6Backend(GUIBackend):
            name = "tier6"
            capabilities = CapabilitySet(
                {
                    Capability.POINTER_QUERY,
                    Capability.INPUT_STATE_QUERY,
                    Capability.WINDOW_TITLE_SET,
                    Capability.WINDOW_LOWER,
                    Capability.WINDOW_CURSOR_QUERY,
                }
            )

            def __init__(self):
                self.calls = []

            def pointer_position(self):
                return (12, 34)

            def is_button_pressed(self, button):
                self.calls.append(("is_button_pressed", button))
                return True

            def is_key_pressed(self, key):
                self.calls.append(("is_key_pressed", key))
                return False

            def set_window_title(self, window, title):
                self.calls.append(("set_window_title", window, title))

            def lower_window(self, window):
                self.calls.append(("lower_window", window))

            def is_window_cursor(self, window, shape):
                self.calls.append(("is_window_cursor", window, shape))
                return True

        backend = Tier6Backend()
        return pyguitest.Session(backend, detect()), backend

    def test_every_tier_six_operation_reaches_the_backend(self):
        gui, backend = self._session()
        self.assertEqual(gui.pointer_position(), (12, 34))
        self.assertTrue(gui.is_button_pressed(1))
        self.assertFalse(gui.is_key_pressed("a"))
        gui.set_window_title("w", "New")
        gui.lower_window("w")
        self.assertTrue(gui.is_window_cursor("w", 68))
        self.assertEqual(
            backend.calls,
            [
                ("is_button_pressed", 1),
                ("is_key_pressed", "a"),
                ("set_window_title", "w", "New"),
                ("lower_window", "w"),
                ("is_window_cursor", "w", 68),
            ],
        )

    def test_an_unsupporting_backend_raises_capability_unsupported(self):
        # Not the AttributeError a dynamic forward to a backend lacking the
        # method used to give -- GUIBackend's new stub raises the typed
        # error instead, same as every other Session operation.
        import pyguitest

        gui = pyguitest.Session(NullBackend(), detect())
        with self.assertRaises(CapabilityUnsupported):
            gui.pointer_position()


class TestKeymapSafetyReachesTheSession(unittest.TestCase):
    """The public read for "which characters can this session type".

    TEXT_ENTRY answers whether typing works at all, which on a raw-scancode
    route is genuinely yes for ASCII; `keymap_safe` is the narrower question,
    and before it was exposed a caller could only discover the difference
    from the traceback `type_text` raises on the first accented letter.
    """

    def _session(self, keymap_safe):
        import pyguitest
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class TypingBackend(GUIBackend):
            name = "typing"
            capabilities = property(lambda self: CapabilitySet({Capability.TEXT_ENTRY}))

        TypingBackend.keymap_safe = keymap_safe
        return pyguitest.Session(TypingBackend(), detect())

    def test_an_ascii_only_route_reports_unsafe(self):
        gui = self._session(False)
        self.assertFalse(gui.keymap_safe)
        # Still supported: the capability and the keymap question are
        # separate answers, and conflating them would make an ASCII-only
        # suite skip work that runs perfectly well.
        self.assertTrue(gui.supports(Capability.TEXT_ENTRY))

    def test_a_keymap_aware_route_reports_safe(self):
        self.assertTrue(self._session(True).keymap_safe)

    def test_the_base_default_is_safe(self):
        # Every backend that carries its own keymap, which is all but uinput.
        from pyguitest.backends.base import GUIBackend

        self.assertTrue(GUIBackend.keymap_safe)


def _env(**overrides):
    """A detected Environment with fields overridden.

    `_platform` is pinned to Linux first, because `_classify` asks it before it
    reads a single variable -- on Windows and macOS it asks nothing else, since
    several of those variables can be set there by something that is not the
    OS. Without the pin the GNOME/Wayland fixture below was a WIN32/DWM one on
    Windows and a DARWIN/Quartz one on macOS, so
    `TestCaptureFactory.test_spectacle_is_not_offered_on_mutter` -- whose whole
    subject is the Mutter half of "a GNOME Wayland session" -- was asserting
    the compositor gate against a session with no Mutter in it, and failed on
    both of those runners while passing on Linux. `test_session.py`,
    `test_hints.py` and `test_cli_report.py` all carry this same pin.
    """
    with mock.patch("pyguitest.session._platform", return_value="linux"):
        base = detect({"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "GNOME"})
    return dataclasses.replace(base, **overrides)


class TestCaptureFactory(unittest.TestCase):
    """Which screenshot tool a session is given, if any.

    Selection is where the capture bugs lived. A tool being installed was
    treated as a tool being usable, and gnome-screenshot on GNOME Wayland
    is installed, selected, and hangs for the full subprocess timeout.
    """

    def _factory(self, environment):
        return backends._capture_factory(environment)

    def test_a_real_x11_session_may_use_the_root_reading_tools(self):
        with mock.patch.object(tools.ExternalTool, "present", True):
            backend = self._factory(_env(session_type=SessionType.X11))
        self.assertIsNotNone(backend)

    def test_xwayland_never_gets_a_root_reading_tool(self):
        # The X root is unreadable there, and gnome-screenshot does not
        # fail quickly -- it hangs. Both must be excluded.
        with mock.patch.object(tools.ExternalTool, "present", True):
            backend = self._factory(_env(session_type=SessionType.XWAYLAND))
        if backend is not None:
            self.assertNotIn(backend.tool.name, ("gnome-screenshot", "import"))

    def test_pure_wayland_never_gets_one_either(self):
        with mock.patch.object(tools.ExternalTool, "present", True):
            backend = self._factory(_env(session_type=SessionType.WAYLAND))
        if backend is not None:
            self.assertNotIn(backend.tool.name, ("gnome-screenshot", "import"))

    def test_no_tool_installed_yields_no_backend(self):
        with mock.patch.object(tools.ExternalTool, "present", False):
            self.assertIsNone(self._factory(_env(session_type=SessionType.X11)))

    def _only(self, *names):
        """Pretend exactly `names` is installed, whatever the host has."""
        return mock.patch.object(
            tools.ExternalTool, "present", property(lambda self: self.name in names)
        )

    def test_spectacle_is_not_offered_on_mutter(self):
        # Live regression, Fedora 44 / GNOME Shell 50.0: connect() picked
        # capture:spectacle and declared SCREEN_CAPTURE, then screenshot(),
        # a region capture and locate_image() all failed -- spectacle refuses
        # to run without KWin. On Mutter there is no tool to offer here, and
        # the Screenshot portal is the path (hints.py says so once this list
        # stops lying).
        with self._only("spectacle"):
            self.assertIsNone(self._factory(_env(session_type=SessionType.WAYLAND)))

    def test_spectacle_is_offered_on_kwin(self):
        with self._only("spectacle"):
            backend = self._factory(
                _env(session_type=SessionType.WAYLAND, compositor=Compositor.KWIN)
            )
        self.assertIsNotNone(backend)
        self.assertEqual(backend.tool.name, "spectacle")

    def test_grim_is_not_offered_off_wlroots(self):
        with self._only("grim"):
            self.assertIsNone(self._factory(_env(session_type=SessionType.WAYLAND)))

    def test_grim_is_offered_on_wlroots(self):
        with self._only("grim"):
            backend = self._factory(
                _env(session_type=SessionType.WAYLAND, compositor=Compositor.WLROOTS)
            )
        self.assertIsNotNone(backend)
        self.assertEqual(backend.tool.name, "grim")


class TestInputFactoryRanking(unittest.TestCase):
    """Input transports are ranked by correctness before convenience.

    The ordering is a policy, not an implementation detail: a keymap-unsafe
    tool types the wrong characters on a non-US layout, so it must lose to
    a safe one even though both "work".
    """

    def _pick(self, environment, present):
        with mock.patch.object(
            tools.ExternalTool, "present", property(lambda self: self.name in present)
        ):
            with mock.patch("pyguitest.backends.uinput.available", return_value=False):
                # The ydotool construction probe asks the real binary; these
                # tests rank pretend-installed tools on machines without it.
                with mock.patch.object(input_module, "_require_modern_ydotool"):
                    return backends._input_factory(environment)

    def test_a_keymap_safe_tool_wins_over_an_unsafe_one(self):
        backend = self._pick(_env(session_type=SessionType.X11), {"ydotool", "xdotool"})
        # xdotool resolves keysyms against the server's live map; ydotool
        # injects scancodes below the compositor and cannot.
        self.assertEqual(backend.tool.name, "xdotool")

    def test_an_unsafe_tool_is_still_better_than_nothing(self):
        backend = self._pick(_env(session_type=SessionType.X11), {"ydotool"})
        self.assertEqual(backend.tool.name, "ydotool")

    def test_an_x11_only_tool_is_not_offered_to_a_wayland_session(self):
        # xdotool runs there and reaches no native Wayland client.
        backend = self._pick(_env(session_type=SessionType.WAYLAND), {"xdotool"})
        self.assertIsNone(backend)

    def test_a_compositor_gated_tool_is_not_offered_to_a_plain_x11_session(self):
        # Regression: the compositor gate was `compositor is WLROOTS or
        # x11`, so wtype survived discovery wherever an X connection
        # existed. Being keymap-safe it then outranked xdotool, so a
        # session xdotool would have driven correctly got a backend that
        # fails on every call -- wtype needs zwp_virtual_keyboard_manager_v1,
        # and an X server is not that.
        backend = self._pick(
            _env(session_type=SessionType.X11, compositor=Compositor.NONE),
            {"wtype", "xdotool"},
        )
        self.assertEqual(backend.tool.name, "xdotool")

    def test_a_compositor_gated_tool_is_not_offered_to_gnome_xwayland_either(self):
        # Same trap, the commoner session: Mutter implements none of the
        # protocols wtype needs, XWayland or not.
        backend = self._pick(
            _env(session_type=SessionType.XWAYLAND, compositor=Compositor.MUTTER),
            {"wtype", "xdotool"},
        )
        self.assertEqual(backend.tool.name, "xdotool")

    def test_wtype_is_offered_on_cosmic(self):
        # COSMIC (Smithay) implements zwp_virtual_keyboard_manager_v1, which
        # wtype needs, so it must be offered there -- unlike on Mutter.
        backend = self._pick(
            _env(session_type=SessionType.WAYLAND, compositor=Compositor.COSMIC),
            {"wtype"},
        )
        self.assertIsNotNone(backend)
        self.assertEqual(backend.tool.name, "wtype")

    def test_a_wlroots_session_with_xwayland_still_gets_its_wlroots_tool(self):
        # The narrowing must not cost sway anything: its compositor is
        # WLROOTS whether or not the session also carries an X display.
        backend = self._pick(
            _env(session_type=SessionType.XWAYLAND, compositor=Compositor.WLROOTS),
            {"wtype", "xdotool"},
        )
        self.assertEqual(backend.tool.name, "wtype")

    def test_uinput_is_preferred_over_a_keymap_unsafe_tool(self):
        # Both are keymap-unsafe, but uinput holds one device open instead
        # of spawning a process per event.
        fake = mock.Mock()
        with mock.patch.object(
            tools.ExternalTool, "present", property(lambda self: self.name == "ydotool")
        ):
            with mock.patch("pyguitest.backends.uinput.available", return_value=True):
                with mock.patch(
                    "pyguitest.backends.uinput.UinputBackend", return_value=fake
                ):
                    backend = backends._input_factory(
                        _env(session_type=SessionType.WAYLAND)
                    )
        self.assertIs(backend, fake)


class TestKScreenFactoryIsWaylandOnly(unittest.TestCase):
    """`Compositor.KWIN` also names Plasma on X11, where kscreen must stand aside.

    kscreen-doctor still answers there, in scale-divided logical units --
    not the physical X-root space the session's windows, captures and
    pointer live in. Composed, it outranked `x11` (priority 56 against 40)
    as the SCREEN_INFO provider, so `desktop_region()` answered a logical
    rectangle against physical captures: locate_image shrank every match
    by the global scale and the follow-up click landed short.
    """

    def test_declines_a_plain_x11_plasma_session(self):
        with mock.patch("pyguitest.backends.kscreen.available", return_value=True):
            self.assertIsNone(
                backends._kscreen_factory(
                    _env(session_type=SessionType.X11, compositor=Compositor.KWIN)
                )
            )

    def test_still_builds_on_kwin_wayland(self):
        with mock.patch("pyguitest.backends.kscreen.available", return_value=True):
            built = backends._kscreen_factory(
                _env(session_type=SessionType.WAYLAND, compositor=Compositor.KWIN)
            )
        self.assertIsNotNone(built)

    def test_still_builds_on_kwin_xwayland(self):
        # XWAYLAND is a real Wayland session (a compositor plus an X
        # socket), where KScreen's logical layout is the right space.
        with mock.patch("pyguitest.backends.kscreen.available", return_value=True):
            built = backends._kscreen_factory(
                _env(session_type=SessionType.XWAYLAND, compositor=Compositor.KWIN)
            )
        self.assertIsNotNone(built)


class TestPointerFactory(unittest.TestCase):
    """The pointer factory fills exactly the gap a typing-only winner leaves.

    On COSMIC (and a wlroots session without wdotool) the input factory's
    keymap-safe winner is wtype, which serves no pointer capability at all;
    the composed session then cannot click anything. This second member adds
    the pointer -- and must add nothing anywhere the input factory's own
    choice already serves it, or every session grows a duplicate transport.
    """

    _COSMIC = _env(session_type=SessionType.WAYLAND, compositor=Compositor.COSMIC)

    def _pick(self, environment, present, uinput_available=False):
        with mock.patch.object(
            tools.ExternalTool, "present", property(lambda self: self.name in present)
        ):
            with mock.patch(
                "pyguitest.backends.uinput.available", return_value=uinput_available
            ):
                with mock.patch.object(input_module, "_require_modern_ydotool"):
                    return backends._pointer_factory(environment)

    def test_cosmic_with_wtype_gets_ydotool_for_the_pointer(self):
        backend = self._pick(self._COSMIC, {"wtype", "ydotool"})
        self.assertIsNotNone(backend)
        self.assertEqual(backend.tool.name, "ydotool")

    def test_uinput_is_preferred_over_ydotool(self):
        fake = mock.Mock()
        with mock.patch.object(
            tools.ExternalTool,
            "present",
            property(lambda self: self.name in {"wtype", "ydotool"}),
        ):
            with mock.patch("pyguitest.backends.uinput.available", return_value=True):
                with mock.patch(
                    "pyguitest.backends.uinput.UinputBackend", return_value=fake
                ):
                    backend = backends._pointer_factory(self._COSMIC)
        self.assertIs(backend, fake)

    def test_declines_when_the_keymap_safe_winner_serves_the_pointer(self):
        # xdotool is keymap-safe and pointer-capable: the input factory
        # returns it and there is no gap to fill.
        backend = self._pick(_env(session_type=SessionType.X11), {"xdotool", "ydotool"})
        self.assertIsNone(backend)

    def test_declines_without_any_keymap_safe_tool(self):
        # The input factory itself falls through to uinput/ydotool then;
        # building the same transport twice serves nothing.
        backend = self._pick(self._COSMIC, {"ydotool"})
        self.assertIsNone(backend)

    def test_declines_when_nothing_pointer_capable_exists(self):
        backend = self._pick(self._COSMIC, {"wtype"})
        self.assertIsNone(backend)


class TestOtherFactoriesDeclineCleanly(unittest.TestCase):
    """A factory that plainly cannot serve a session returns None.

    The wrong session type, a library not importable, an extension not
    available. That is a different case from a *construction* failure with a real,
    specific reason -- see TestConstructionFailuresPropagateWhenNamed for
    what happens to one of those, which changed: it used to be swallowed
    inside the factory too, and now only automatic composition swallows
    it (_auto_build), so a caller who named the backend directly gets the
    real reason instead of a generic one.
    """

    def test_x11_declines_a_pure_wayland_session(self):
        self.assertIsNone(backends._x11_factory(_env(session_type=SessionType.WAYLAND)))

    def test_x11_declines_when_python_xlib_is_absent(self):
        with mock.patch("pyguitest.backends.x11.available", return_value=False):
            self.assertIsNone(backends._x11_factory(_env(session_type=SessionType.X11)))

    def test_gnomeshell_declines_off_mutter(self):
        self.assertIsNone(
            backends._gnomeshell_factory(_env(compositor=Compositor.WLROOTS))
        )

    def test_atspi_declines_when_dogtail_is_absent(self):
        # Both inputs have to be pinned, not just the first. `available()`
        # answers False for two different reasons and the factory tells
        # them apart by asking about the bus -- so leaving that unpatched
        # made this test read the machine it ran on. It passed on a
        # desktop and failed on CI, where nothing answers org.a11y.Bus.
        with (
            mock.patch("pyguitest.backends.atspi.available", return_value=False),
            mock.patch(
                "pyguitest.backends.atspi.a11y_bus_reachable", return_value=True
            ),
        ):
            self.assertIsNone(backends._atspi_factory(_env()))

    def test_atspi_raises_the_bus_reason_rather_than_declining(self):
        # The other half of that split, and the case a plain None would
        # describe badly: dogtail may well be installed and the backend
        # perfectly applicable, with only the accessibility bus missing.
        # A caller who named `atspi` gets that reason instead of the
        # registry's generic "cannot drive this session".
        with (
            mock.patch("pyguitest.backends.atspi.available", return_value=False),
            mock.patch(
                "pyguitest.backends.atspi.a11y_bus_reachable", return_value=False
            ),
            self.assertRaises(BackendUnavailable) as caught,
        ):
            backends._atspi_factory(_env())
        self.assertIn("org.a11y.Bus", str(caught.exception))

    def test_portalcapture_declines_without_pygobject(self):
        with mock.patch(
            "pyguitest.backends.portalcapture.available", return_value=False
        ):
            self.assertIsNone(backends._portalcapture_factory(_env()))

    def test_a_backend_unavailable_during_construction_now_propagates(self):
        # Changed on purpose (2026-09-02): this used to assertIsNone, with
        # the factory itself swallowing the exception. Doing that inside
        # every factory was what threw away the real reason for a caller
        # who named the backend directly -- connect(backend="x11") saw only
        # select()'s own generic "cannot drive this session", never "no
        # display". The swallow now lives one level up, in _auto_build,
        # which only automatic composition goes through; see
        # TestConstructionFailuresPropagateWhenNamed for that half.
        with mock.patch("pyguitest.backends.x11.available", return_value=True):
            with mock.patch(
                "pyguitest.backends.x11.X11Backend",
                side_effect=BackendUnavailable("no display"),
            ):
                with self.assertRaises(BackendUnavailable) as ctx:
                    backends._x11_factory(_env(session_type=SessionType.X11))
                self.assertIn("no display", str(ctx.exception))


class TestConstructionFailuresPropagateWhenNamed(unittest.TestCase):
    """The real reason a construction failure raised survives when named.

    But only when the backend was named -- automatic composition still
    treats it exactly like a factory that returned None outright.
    Registry-swapped rather than driven against a real backend, so this is
    deterministic regardless of what is actually installed on the machine
    running the suite -- unlike TestOtherFactoriesDeclineCleanly, which is
    about one specific real factory's own shape.
    """

    def setUp(self):
        self.backends = backends
        nothing_registered(self)

    def _register_failing(self, name, priority=50, opt_in=False, reason="nope"):
        def factory(environment, **options):
            raise BackendUnavailable(reason)

        self.backends.register(factory, name, priority=priority, opt_in=opt_in)

    def test_named_selection_surfaces_the_real_reason(self):
        self._register_failing("flaky", reason="the daemon is not running")
        with self.assertRaises(BackendUnavailable) as ctx:
            select(detect(), "flaky")
        self.assertIn("the daemon is not running", str(ctx.exception))

    def test_a_named_sequence_also_surfaces_the_real_reason(self):
        self._register_failing("flaky", reason="a specific, real reason")
        with self.assertRaises(BackendUnavailable) as ctx:
            select(detect(), ["flaky"])
        self.assertIn("a specific, real reason", str(ctx.exception))

    def test_a_token_from_an_earlier_member_is_on_the_later_ones_error(self):
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Approved(GUIBackend):
            capabilities = property(lambda self: CapabilitySet())

            def __init__(self, name):
                self._name = name
                self.restore_token = f"{name}'s"

            name = property(lambda self: self._name)

        for name in ("first", "second"):
            self.backends.register(lambda env, name=name: Approved(name), name)
        self._register_failing("flaky")
        for names, token in (
            (["first", "flaky"], "first's"),
            (["flaky", "first"], None),
            # Which backend it belongs to could not be said.
            (["first", "second", "flaky"], None),
        ):
            with self.subTest(names=names):
                with self.assertRaises(BackendUnavailable) as ctx:
                    select(detect(), names)
                self.assertEqual(ctx.exception.restore_token, token)

    def test_an_opt_in_factory_gets_the_same_treatment(self):
        # The concrete motivating case: eiinput/portal/portalcapture are all
        # opt_in=True, reachable only by name -- exactly where the old
        # swallow-and-genericize behavior was most damaging, since naming
        # one of these *is* the caller asking for the specific outcome.
        self._register_failing("flaky", opt_in=True, reason="PyGObject is missing")
        with self.assertRaises(BackendUnavailable) as ctx:
            select(detect(), "flaky")
        self.assertIn("PyGObject is missing", str(ctx.exception))

    def test_automatic_composition_still_swallows_it_and_moves_on(self):
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Working(GUIBackend):
            name = "working"
            capabilities = property(lambda self: CapabilitySet())

        self._register_failing("flaky", priority=100, reason="boom")
        self.backends.register(lambda env: Working(), "working", priority=10)
        # Must not raise, and must still pick up the member that did build.
        self.assertEqual(select(detect()).name, "working")


class TestScreenSize(unittest.TestCase):
    """uinput needs a real screen size at device-creation time.

    Absolute axes are declared once and cannot be changed, so a device
    built for 1920x1080 on a 4K output makes every move_mouse land
    somewhere else. Guessing is the failure being avoided.

    A test that wants only xrandr in play must pin `compositor=Compositor.
    NONE` explicitly rather than relying on `_env`'s default: this file's
    machine runs GNOME with a reachable session bus, so `_env`'s default
    `XDG_CURRENT_DESKTOP=GNOME` resolves to `Compositor.MUTTER`, and an
    unpinned test here reaches the *real* desktop's DisplayConfig instead
    of the mock -- caught only because the real answer and the fallback
    constant happened to both be 1920x1080 on this box, which let one such
    test pass for the wrong reason before this note was added.
    """

    def setUp(self):
        # Hermetic: the X-connection source would otherwise reach whatever real
        # display the test machine has, and answer in place of the fallback
        # these tests are about. Its own tests below put it back.
        patcher = mock.patch.object(backends, "_xlib_size", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Same hazard for the Wayland sources: `_wlroots_size` consults
        # NIRI_SOCKET before any mocked CLI, so a test run on a real niri/sway/
        # Hyprland session reaches that live compositor's own IPC and answers
        # over the mock. Clear the signatures; the tests that want one set it
        # back with their own patch.dict. Found live on KaOS/niri.
        env = mock.patch.dict("os.environ")
        env.start()
        self.addCleanup(env.stop)
        for var in ("NIRI_SOCKET", "SWAYSOCK", "I3SOCK", "HYPRLAND_INSTANCE_SIGNATURE"):
            os.environ.pop(var, None)
        # And the protocol itself: `_wayland_size` binds wl_output over the
        # session's real socket -- on this GNOME box it answers the live
        # layout (measured: 1920x955) in place of the fallback these tests
        # are about. Its own test below puts it back.
        wayland = mock.patch.object(backends, "_wayland_size", return_value=None)
        wayland.start()
        self.addCleanup(wayland.stop)

    def test_it_falls_back_rather_than_raising_when_nothing_answers(self):
        with mock.patch("shutil.which", return_value=None):
            size = backends._screen_size(
                _env(session_type=SessionType.WAYLAND, compositor=Compositor.NONE)
            )
        self.assertEqual(size, backends._FALLBACK_SCREEN_SIZE)

    def test_a_broken_tool_falls_back_too(self):
        with mock.patch("shutil.which", return_value="/usr/bin/xrandr"):
            with mock.patch("subprocess.run", side_effect=OSError("boom")):
                size = backends._screen_size(
                    _env(session_type=SessionType.X11, compositor=Compositor.NONE)
                )
        self.assertEqual(size, backends._FALLBACK_SCREEN_SIZE)

    def test_the_x_root_answers_when_xrandr_is_not_installed(self):
        # The case found live: Fedora ships no xrandr, and a shell with no
        # XDG_CURRENT_DESKTOP gives no compositor to ask, so this used to fall
        # through to 1920x1080 on a 1920x974 display -- every move_mouse then
        # landed a tenth of the screen too high, with nothing said.
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.object(backends, "_xlib_size", return_value=(1920, 974)):
                size = backends._screen_size(
                    _env(session_type=SessionType.XWAYLAND, compositor=Compositor.NONE)
                )
        self.assertEqual(size, (1920, 974))

    def test_xrandr_still_outranks_the_x_root(self):
        with mock.patch("shutil.which", return_value="/usr/bin/xrandr"):
            with mock.patch(
                "subprocess.run",
                return_value=SimpleNamespace(stdout="Screen 0: current 3840 x 2160"),
            ):
                with mock.patch.object(
                    backends, "_xlib_size", return_value=(1920, 974)
                ) as root:
                    size = backends._screen_size(
                        _env(session_type=SessionType.X11, compositor=Compositor.NONE)
                    )
        self.assertEqual(size, (3840, 2160))
        root.assert_not_called()

    def test_the_x_root_is_not_asked_outside_an_x_session(self):
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.object(backends, "_xlib_size") as root:
                size = backends._screen_size(
                    _env(session_type=SessionType.WAYLAND, compositor=Compositor.NONE)
                )
        self.assertEqual(size, backends._FALLBACK_SCREEN_SIZE)
        root.assert_not_called()

    def test_xrandr_output_is_parsed_when_it_works(self):
        with mock.patch("shutil.which", return_value="/usr/bin/xrandr"):
            with mock.patch(
                "subprocess.run",
                return_value=SimpleNamespace(stdout="Screen 0: current 3840 x 2160"),
            ):
                size = backends._screen_size(
                    _env(session_type=SessionType.X11, compositor=Compositor.NONE)
                )
        self.assertEqual(size, (3840, 2160))

    def _which(self, present):
        """A shutil.which stand-in that only knows about `present`."""

        def which(name):
            return f"/usr/bin/{name}" if name == present else None

        return which

    def test_sway_output_is_parsed(self):
        outputs = json.dumps(
            [
                {"rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}},
                {"rect": {"x": 1920, "y": 0, "width": 1280, "height": 1024}},
            ]
        )
        with mock.patch("shutil.which", self._which("swaymsg")):
            with mock.patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=outputs)
            ):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND, compositor=Compositor.WLROOTS
                    )
                )
        self.assertEqual(size, (3200, 1080))

    def test_hyprctl_is_used_when_swaymsg_is_absent(self):
        monitors = json.dumps([{"x": 0, "y": 0, "width": 2560, "height": 1440}])
        with mock.patch("shutil.which", self._which("hyprctl")):
            with mock.patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=monitors)
            ):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND, compositor=Compositor.WLROOTS
                    )
                )
        self.assertEqual(size, (2560, 1440))

    def test_a_scaled_hyprland_monitor_is_measured_in_logical_units(self):
        # Hyprland answers `x`/`y` in the logical layout and
        # `width`/`height` as the physical mode, and this leg read both
        # straight through until 2026-12-14. The uinput device below
        # declares absolute axes over whatever comes back, so a 200% output
        # had its axes declared for 2560x1440 of a 1280x720 layout and every
        # commanded position landed at half of where it was aimed -- the
        # same failure the niri leg of this function was added to fix. Only
        # Hyprland's own box runs at scale 1, which is why it never showed.
        monitors = json.dumps(
            [{"x": 0, "y": 0, "width": 2560, "height": 1440, "scale": 2}]
        )
        with mock.patch("shutil.which", self._which("hyprctl")):
            with mock.patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=monitors)
            ):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND, compositor=Compositor.WLROOTS
                    )
                )
        self.assertEqual(size, (1280, 720))

    def test_a_turned_hyprland_monitor_is_swapped_before_dividing(self):
        # The same swap `HyprlandBackend.screens()` measured on a real
        # turned output, applied here through the shared helpers rather
        # than repeated -- a second copy is how the two answers drift.
        monitors = json.dumps(
            [
                {
                    "x": 0,
                    "y": 0,
                    "width": 1920,
                    "height": 1080,
                    "scale": 1.5,
                    "transform": 1,
                }
            ]
        )
        with mock.patch("shutil.which", self._which("hyprctl")):
            with mock.patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=monitors)
            ):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND, compositor=Compositor.WLROOTS
                    )
                )
        self.assertEqual(size, (720, 1280))

    def test_a_disabled_sway_output_does_not_enlarge_the_envelope(self):
        # Measured on a headless session: `swaymsg output <name> disable`
        # leaves the output reported with `active: false` and a zero rect.
        # Harmless to a max() of positives, but the filter is what keeps
        # this leg and SwayBackend reading the same set of outputs.
        outputs = json.dumps(
            [
                {
                    "active": True,
                    "rect": {"x": 0, "y": 0, "width": 1280, "height": 720},
                },
                {
                    "active": False,
                    "scale": None,
                    "rect": {"x": 0, "y": 0, "width": 0, "height": 0},
                },
            ]
        )
        with mock.patch("shutil.which", self._which("swaymsg")):
            with mock.patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=outputs)
            ):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND, compositor=Compositor.WLROOTS
                    )
                )
        self.assertEqual(size, (1280, 720))

    def test_niri_is_asked_over_its_own_ipc(self):
        # The gap found live on KaOS 2026-11-04: niri ships neither swaymsg
        # nor hyprctl, so the wlroots branch answered nothing and the uinput
        # device was declared for 1920x1080 on a 1280x800 output -- every
        # click landed at two thirds of the way to its target. The socket is
        # the signature, as in `for_compositor`; no CLI needs to be on PATH.
        transport = mock.Mock()
        transport.outputs.return_value = {
            "Virtual-1": {
                "name": "Virtual-1",
                "logical": {"x": 0, "y": 0, "width": 1280, "height": 800, "scale": 1.0},
            },
            "Virtual-2": {"name": "Virtual-2", "logical": None},
        }
        with mock.patch.dict(
            "os.environ", {"NIRI_SOCKET": "/run/user/1000/niri.wayland-1.834.sock"}
        ):
            with mock.patch("pyguitest.ipc.connect_niri", return_value=transport):
                with mock.patch("shutil.which", return_value=None):
                    size = backends._screen_size(
                        _env(
                            session_type=SessionType.WAYLAND,
                            compositor=Compositor.WLROOTS,
                        )
                    )
        self.assertEqual(size, (1280, 800))
        transport.close.assert_called_once()

    def test_niri_outputs_are_laid_out_like_sway_ones(self):
        transport = mock.Mock()
        transport.outputs.return_value = {
            "DP-1": {"logical": {"x": 0, "y": 0, "width": 2560, "height": 1440}},
            "HDMI-A-1": {
                "logical": {"x": 2560, "y": 200, "width": 1920, "height": 1080}
            },
        }
        with mock.patch.dict("os.environ", {"NIRI_SOCKET": "/run/user/1000/niri.sock"}):
            with mock.patch("pyguitest.ipc.connect_niri", return_value=transport):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND,
                        compositor=Compositor.WLROOTS,
                    )
                )
        self.assertEqual(size, (4480, 1440))

    def test_niri_refusing_falls_back_rather_than_raising(self):
        transport = mock.Mock()
        transport.outputs.side_effect = OSError("niri refused the request")
        with mock.patch.dict("os.environ", {"NIRI_SOCKET": "/run/user/1000/niri.sock"}):
            with mock.patch("pyguitest.ipc.connect_niri", return_value=transport):
                with mock.patch("shutil.which", return_value=None):
                    size = backends._screen_size(
                        _env(
                            session_type=SessionType.WAYLAND,
                            compositor=Compositor.WLROOTS,
                        )
                    )
        self.assertEqual(size, backends._FALLBACK_SCREEN_SIZE)
        transport.close.assert_called_once()

    def test_mutter_display_config_is_asked_on_gnome(self):
        # The gap this whole method exists to close: a default GNOME
        # Wayland session matched none of the old branches and silently
        # took the fallback constant.
        with mock.patch(
            "pyguitest.backends.displayconfig.layout_size", return_value=(3840, 2160)
        ):
            size = backends._screen_size(
                _env(session_type=SessionType.WAYLAND, compositor=Compositor.MUTTER)
            )
        self.assertEqual(size, (3840, 2160))

    def test_mutter_answering_nothing_falls_back(self):
        with mock.patch(
            "pyguitest.backends.displayconfig.layout_size", return_value=None
        ):
            with mock.patch("shutil.which", return_value=None):
                size = backends._screen_size(
                    _env(session_type=SessionType.WAYLAND, compositor=Compositor.MUTTER)
                )
        self.assertEqual(size, backends._FALLBACK_SCREEN_SIZE)

    def test_kscreen_layout_comes_from_the_json_reader(self):
        # `_kscreen_size` delegates to KScreenBackend's `--json` reader --
        # pos, size, scale, the arithmetic `screens()`/`desktop_region()`
        # already rest on -- rather than regex-scraping the colour-coded
        # human listing, which a wording change broke silently (finditer
        # matched nothing and the 1920x1080 constant came back with zero
        # diagnostics, masked by the JSON reader still answering screens()
        # on the same box). A disabled output contributes nothing; the
        # scaled one is divided into logical units.
        report = json.dumps(
            {
                "outputs": [
                    {
                        "enabled": True,
                        "size": {"width": 1920, "height": 1080},
                        "scale": 1.0,
                        "pos": {"x": 0, "y": 0},
                    },
                    {
                        "enabled": True,
                        "size": {"width": 2560, "height": 2048},
                        "scale": 2.0,
                        "pos": {"x": 1920, "y": 0},
                    },
                    {"enabled": False},
                ]
            }
        )
        with mock.patch("shutil.which", self._which("kscreen-doctor")):
            with mock.patch(
                "subprocess.run",
                return_value=SimpleNamespace(stdout=report, returncode=0, stderr=""),
            ):
                size = backends._screen_size(
                    _env(session_type=SessionType.WAYLAND, compositor=Compositor.KWIN)
                )
        self.assertEqual(size, (3200, 1080))

    def test_a_wlroots_compositor_with_no_cli_asks_the_protocol(self):
        # river, Wayfire and labwc are classified WLROOTS and ship none of
        # the three CLIs the probe chain knows, so the uinput device was
        # declared for the 1920x1080 constant and every commanded pointer
        # position landed at a scaled-off point. The layout is now read
        # off the protocol itself -- wl_output/xdg_output over the
        # session's own socket -- wherever the per-compositor source has
        # nothing.
        with mock.patch("shutil.which", return_value=None):
            with mock.patch.object(
                backends, "_wayland_size", return_value=(2560, 1440)
            ):
                size = backends._screen_size(
                    _env(
                        session_type=SessionType.WAYLAND,
                        compositor=Compositor.WLROOTS,
                    )
                )
        self.assertEqual(size, (2560, 1440))

    def test_plain_x11_kde_never_asks_kscreen(self):
        # kscreen-doctor still answers on X11 Plasma, in scale-divided
        # logical units -- not the physical X-root space the session's
        # windows and pointer live in. A uinput device declared for that
        # smaller space mis-aims exactly like the niri case, so on a plain
        # X11 session the X sources answer instead. The source itself is
        # mocked to a conflicting, impossible-to-miss answer: hiding the
        # CLI instead would let a regression consult KScreen, get None, and
        # fall through to xrandr's right answer -- the prohibited lookup
        # passing the test that exists to catch it.
        with mock.patch("shutil.which", self._which("xrandr")):
            with (
                mock.patch(
                    "subprocess.run",
                    return_value=SimpleNamespace(
                        stdout="Screen 0: current 1920 x 1080",
                        returncode=0,
                        stderr="",
                    ),
                ),
                mock.patch.object(
                    backends, "_kscreen_size", return_value=(960, 540)
                ) as kscreen,
            ):
                size = backends._screen_size(
                    _env(session_type=SessionType.X11, compositor=Compositor.KWIN)
                )
        self.assertEqual(size, (1920, 1080))
        kscreen.assert_not_called()

    def test_a_compositor_native_answer_is_preferred_over_xrandr(self):
        # Under fractional scaling, GNOME sizes XWayland's X root to its own
        # logical layout, but rounds independently -- xrandr and Mutter's
        # own DisplayConfig can disagree by a pixel. The compositor's own
        # answer must win, or it would rarely be used at all: xrandr nearly
        # always succeeds whenever XWayland is running.
        with mock.patch("shutil.which", return_value="/usr/bin/xrandr"):
            with mock.patch(
                "subprocess.run",
                return_value=SimpleNamespace(stdout="Screen 0: current 1919 x 1079"),
            ):
                with mock.patch(
                    "pyguitest.backends.displayconfig.layout_size",
                    return_value=(1920, 1080),
                ):
                    size = backends._screen_size(
                        _env(
                            session_type=SessionType.XWAYLAND,
                            compositor=Compositor.MUTTER,
                        )
                    )
        self.assertEqual(size, (1920, 1080))

    def test_xrandr_is_the_fallback_when_the_native_source_is_silent(self):
        with mock.patch("shutil.which", return_value="/usr/bin/xrandr"):
            with mock.patch(
                "subprocess.run",
                return_value=SimpleNamespace(stdout="Screen 0: current 1920 x 1080"),
            ):
                with mock.patch(
                    "pyguitest.backends.displayconfig.layout_size", return_value=None
                ):
                    size = backends._screen_size(
                        _env(
                            session_type=SessionType.XWAYLAND,
                            compositor=Compositor.MUTTER,
                        )
                    )
        self.assertEqual(size, (1920, 1080))


class TestXlibSize(unittest.TestCase):
    """`_xlib_size` reads the X root over python-xlib, and says nothing if it cannot."""

    @staticmethod
    def _xlib(display):
        xlib = types.ModuleType("Xlib")
        module = types.ModuleType("Xlib.display")
        module.Display = display
        xlib.display = module
        return mock.patch.dict(sys.modules, {"Xlib": xlib, "Xlib.display": module})

    def test_it_reports_the_root_windows_size_and_closes_the_connection(self):
        closed = []

        class Display:
            def screen(self):
                root = SimpleNamespace(
                    get_geometry=lambda: SimpleNamespace(width=1920, height=974)
                )
                return SimpleNamespace(root=root)

            def close(self):
                closed.append(True)

        with self._xlib(Display):
            self.assertEqual(backends._xlib_size(), (1920, 974))
        self.assertEqual(closed, [True])

    def test_no_reachable_display_is_none_not_an_error(self):
        def refuse():
            raise OSError("cannot connect to X server")

        with self._xlib(refuse):
            self.assertIsNone(backends._xlib_size())

    def test_a_connection_that_fails_after_opening_is_still_closed(self):
        closed = []

        class Display:
            def screen(self):
                raise RuntimeError("gone")

            def close(self):
                closed.append(True)

        with self._xlib(Display):
            self.assertIsNone(backends._xlib_size())
        self.assertEqual(closed, [True])

    def test_python_xlib_not_installed_is_none(self):
        with mock.patch.dict(sys.modules, {"Xlib": None, "Xlib.display": None}):
            self.assertIsNone(backends._xlib_size())


class TestNumericValue(unittest.TestCase):
    """`base.numeric_value` -- the one rule all three `Element.value` reads share.

    It exists because each backend used to decide for itself what counted as
    a number, and they came to disagree: the bool exclusion was written into
    `atspi` and `macos` but not `uia`. Tested here rather than three times
    over, which is the point of having moved it.
    """

    def test_a_number_becomes_a_float(self):
        """Whatever the toolkit sent, the annotation says float."""
        self.assertEqual(numeric_value(0.4), 0.4)
        self.assertEqual(numeric_value(7), 7.0)
        self.assertIsInstance(numeric_value(7), float)
        self.assertEqual(numeric_value(-1.0), -1.0)
        self.assertEqual(numeric_value(0), 0.0)

    def test_nothing_becomes_none(self):
        """The absent case, which every backend can produce."""
        self.assertIsNone(numeric_value(None))

    def test_a_bool_is_not_a_number(self):
        """`True` must not widen to 1.0 and read as a slider at full travel.

        dogtail answers `False` for any control with no Value interface, so
        without this the whole Linux desktop reported a position.
        """
        self.assertIsNone(numeric_value(False))
        self.assertIsNone(numeric_value(True))

    def test_a_string_is_not_a_number(self):
        """A toolkit putting text there is answering `text`'s question."""
        self.assertIsNone(numeric_value("Ada"))
        self.assertIsNone(numeric_value(""))
        self.assertIsNone(numeric_value("0.4"))

    def test_something_unparseable_is_none_rather_than_an_error(self):
        """Reading a property must not be the thing that raises."""
        self.assertIsNone(numeric_value(object()))
        self.assertIsNone(numeric_value([1, 2]))

    def test_a_non_finite_number_is_passed_through_as_a_float(self):
        """Deliberately not filtered: a toolkit reporting inf is reporting it.

        `check_region` rejects non-finite input because it has to produce
        pixels; this only has to report what a control published, and
        inventing None for it would hide a real answer.
        """
        self.assertEqual(numeric_value(float("inf")), float("inf"))
        self.assertTrue(math.isnan(numeric_value(float("nan"))))


if __name__ == "__main__":
    unittest.main()
