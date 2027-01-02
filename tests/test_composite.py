"""One session made of several backends, and the routing between them.

Which member serves a capability two of them could, which one keeps a window
handle it minted, and what capture does when the pieces providing it are two
different members.
"""

import inspect
import os
import re
import tempfile
import unittest
import warnings
from unittest import mock

from pyguitest import backends, tools
from pyguitest.backends import capture as capture_module
from pyguitest.backends.base import GUIBackend, Screen, Window
from pyguitest.backends.capture import ToolCaptureBackend
from pyguitest.backends.composite import (
    _WINDOW_ARGUMENT,
    CaptureFallbackWarning,
    CompositeBackend,
)
from pyguitest.capabilities import Capability, CapabilitySet
from pyguitest.errors import (
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PyGUITestError,
)
from pyguitest.png import write_rgb

SHOT = os.path.join(tempfile.gettempdir(), "pyguitest-composite-shot.png")
"""Where the stub tools in this file actually write.

Under the platform's own temp directory rather than a literal `/tmp`: the
fake runner really does open it."""


class Fake(GUIBackend):
    def __init__(self, name, caps, marker=None):
        self._name = name
        self._caps = CapabilitySet(caps)
        self.marker = marker
        self.closed = False

    name = property(lambda self: self._name)
    capabilities = property(lambda self: self._caps)

    def windows(self):
        return [self.marker]

    def geometry(self, window):
        return self.marker

    def type_text(self, text):
        return (self.marker, text)

    def locate(self, haystack, template, **kwargs):
        return (self.marker, haystack, template)

    def get_clipboard(self):
        return self.marker

    def set_clipboard(self, text):
        self.set_clipboard_calls = text

    def wait_for_pointer_activation(self, timeout):
        return (self.marker, timeout)

    def close(self):
        self.closed = True


class TestComposite(unittest.TestCase):
    def setUp(self):
        self.elements = Fake(
            "atspi",
            {
                Capability.ELEMENT_TREE,
                Capability.WINDOW_LIST,
                Capability.WINDOW_GEOMETRY,
            },
            marker="atspi",
        )
        self.input = Fake("input:wdotool", {Capability.TEXT_ENTRY}, marker="tool")
        self.composite = CompositeBackend([self.elements, self.input])

    def test_capabilities_are_the_union(self):
        self.assertIn(Capability.ELEMENT_TREE, self.composite.capabilities)
        self.assertIn(Capability.TEXT_ENTRY, self.composite.capabilities)
        self.assertEqual(len(self.composite.capabilities), 4)

    def test_calls_route_to_the_providing_member(self):
        self.assertEqual(self.composite.windows(), ["atspi"])
        self.assertEqual(self.composite.type_text("x"), ("tool", "x"))

    def test_locate_routes_to_the_providing_member(self):
        imagesearch = Fake(
            "imagesearch:compare", {Capability.IMAGE_LOCATE}, marker="compare"
        )
        composite = CompositeBackend([self.elements, self.input, imagesearch])
        self.assertEqual(
            composite.locate("a.png", "b.png"), ("compare", "a.png", "b.png")
        )

    def test_clipboard_routes_to_the_providing_member(self):
        clipboard = Fake("clipboard:wl-copy", {Capability.CLIPBOARD}, marker="wl-copy")
        composite = CompositeBackend([self.elements, self.input, clipboard])
        self.assertEqual(composite.get_clipboard(), "wl-copy")
        composite.set_clipboard("hello")
        self.assertEqual(clipboard.set_clipboard_calls, "hello")

    def test_wait_for_pointer_activation_routes_to_the_providing_member(self):
        # Regression guard for the composite-dispatch invariant: a new
        # capability with no _DISPATCH entry is unreachable through a
        # composite while supports() still says yes.
        inputcapture = Fake(
            "inputcapture", {Capability.INPUT_CAPTURE}, marker="inputcapture"
        )
        composite = CompositeBackend([self.elements, self.input, inputcapture])
        self.assertIn(Capability.INPUT_CAPTURE, composite.capabilities)
        self.assertEqual(
            composite.wait_for_pointer_activation(timeout=5.0), ("inputcapture", 5.0)
        )

    def test_registration_order_decides_a_contested_capability(self):
        # A compositor IPC backend registered first should win WINDOW_GEOMETRY
        # from AT-SPI, whose coordinates are unreliable under Wayland.
        ipc = Fake("swaymsg", {Capability.WINDOW_GEOMETRY}, marker="ipc")
        first = CompositeBackend([ipc, self.elements])
        self.assertEqual(first.geometry(None), "ipc")
        second = CompositeBackend([self.elements, ipc])
        self.assertEqual(second.geometry(None), "atspi")

    def test_unprovided_capability_raises_with_the_capability_named(self):
        with self.assertRaises(CapabilityUnsupported) as ctx:
            self.composite.capture()
        self.assertIs(ctx.exception.capability, Capability.SCREEN_CAPTURE)

    def test_unprovided_image_locate_raises_with_the_capability_named(self):
        with self.assertRaises(CapabilityUnsupported) as ctx:
            self.composite.locate("haystack.png", "template.png")
        self.assertIs(ctx.exception.capability, Capability.IMAGE_LOCATE)

    def test_unknown_attribute_is_an_attribute_error(self):
        with self.assertRaises(AttributeError):
            self.composite.no_such_method

    def test_close_propagates_to_every_member(self):
        self.composite.close()
        self.assertTrue(self.elements.closed)
        self.assertTrue(self.input.closed)

    def test_providers_map_is_diagnostic(self):
        providers = self.composite.providers()
        self.assertEqual(providers["TEXT_ENTRY"], "input:wdotool")
        self.assertEqual(providers["WINDOW_LIST"], "atspi")
        self.assertNotIn("SCREEN_CAPTURE", providers)

    def test_empty_composite_is_rejected(self):
        with self.assertRaises(ValueError):
            CompositeBackend([])

    def test_a_member_declaring_but_not_implementing_a_method_raises_typed(self):
        # window_events has no GUIBackend override on Fake -- a member that
        # declares the capability without implementing the method used to
        # surface as a bare AttributeError (back when window_events was not
        # itself a GUIBackend method) instead of the typed
        # CapabilityUnsupported every other unsupported operation raises.
        claims_but_lacks = Fake("half-sway", {Capability.WINDOW_EVENTS}, marker="half")
        composite = CompositeBackend([claims_but_lacks])
        with self.assertRaises(CapabilityUnsupported) as ctx:
            composite.window_events()
        self.assertIs(ctx.exception.capability, Capability.WINDOW_EVENTS)

    def test_declaring_a_capability_whose_method_is_only_the_stub_also_raises_typed(
        self,
    ):
        # The same failure shape, but for a method window_events/
        # wait_for_window/find_element don't have to themselves: every
        # method dispatched here is *also* a real GUIBackend method with a
        # raising default body, so hasattr() alone can't tell "overridden"
        # from "just inherited the stub" -- Fake declares SCREEN_CAPTURE
        # without overriding capture(), which is exactly that case.
        claims_but_lacks = Fake("half-tool", {Capability.SCREEN_CAPTURE}, marker="half")
        composite = CompositeBackend([claims_but_lacks])
        with self.assertRaises(CapabilityUnsupported) as ctx:
            composite.capture()
        self.assertIs(ctx.exception.capability, Capability.SCREEN_CAPTURE)

    def test_desktop_region_answers_the_inherited_none_rather_than_raising(self):
        # desktop_region is the one dispatched operation whose GUIBackend
        # body is a real, documented answer -- None, "the capture starts at
        # screen (0, 0) at one pixel per unit" -- not a raising stub. A
        # member declaring SCREEN_INFO without overriding it (every Linux
        # backend) answers None used bare, so the composite must not be the
        # one shape that raises CapabilityUnsupported instead.
        screens = Fake("x11", {Capability.SCREEN_INFO}, marker="x11")
        composite = CompositeBackend([screens, self.input])
        self.assertIsNone(composite.desktop_region())

    def test_desktop_region_is_none_with_no_screen_info_member_too(self):
        # Parity with a bare backend again: GUIBackend.desktop_region never
        # requires SCREEN_INFO, so even a member that lacks the capability
        # answers None -- a composite of such members must do the same.
        self.assertIsNone(self.composite.desktop_region())

    def test_desktop_region_still_routes_to_a_member_that_overrides_it(self):
        # The documented default must not shadow a real answer: a member
        # that genuinely knows the desktop rectangle (Windows' virtual
        # desktop, macOS' main display in points) is still the provider.
        class VirtualDesktop(Fake):
            def desktop_region(self):
                return (-1920, 0, 3840, 1080)

        screens = VirtualDesktop("win", {Capability.SCREEN_INFO}, marker="win")
        composite = CompositeBackend([screens, self.input])
        self.assertEqual(composite.desktop_region(), (-1920, 0, 3840, 1080))

    def test_close_continues_past_a_member_that_fails_to_close(self):
        # One member failing to close -- its process already gone, its
        # socket torn down -- must not leak every later member's resources,
        # an open /dev/uinput device among them in the real case.
        class Explosive(Fake):
            def close(self):
                raise RuntimeError("already torn down")

        failing = Explosive("ipc", {Capability.WINDOW_EVENTS}, marker="ipc")
        composite = CompositeBackend([failing, self.elements, self.input])
        composite.close()
        self.assertTrue(self.elements.closed)
        self.assertTrue(self.input.closed)

    def test_capture_region_unsupported_tries_the_next_member_without_caching(self):
        # The third capture outcome, distinct from a cached mechanism failure
        # and a propagated malformed-region ValueError: a valid, on-screen
        # region one member cannot serve (a per-output backend cannot crop
        # across two outputs) but another can (a whole-desktop capturer shoots
        # everything and crops). The composite falls through to the next
        # member and does NOT blacklist the one that declined -- it is still
        # fine for every region it can serve.
        from pyguitest.errors import CaptureRegionUnsupported

        spanning = (100, 100, 50, 50)

        class PerOutput(Fake):
            def capture(self, window=None, path=None, region=None):
                if region == spanning:
                    raise CaptureRegionUnsupported("spans two outputs")
                return "per-output"

        class WholeDesktop(Fake):
            def capture(self, window=None, path=None, region=None):
                return "whole-desktop"

        first = PerOutput("per-output", {Capability.SCREEN_CAPTURE}, marker="po")
        second = WholeDesktop("whole-desktop", {Capability.SCREEN_CAPTURE}, marker="wd")
        composite = CompositeBackend([first, second])
        # The spanning region is served by the whole-desktop member.
        self.assertEqual(composite.capture(region=spanning), "whole-desktop")
        # The first member was not blacklisted: a region it can serve still
        # reaches it, ahead of the whole-desktop member in precedence.
        self.assertEqual(composite.capture(region=(10, 10, 20, 20)), "per-output")


class FakeUinput(GUIBackend):
    """A KEY_EVENT provider with evdev-style names, standing in for uinput."""

    name = "uinput"
    capabilities = property(lambda self: CapabilitySet({Capability.KEY_EVENT}))
    MODIFIER_KEYS = {"^": "LEFTCTRL"}
    KEY_ALIASES = {"BAC": "BACKSPACE"}

    def resolve_char_key(self, char):
        return (char.upper(), False)

    def press_key(self, key):
        pass

    def release_key(self, key):
        pass


class TestKeyNamingRoutesToTheKeyEventProvider(unittest.TestCase):
    """send_keys()'s key-name tables route through the KEY_EVENT provider.

    send_keys() reads MODIFIER_KEYS/KEY_ALIASES/resolve_char_key straight
    off self.backend, then hands the names it builds to press_key/
    release_key -- which dispatch to whichever member provides KEY_EVENT.
    Left unrouted, a composite would build names in its own inherited
    X11-keysym vocabulary while pressing them against a member that speaks
    a different one, e.g. send_keys("^(a)") pressing "Control_L" against a
    backend that only knows "LEFTCTRL". Confirmed live on KDE/KWin, where
    uinput was the composite's only KEY_EVENT provider.
    """

    def test_modifier_keys_come_from_the_key_event_provider(self):
        composite = CompositeBackend(
            [Fake("atspi", {Capability.ELEMENT_TREE}), FakeUinput()]
        )
        self.assertEqual(composite.MODIFIER_KEYS, {"^": "LEFTCTRL"})

    def test_key_aliases_come_from_the_key_event_provider(self):
        composite = CompositeBackend(
            [Fake("atspi", {Capability.ELEMENT_TREE}), FakeUinput()]
        )
        self.assertEqual(composite.KEY_ALIASES, {"BAC": "BACKSPACE"})

    def test_resolve_char_key_comes_from_the_key_event_provider(self):
        composite = CompositeBackend(
            [Fake("atspi", {Capability.ELEMENT_TREE}), FakeUinput()]
        )
        self.assertEqual(composite.resolve_char_key("a"), ("A", False))

    def test_no_key_event_provider_falls_back_to_the_base_defaults(self):
        composite = CompositeBackend([Fake("atspi", {Capability.ELEMENT_TREE})])
        self.assertEqual(composite.MODIFIER_KEYS, GUIBackend.MODIFIER_KEYS)
        self.assertEqual(composite.KEY_ALIASES, GUIBackend.KEY_ALIASES)
        self.assertEqual(composite.resolve_char_key("a"), ("a", False))


class FakeBatchingKeys(GUIBackend):
    """A KEY_EVENT member that queues holds, standing in for wtype."""

    name = "input:wtype"
    capabilities = property(
        lambda self: CapabilitySet({Capability.KEY_EVENT, Capability.TEXT_ENTRY})
    )

    def __init__(self):
        self.held: list = []

    @property
    def undelivered_held_keys(self):
        return tuple(self.held)

    def press_key(self, key):
        self.held.append(key)

    def release_key(self, key):
        self.held.remove(key)

    def type_text(self, text, delay=0.0, allow_keymap_unsafe=True):
        pass


class FakePointer(GUIBackend):
    """The pointer member a typing-only transport leaves the gap for."""

    name = "input:uinput"
    capabilities = property(
        lambda self: CapabilitySet(
            {
                Capability.POINTER_MOVE,
                Capability.POINTER_BUTTON,
                Capability.POINTER_SCROLL,
            }
        )
    )

    def __init__(self):
        self.moves: list = []

    def move_mouse(self, x, y, screen=0):
        self.moves.append((x, y))

    def press_button(self, button):
        self.moves.append(("press", button))

    def release_button(self, button):
        self.moves.append(("release", button))

    def scroll(self, dx=0, dy=0):
        self.moves.append(("scroll", dx, dy))


class TestInjectionRefusedWhileAnotherMemberHoldsKeys(unittest.TestCase):
    """The cross-member half of wtype's undelivered-holds hazard.

    The in-member half (type_text while wtype holds a key) is the member's
    own refusal; only the composite can see the other shape: wtype serves
    the keys, uinput or ydotool the pointer, and press_key("Control_L") ->
    click() -> release_key -- the exact pattern Session.press_key's
    docstring recommends press_key for -- clicked with nothing held, then
    fired a no-op Ctrl press/release afterwards. A ctrl-click multi-select
    recorded on X11 replayed as single-select with nothing raised.
    """

    def _composite(self):
        self.keys = FakeBatchingKeys()
        self.pointer = FakePointer()
        return CompositeBackend([self.keys, self.pointer])

    def test_a_pointer_action_while_a_hold_is_queued_is_refused(self):
        composite = self._composite()
        composite.press_key("Control_L")
        for call in (
            lambda: composite.move_mouse(5, 6),
            lambda: composite.press_button(1),
            lambda: composite.scroll(dy=1),
        ):
            with self.assertRaises(PyGUITestError) as caught:
                call()
            self.assertIn("Control_L", str(caught.exception))
        self.assertEqual(self.pointer.moves, [])

    def test_a_button_release_is_delivered_and_still_reported(self):
        # Refusing it too left the button down, with the caller's own
        # `finally: release_button(1)` unable to let go of it.
        composite = self._composite()
        composite.press_button(1)
        composite.press_key("Control_L")
        with self.assertRaises(PyGUITestError) as caught:
            composite.release_button(1)
        self.assertIn("Control_L", str(caught.exception))
        self.assertEqual(self.pointer.moves, [("press", 1), ("release", 1)])

    def test_the_way_out_it_names_is_a_backend_that_exists(self):
        # It named "uinput", a transport's name and not a registered one.
        composite = self._composite()
        composite.press_key("Control_L")
        for call in (
            lambda: composite.press_button(1),
            lambda: composite.release_button(1),
        ):
            with self.assertRaises(PyGUITestError) as caught:
                call()
            named = re.findall(r'connect\(backend="(\w+)"\)', str(caught.exception))
            self.assertEqual(len(named), 1)
            self.assertIn(named[0], backends.available())

    def test_a_release_past_a_hold_still_refuses_an_unimplemented_provider(self):
        # The deliver-before-reporting path skipped `_check_implemented`, so
        # a provider that declares POINTER_BUTTON but inherits the stub --
        # refused with typed CapabilityUnsupported on every other path --
        # leaked a bare NotImplementedError exactly when a hold was queued,
        # past callers holding `except CapabilityUnsupported`.
        keys = FakeBatchingKeys()
        composite = CompositeBackend([keys, Fake("ptr", {Capability.POINTER_BUTTON})])
        composite.press_key("Control_L")
        with self.assertRaises(CapabilityUnsupported):
            composite.release_button(1)

    def test_the_refusal_lifts_once_the_hold_is_released(self):
        composite = self._composite()
        composite.press_key("Control_L")
        composite.release_key("Control_L")
        composite.move_mouse(5, 6)
        self.assertEqual(self.pointer.moves, [(5, 6)])

    def test_press_and_release_themselves_still_route_to_the_holder(self):
        # The chord itself must keep working: send_keys drives press/tap/
        # release against the KEY_EVENT provider, which IS the holder.
        composite = self._composite()
        composite.press_key("Control_L")
        composite.press_key("a")
        composite.release_key("a")
        composite.release_key("Control_L")
        self.assertEqual(self.keys.held, [])

    def test_type_text_routed_to_the_holder_uses_its_own_refusal(self):
        # TEXT_ENTRY's provider is the holder here, so the composite's guard
        # skips it and the member's own (fake, permissive) type_text runs --
        # the real wtype adapter raises for itself, which test_input pins.
        composite = self._composite()
        composite.press_key("Control_L")
        composite.type_text("a")  # the member's own policy, not the guard's

    def test_a_backend_without_the_property_is_treated_as_delivering(self):
        # Fake declares KEY_EVENT without undelivered_held_keys overridden:
        # the base-class default is (), so nothing is refused.
        composite = CompositeBackend(
            [Fake("keys", {Capability.KEY_EVENT}), FakePointer()]
        )
        composite.move_mouse(1, 2)


class FakeAsciiOnlyTyping(GUIBackend):
    """A TEXT_ENTRY provider that can only reach ASCII, as raw uinput can."""

    name = "uinput"
    capabilities = property(lambda self: CapabilitySet({Capability.TEXT_ENTRY}))
    keymap_safe = False


class TestKeymapSafetyRoutesToTheTextEntryProvider(unittest.TestCase):
    """`keymap_safe` is read off the member that will do the typing.

    Unrouted, a composite inherits the base class's True and promises text
    the member it routes to cannot produce -- the same shape as the key-name
    tables above, and the reason TEXT_ENTRY alone was not a truthful answer
    to "can this session type my string".
    """

    def test_an_ascii_only_provider_makes_the_composite_unsafe(self):
        composite = CompositeBackend(
            [Fake("atspi", {Capability.ELEMENT_TREE}), FakeAsciiOnlyTyping()]
        )
        self.assertFalse(composite.keymap_safe)
        # And the capability itself is still declared: it can type, and an
        # ASCII-only suite must not start skipping work that does run.
        self.assertIn(Capability.TEXT_ENTRY, composite.capabilities)

    def test_a_keymap_aware_provider_stays_safe(self):
        composite = CompositeBackend(
            [
                Fake("atspi", {Capability.ELEMENT_TREE}),
                Fake("x11", {Capability.TEXT_ENTRY}),
            ]
        )
        self.assertTrue(composite.keymap_safe)

    def test_it_follows_text_entry_not_key_event(self):
        # The two can be served by different members, and this is a question
        # about type_text. FakeUinput provides KEY_EVENT and is keymap-safe by
        # default; the ASCII-only member is the one that will type.
        composite = CompositeBackend([FakeUinput(), FakeAsciiOnlyTyping()])
        self.assertFalse(composite.keymap_safe)

    def test_no_text_entry_provider_falls_back_to_the_base_default(self):
        composite = CompositeBackend([Fake("atspi", {Capability.ELEMENT_TREE})])
        self.assertEqual(composite.keymap_safe, GUIBackend.keymap_safe)


class TestReportReachesTheBackend(unittest.TestCase):
    def test_composite_report_is_reachable_from_a_session(self):
        # Regression: Session.report() called self.capabilities.report()
        # and never consulted the backend, so CompositeBackend's own
        # provider-by-capability breakdown was unreachable from the CLI.
        import pyguitest

        elements = Fake("atspi", {Capability.ELEMENT_TREE}, marker="atspi")
        composite = CompositeBackend([elements])
        session = pyguitest.Session(composite, pyguitest.detect())
        report = session.report()
        self.assertIn("composite of 1 backend(s)", report)
        self.assertIn("atspi", report)

    def test_a_backend_with_no_report_method_is_not_required_to_have_one(self):
        import pyguitest

        plain = Fake("plain", {Capability.ELEMENT_TREE}, marker="x")
        session = pyguitest.Session(plain, pyguitest.detect())
        session.report()  # must not raise


class TestCaptureJoinsTwoMembers(unittest.TestCase):
    """capture(window=...) is the one operation needing two members.

    The regression this pins: `capture` used to be dispatched like every
    other operation, to the single SCREEN_CAPTURE provider -- which then
    refused a window, because a screenshot tool cannot resolve a Window to
    a rectangle. So per-window capture was unavailable on every session,
    including the ones that had both halves installed and only needed them
    introduced to each other.
    """

    class Geometry(GUIBackend):
        """Knows where windows are, and nothing about pixels."""

        name = "geometry"
        capabilities = CapabilitySet(
            {Capability.WINDOW_GEOMETRY, Capability.WINDOW_LIST}
        )

        def geometry(self, window):
            return (10, 20, 300, 200)

    class Pixels(GUIBackend):
        """Knows how to shoot the screen, and nothing about windows."""

        name = "pixels"
        capabilities = CapabilitySet({Capability.SCREEN_CAPTURE})

        def __init__(self):
            self.calls = []

        def capture(self, window=None, path=None, region=None):
            self.calls.append({"window": window, "path": path, "region": region})
            return path or "/tmp/whole.png"

    class Native(GUIBackend):
        """Captures a window directly, the way X11 can."""

        name = "native"
        capabilities = CapabilitySet(
            {Capability.SCREEN_CAPTURE, Capability.WINDOW_CAPTURE}
        )

        def __init__(self):
            self.calls = []

        def capture(self, window=None, path=None, region=None):
            self.calls.append({"window": window, "path": path, "region": region})
            return "/tmp/native.png"

    def test_a_window_is_resolved_to_a_region_by_the_geometry_member(self):
        pixels = self.Pixels()
        composite = CompositeBackend([self.Geometry(), pixels])
        composite.capture(window="w", path="/tmp/out.png")
        self.assertEqual(
            pixels.calls,
            [{"window": None, "path": "/tmp/out.png", "region": (10, 20, 300, 200)}],
        )

    def test_a_native_window_capturer_wins_over_geometry_plus_crop(self):
        # X11 can read the window's own drawable, so nothing stacked on top
        # of it lands in the image. That is a better screenshot than the
        # cropped one, so it is preferred whenever a member offers it.
        pixels = self.Pixels()
        native = self.Native()
        composite = CompositeBackend([self.Geometry(), native, pixels])
        self.assertEqual(composite.capture(window="w"), "/tmp/native.png")
        self.assertEqual(native.calls, [{"window": "w", "path": None, "region": None}])
        self.assertEqual(pixels.calls, [])

    def test_no_window_still_routes_straight_to_the_capture_member(self):
        pixels = self.Pixels()
        composite = CompositeBackend([self.Geometry(), pixels])
        composite.capture(region=(0, 0, 5, 5))
        self.assertEqual(
            pixels.calls,
            [{"window": None, "path": None, "region": (0, 0, 5, 5)}],
        )

    def test_window_and_region_together_are_refused(self):
        composite = CompositeBackend([self.Geometry(), self.Pixels()])
        with self.assertRaises(ValueError):
            composite.capture(window="w", region=(0, 0, 5, 5))

    def test_capture_with_no_pixel_source_names_the_missing_capability(self):
        composite = CompositeBackend([self.Geometry()])
        with self.assertRaises(CapabilityUnsupported) as caught:
            composite.capture()
        self.assertIn("SCREEN_CAPTURE", str(caught.exception))

    def test_a_window_with_no_geometry_source_says_which_half_is_missing(self):
        # The generic "no member provides it" would be actively misleading
        # here: a capture member *is* present, and the message has to point
        # at the half that is not.
        pixels = self.Pixels()
        composite = CompositeBackend([pixels])
        with self.assertRaises(CapabilityUnsupported) as caught:
            composite.capture(window="w")
        message = str(caught.exception)
        self.assertIn("WINDOW_GEOMETRY", message)
        self.assertIn("pixels", message)
        self.assertEqual(pixels.calls, [])

    def test_a_member_declaring_capture_without_implementing_it_raises_typed(self):
        class Liar(GUIBackend):
            name = "liar"
            capabilities = CapabilitySet({Capability.SCREEN_CAPTURE})

        composite = CompositeBackend([Liar()])
        with self.assertRaises(CapabilityUnsupported):
            composite.capture()


class TestWindowHandlesStayWithTheirOwnBackend(unittest.TestCase):
    """A Window from one member must never be handed to another.

    The live failure this pins, found on GNOME 50 the first time capture ran
    against a real desktop: the composite listed windows through the GNOME
    Shell extension, whose handle is a stable_sequence integer, then handed
    that Window to X11Backend because X11 is the member declaring
    WINDOW_CAPTURE. X11 expects an Xlib drawable, so it died with
    "'int' object has no attribute 'get_geometry'" -- reported, worse, as
    WindowNotFound, which reads like the window had closed.

    Window.handle is documented backend-private; this is the composite
    honouring that.
    """

    class Shell(GUIBackend):
        """Lists windows, knows their geometry; handles are integers."""

        name = "shell"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_GEOMETRY,
            }
        )

        def __init__(self):
            self.geometry_calls = []

        def windows(self):
            return [Window(handle=42, backend=self, title="Editor")]

        def geometry(self, window):
            self.geometry_calls.append(window)
            if not isinstance(getattr(window, "handle", window), int):
                raise AssertionError("got a handle from another backend")
            return (10, 20, 300, 200)

    class Xorg(GUIBackend):
        """Captures natively; handles must be Xlib drawable objects."""

        name = "x11"
        capabilities = CapabilitySet(
            {Capability.SCREEN_CAPTURE, Capability.WINDOW_CAPTURE}
        )

        def __init__(self):
            self.calls = []

        def windows(self):
            return [Window(handle=object(), backend=self, title="Editor")]

        def capture(self, window=None, path=None, region=None):
            if window is not None and isinstance(getattr(window, "handle", None), int):
                # Exactly what the real X11Backend did: treat the foreign
                # integer as a drawable and blow up on attribute access.
                raise AssertionError("got a handle from another backend")
            self.calls.append({"window": window, "region": region})
            return "/tmp/out.png"

    def setUp(self):
        self.shell = self.Shell()
        self.x11 = self.Xorg()
        self.composite = CompositeBackend([self.shell, self.x11])

    def test_a_foreign_window_takes_the_geometry_route_instead(self):
        window = self.composite.windows()[0]
        self.assertIs(window.backend, self.shell)
        self.composite.capture(window=window, path="/tmp/out.png")
        # Resolved by its own backend, captured as a region.
        self.assertEqual(self.shell.geometry_calls, [window])
        self.assertEqual(self.x11.calls[0]["region"], (10, 20, 300, 200))
        self.assertIsNone(self.x11.calls[0]["window"])

    def test_a_window_the_native_member_issued_still_takes_the_fast_path(self):
        # The optimisation must not be lost fixing the bug: a window that
        # really is X11's gets X11's own per-window grab.
        window = self.x11.windows()[0]
        self.composite.capture(window=window)
        self.assertIs(self.x11.calls[0]["window"], window)
        self.assertEqual(self.shell.geometry_calls, [])

    def test_a_raw_handle_keeps_the_historic_behaviour(self):
        # Only the caller knows whose namespace a bare handle is from, so
        # it goes to the capability's provider as it always did.
        self.composite.capture(window="raw-handle")
        self.assertEqual(self.x11.calls[0]["window"], "raw-handle")

    def test_geometry_prefers_the_owning_member_over_the_provider(self):
        # Same hazard in the other route: if the WINDOW_GEOMETRY provider
        # were a different backend, it would be handed a foreign handle.
        other = self.Shell()
        composite = CompositeBackend([other, self.shell, self.x11])
        window = Window(handle=42, backend=self.shell, title="Editor")
        composite.capture(window=window)
        self.assertEqual(self.shell.geometry_calls, [window])
        self.assertEqual(other.geometry_calls, [], "asked the wrong member")

    class KwinEvents(GUIBackend):
        """Watches windows and nothing else; handles are KWin UUID strings.

        The real shape of `kwinevents`: WINDOW_EVENTS alone, so a window it
        issues through the fast event path carries a handle no other member
        can read, and it cannot re-home one itself either.
        """

        name = "kwinevents"
        capabilities = CapabilitySet({Capability.WINDOW_EVENTS})

        def window_events(self, timeout=None):
            return iter(())

    def test_geometry_rehomes_a_window_its_owner_cannot_measure(self):
        # The owner is a member, so `_owner` finds it -- but it serves no
        # WINDOW_GEOMETRY, so the rectangle has to come from another member,
        # and the UUID string it issued means nothing there. Without the
        # re-home this reached Shell.geometry() with the string and, live,
        # reached X11Backend.geometry() with it: a bare AttributeError out
        # of python-xlib rather than anything this package can catch.
        kwin = self.KwinEvents()
        window = Window(handle="{aee98775-01a0-4f9c}", backend=kwin, title="Editor")
        composite = CompositeBackend([kwin, self.shell, self.x11])
        composite.capture(window=window)
        self.assertIs(composite._owner(window), kwin)
        measured = self.shell.geometry_calls[-1]
        self.assertEqual(measured.handle, 42, "the handle was not re-homed")
        self.assertEqual(self.x11.calls[0]["region"], (10, 20, 300, 200))

    def test_a_window_from_a_backend_outside_the_composite_is_not_trusted(self):
        # A Window built by a backend that is not a member at all: its
        # handle is from nobody's namespace here, so the native path must
        # not claim it.
        stranger = self.Shell()
        window = Window(handle=99, backend=stranger, title="Elsewhere")
        composite = CompositeBackend([self.shell, self.x11])
        composite.capture(window=window)
        # Positively foreign is not the same as "unknown, so probably
        # fine": it must not reach the native grab.
        self.assertIsNone(composite._owner(window))
        self.assertIsNone(self.x11.calls[0]["window"])
        self.assertEqual(self.x11.calls[0]["region"], (10, 20, 300, 200))


class TestCapturePrefersTheIssuingMember(unittest.TestCase):
    """A window a capture-capable member issued is grabbed through that member.

    The COSMIC + XWayland shape: x11 serves the window family, so the window
    is x11-issued, while cosmic is the higher-priority WINDOW_CAPTURE
    provider. The native per-window path used to consult only the top
    provider (`issuer in (None, native)`), so an x11-issued window fell to a
    whole-output crop through cosmic that bakes in whatever occludes it --
    where x11.capture(window=...) reads the window's own drawable
    un-occluded. The same "prefer the issuer" rule the window operations use.
    """

    class Cosmic(GUIBackend):
        """The higher-priority capture provider; whole-output screen grabs."""

        name = "cosmic"
        capabilities = CapabilitySet(
            {Capability.SCREEN_CAPTURE, Capability.WINDOW_CAPTURE}
        )

        def __init__(self):
            self.calls = []

        def capture(self, window=None, path=None, region=None):
            self.calls.append({"window": window, "region": region})
            return "/tmp/cosmic.png"

    class Xorg(GUIBackend):
        """Serves the window family and can grab its own windows natively."""

        name = "x11"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_CAPTURE,
            }
        )

        def __init__(self):
            self.handle = object()
            self.calls = []

        def windows(self):
            return [Window(handle=self.handle, backend=self, title="Editor")]

        def geometry(self, window):
            return (10, 20, 300, 200)

        def capture(self, window=None, path=None, region=None):
            self.calls.append({"window": window, "region": region})
            return "/tmp/x11-window.png"

    def setUp(self):
        self.cosmic = self.Cosmic()
        self.x11 = self.Xorg()
        # cosmic first: registration order makes it the higher-priority
        # WINDOW_CAPTURE provider, while x11 is the sole WINDOW_LIST member
        # so the listed window is x11-issued.
        self.composite = CompositeBackend([self.cosmic, self.x11])

    def test_an_x11_issued_window_is_grabbed_through_x11_not_cosmic(self):
        (window,) = self.composite.windows()
        self.assertIs(window.backend, self.x11)
        self.assertEqual(self.composite.capture(window=window), "/tmp/x11-window.png")
        self.assertEqual(self.x11.calls, [{"window": window, "region": None}])
        # No whole-output crop through cosmic.
        self.assertEqual(self.cosmic.calls, [])

    def test_a_cosmic_issued_window_still_goes_to_cosmic(self):
        # Issuer is the provider: unchanged, native grab through cosmic.
        window = Window(handle=0xFF01, backend=self.cosmic, title="Editor")
        self.composite.capture(window=window)
        self.assertEqual(self.cosmic.calls, [{"window": window, "region": None}])
        self.assertEqual(self.x11.calls, [])

    def test_a_foreign_capturer_is_never_called_even_though_it_could(self):
        # The sharp edge of preferring the issuer: a Window naming a
        # backend that is NOT a member -- even one declaring WINDOW_CAPTURE
        # and implementing capture() -- is positively foreign, and the
        # composite must not become the one place that calls a backend it
        # does not contain. The foreign window takes the geometry-plus-crop
        # route, exactly as it did before the issuer preference existed.
        stranger = self.Xorg()  # capable, but never added to the composite
        window = Window(handle=stranger.handle, backend=stranger, title="Far")

        class Geometry(GUIBackend):
            name = "shell"
            capabilities = CapabilitySet({Capability.WINDOW_GEOMETRY})

            def geometry(self, _window):
                return (1, 2, 30, 40)

        composite = CompositeBackend([self.cosmic, Geometry()])
        composite.capture(window=window)
        self.assertEqual(stranger.calls, [], "called a backend outside the composite")
        # Resolved to a rectangle and cropped out of the screen instead.
        self.assertEqual(
            self.cosmic.calls, [{"window": None, "region": (1, 2, 30, 40)}]
        )


class TestWindowFamilyPrefersAFullServiceMember(unittest.TestCase):
    """A window-listing member must also be able to move what it lists.

    That holds even when it is not the highest-priority member for those
    specific capabilities.

    The live failure this pins, found on Xfce (xfwm4): no compositor-specific
    window backend exists there, so plain priority handed WINDOW_LIST to
    AT-SPI (registered ahead of X11Backend). move_window then received an
    AT-SPI frame reference where X11Backend needed an Xlib window, and
    crashed inside python-xlib's own struct packing -- not a typed error
    this package could catch, the same shape as the capture()/_geometry_of
    bug `test_geometry_rehomes_a_window_its_owner_cannot_measure` pins
    above. (That one needs a non-int handle to detect at all: every double
    in `TestWindowHandlesStayWithTheirOwnBackend` is a `Shell`, so its
    handles are all plain integers and `Shell.geometry`'s own type check
    cannot tell an in-composite handle from a foreign one.)
    """

    class Atspi(GUIBackend):
        """Lists/queries windows on every desktop; cannot place one."""

        name = "atspi"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
            }
        )

        def __init__(self):
            self.calls = []

        def windows(self):
            return [Window(handle="atspi-frame", backend=self, title="Editor")]

        def geometry(self, window):
            self.calls.append(("geometry", window))
            return (0, 0, 100, 100)

        def activate_window(self, window):
            self.calls.append(("activate_window", window))

        def is_window_viewable(self, window):
            self.calls.append(("is_window_viewable", window))
            return True

    class X11(GUIBackend):
        """Lists and controls windows; handles must be its own object."""

        name = "x11"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_PLACEMENT,
                Capability.WINDOW_RESIZE,
            }
        )

        def __init__(self):
            self.calls = []

        def windows(self):
            return [Window(handle=object(), backend=self, title="Editor")]

        def _check(self, window):
            if isinstance(getattr(window, "handle", window), str):
                raise AssertionError("got a handle from another backend")

        def move_window(self, window, x, y):
            self._check(window)
            self.calls.append(("move_window", window, x, y))

        def resize_window(self, window, width, height):
            self._check(window)
            self.calls.append(("resize_window", window, width, height))

        def geometry(self, window):
            self._check(window)
            self.calls.append(("geometry", window))
            return (10, 20, 300, 200)

        def activate_window(self, window):
            self._check(window)
            self.calls.append(("activate_window", window))

        def is_window_viewable(self, window):
            self._check(window)
            self.calls.append(("is_window_viewable", window))
            return True

    def setUp(self):
        # AT-SPI registered first, matching its real higher priority (90
        # vs X11Backend's 40) -- the exact ordering that produced the bug.
        self.atspi = self.Atspi()
        self.x11 = self.X11()
        self.composite = CompositeBackend([self.atspi, self.x11])

    def test_windows_comes_from_the_full_service_member(self):
        (window,) = self.composite.windows()
        self.assertIs(window.backend, self.x11)

    def test_move_window_succeeds_on_the_window_windows_returned(self):
        (window,) = self.composite.windows()
        self.composite.move_window(window, 50, 60)
        self.assertEqual(self.x11.calls, [("move_window", window, 50, 60)])

    def test_resize_window_succeeds_on_the_window_windows_returned(self):
        (window,) = self.composite.windows()
        self.composite.resize_window(window, 700, 500)
        self.assertEqual(self.x11.calls, [("resize_window", window, 700, 500)])

    def test_geometry_activate_and_viewable_stay_on_the_same_member_too(self):
        (window,) = self.composite.windows()
        self.composite.geometry(window)
        self.composite.activate_window(window)
        self.composite.is_window_viewable(window)
        self.assertEqual(self.atspi.calls, [])
        self.assertEqual(
            [call[0] for call in self.x11.calls],
            ["geometry", "activate_window", "is_window_viewable"],
        )

    def test_unrelated_capabilities_are_not_affected(self):
        # The preference is scoped to the four window-family capabilities
        # AT-SPI and a control-capable member both offer -- anything else
        # dispatched through the composite keeps ordinary priority.
        text_tool = Fake("input:wdotool", {Capability.TEXT_ENTRY}, marker="tool")
        composite = CompositeBackend([self.atspi, self.x11, text_tool])
        self.assertEqual(composite.type_text("hi"), ("tool", "hi"))

    def test_falls_back_to_plain_priority_when_no_member_can_place_windows(self):
        # Same shape as the existing registration-order test above, but
        # through _window_family_provider: with nobody offering
        # WINDOW_PLACEMENT at all, the highest-priority WINDOW_LIST member
        # wins exactly as before this fix.
        other_atspi = self.Atspi()
        composite = CompositeBackend([self.atspi, other_atspi])
        (window,) = composite.windows()
        self.assertIs(window.backend, self.atspi)


class TestWindowFamilyDefersToAnAuthoritativeWindowSource(unittest.TestCase):
    """The other direction of the same rule: the placer cannot always see.

    Preferring a member that can place windows is right against AT-SPI,
    which reads frames out of the accessibility tree. It is wrong against a
    compositor's own interface. Measured live on Pop!_OS/cosmic-comp: a real
    COSMIC session sets `DISPLAY` and runs Xwayland, so a script started from
    a terminal there composes `x11` -- which can place windows, so it won
    WINDOW_LIST, and which cannot see a native Wayland client, so

        composite windows()  -> []
        cosmic.windows()     -> ['ComposeProbe']
        x11.windows()        -> []

    Every window lookup on a desktop with windows open on it found nothing,
    and the recorder resolves clicks through this same surface. niri on KaOS
    shows the identical split. What separates the two cases is whether the
    losing member is authoritative about its own desktop's windows -- it
    answers WINDOW_AT_POINT or publishes WINDOW_EVENTS, neither of which
    AT-SPI can do.
    """

    class Compositor(GUIBackend):
        """A compositor's own interface: authoritative, cannot place."""

        name = "cosmic"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_MINIMIZE,
                Capability.WINDOW_AT_POINT,
                Capability.WINDOW_EVENTS,
            }
        )

        def __init__(self):
            self.calls = []

        def windows(self):
            # zcosmic_toplevel_handle_v1 ids have the high bit set.
            return [Window(handle=0xFF000001, backend=self, title="Editor")]

        def geometry(self, window):
            self.calls.append(("geometry", window))
            return (490, 118, 300, 200)

        def activate_window(self, window):
            self.calls.append(("activate_window", window))

        def is_window_viewable(self, window):
            self.calls.append(("is_window_viewable", window))
            return True

    class BlindPlacer(GUIBackend):
        """X11 on a Wayland session: can place, sees no Wayland client."""

        name = "x11"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_PLACEMENT,
                Capability.WINDOW_RESIZE,
                Capability.WINDOW_AT_POINT,
                # x11 fills Window.pid from _NET_WM_PID; cosmic cannot.
                Capability.WINDOW_PID,
            }
        )

        def __init__(self):
            self.calls = []

        def windows(self):
            return []

        def geometry(self, window):
            self.calls.append(("geometry", window))
            raise AssertionError("x11 cannot read a zcosmic toplevel id")

        def activate_window(self, window):
            self.calls.append(("activate_window", window))

        def is_window_viewable(self, window):
            self.calls.append(("is_window_viewable", window))
            return True

        def move_window(self, window, x, y):
            self.calls.append(("move_window", window, x, y))

    def setUp(self):
        # Composition order as a real COSMIC session builds it: the
        # compositor backend first (priority 95), x11 last (40).
        self.cosmic = self.Compositor()
        self.x11 = self.BlindPlacer()
        self.composite = CompositeBackend([self.cosmic, self.x11])

    def test_windows_is_not_empty_on_a_desktop_with_windows_open(self):
        windows = self.composite.windows()
        self.assertEqual([w.title for w in windows], ["Editor"])
        self.assertIs(windows[0].backend, self.cosmic)

    def test_every_family_capability_stays_with_the_authority(self):
        for capability in (
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_ACTIVATE,
        ):
            with self.subTest(capability=capability.name):
                self.assertIs(
                    self.composite._window_family_provider(capability), self.cosmic
                )

    def test_geometry_of_a_listed_window_answers_instead_of_raising(self):
        # The live symptom: "window is gone" for a window that was on screen,
        # because the handle reached the member that did not mint it.
        (window,) = self.composite.windows()
        self.assertEqual(self.composite.geometry(window), (490, 118, 300, 200))
        self.assertEqual(self.x11.calls, [])

    def test_a_lister_with_no_authority_still_loses_to_the_placer(self):
        # Xfce, unchanged: AT-SPI answers neither WINDOW_AT_POINT nor
        # WINDOW_EVENTS, so the placement preference still applies to it.
        # This is the case the deferral must not reopen.
        atspi = Fake(
            "atspi",
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
            },
        )
        composite = CompositeBackend([atspi, self.x11])
        self.assertIs(
            composite._window_family_provider(Capability.WINDOW_LIST), self.x11
        )

    def test_window_at_point_alone_is_authority_enough(self):
        # A wlroots backend with no event stream still knows its own stack.
        listing = Fake(
            "sway-ish",
            {Capability.WINDOW_LIST, Capability.WINDOW_AT_POINT},
        )
        composite = CompositeBackend([listing, self.x11])
        self.assertIs(
            composite._window_family_provider(Capability.WINDOW_LIST), listing
        )

    def test_window_events_alone_is_authority_enough(self):
        listing = Fake(
            "niri-ish",
            {Capability.WINDOW_LIST, Capability.WINDOW_EVENTS},
        )
        composite = CompositeBackend([listing, self.x11])
        self.assertIs(
            composite._window_family_provider(Capability.WINDOW_LIST), listing
        )

    def test_placement_itself_still_reports_the_only_member_that_has_it(self):
        # WINDOW_PLACEMENT is outside `_WINDOW_FAMILY`, so this is unchanged
        # -- and it is the residual gap the fix leaves rather than closes:
        # COSMIC's protocols carry no move/resize request, so placing a
        # window it issued has nowhere to go. Reachable now only because the
        # window list is no longer always empty.
        self.assertIs(
            self.composite._window_family_provider(Capability.WINDOW_PLACEMENT),
            self.x11,
        )

    def test_the_diagnostic_table_names_the_authority(self):
        # `providers()` is what `pyguitest doctor` prints; it read `x11` for
        # WINDOW_LIST on a desktop where x11 could see nothing.
        table = self.composite.providers()
        self.assertEqual(table[Capability.WINDOW_LIST.name], "cosmic")
        self.assertEqual(table[Capability.WINDOW_GEOMETRY.name], "cosmic")
        self.assertEqual(table[Capability.WINDOW_PLACEMENT.name], "x11")

    def test_a_window_the_authority_issued_needs_no_re_homing(self):
        (window,) = self.composite.windows()
        self.assertIs(self.composite._normalize_window(window), window)

    def test_window_pid_is_withheld_when_the_lister_cannot_fill_it(self):
        # The union said yes on x11's strength while every window the caller
        # gets comes from `cosmic`, which publishes no pid -- so
        # `find_windows(pid=...)` filtered on `Window.pid` and silently
        # matched nothing while `supports()` promised otherwise. That is the
        # one failure a capability set exists to prevent.
        self.assertIn(Capability.WINDOW_PID, self.x11.capabilities)
        self.assertNotIn(Capability.WINDOW_PID, self.cosmic.capabilities)
        self.assertNotIn(Capability.WINDOW_PID, self.composite.capabilities)

    def test_the_rest_of_the_union_is_untouched(self):
        # Scoped to what a Window *carries*: a capability naming something a
        # member can do still unions normally, which is the whole point of a
        # composite.
        self.assertIn(Capability.WINDOW_PLACEMENT, self.composite.capabilities)
        self.assertIn(Capability.WINDOW_MINIMIZE, self.composite.capabilities)
        self.assertIn(Capability.WINDOW_EVENTS, self.composite.capabilities)

    def test_window_pid_survives_where_the_lister_does_fill_it(self):
        # The same rule must not strip a capability that is true: on a plain
        # X11 session x11 both lists and fills the pid.
        composite = CompositeBackend([self.x11])
        self.assertIn(Capability.WINDOW_PID, composite.capabilities)

    def test_any_pid_less_lister_withholds_it(self):
        # Not COSMIC's alone, and not new with the authority rule: a lister
        # that covers the whole window family wins the listing without being
        # authoritative, and `x11` composed alongside it lends it nothing.
        lister = Fake(
            "pidless",
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_PLACEMENT,
                Capability.WINDOW_AT_POINT,
            },
        )
        composite = CompositeBackend([lister, self.x11])
        self.assertIs(composite._window_family_provider(Capability.WINDOW_LIST), lister)
        self.assertNotIn(Capability.WINDOW_PID, composite.capabilities)


class TestWindowOperationsFollowTheIssuingMember(unittest.TestCase):
    """An operation on a Window goes to the member that minted its handle.

    `_WINDOW_FAMILY` coordinates only WINDOW_LIST/STATE/GEOMETRY/ACTIVATE, so
    it forces a *listing* member to be one that can also place windows -- and
    then left WINDOW_MINIMIZE and WINDOW_RESIZE routed by plain priority. Two
    shipped backends fall in that gap:

    - `CosmicBackend` has WINDOW_MINIMIZE and no WINDOW_PLACEMENT, so with
      XWayland present the list comes from `x11` and `minimize_window` went
      to `cosmic`, which cannot read an Xlib handle.
    - `NiriBackend` has WINDOW_RESIZE and no WINDOW_PLACEMENT, same shape for
      `resize_window`.

    Both reported `WindowNotFound` for a window that was open and listed.
    """

    class Native(GUIBackend):
        """A compositor backend: integer protocol ids, no placement."""

        name = "cosmic"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_MINIMIZE,
                Capability.WINDOW_MAXIMIZE,
                Capability.WINDOW_CLOSE,
                Capability.WINDOW_RESIZE,
            }
        )

        def __init__(self):
            self.minimized = []
            self.resized = []
            self.closed = []
            self.maximized = []

        def windows(self):
            return [Window(handle=0xFF000001, backend=self, title="Editor")]

        def _own(self, window):
            handle = getattr(window, "handle", window)
            if not isinstance(handle, int):
                raise AssertionError("got a handle from another backend")
            return handle

        def minimize_window(self, window, minimized=True):
            self.minimized.append(self._own(window))

        def resize_window(self, window, width, height):
            self.resized.append(self._own(window))

        def close_window(self, window):
            self.closed.append(self._own(window))

        def maximize_window(self, window, maximized=True):
            self.maximized.append(self._own(window))

        def is_window_maximized(self, window):
            self.maximized.append(self._own(window))
            return False

    class Xorg(GUIBackend):
        """X11Backend's shape: opaque Xlib handles, and the full family."""

        name = "x11"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_PLACEMENT,
                Capability.WINDOW_MINIMIZE,
                Capability.WINDOW_MAXIMIZE,
                Capability.WINDOW_CLOSE,
                Capability.WINDOW_RESIZE,
            }
        )

        def __init__(self):
            self.handle = object()
            self.minimized = []
            self.resized = []
            self.closed = []
            self.maximized = []

        def windows(self):
            return [Window(handle=self.handle, backend=self, title="Editor")]

        def _own(self, window):
            if getattr(window, "handle", window) is not self.handle:
                raise AssertionError("got a handle from another backend")
            return window

        def minimize_window(self, window, minimized=True):
            self.minimized.append(self._own(window))

        def resize_window(self, window, width, height):
            self.resized.append(self._own(window))

        def close_window(self, window):
            self.closed.append(self._own(window))

        def maximize_window(self, window, maximized=True):
            self.maximized.append(self._own(window))

        def is_window_maximized(self, window):
            self.maximized.append(self._own(window))
            return False

    def setUp(self):
        self.native = self.Native()
        self.x11 = self.Xorg()
        # The compositor backend first, as registration order has it.
        self.composite = CompositeBackend([self.native, self.x11])

    def test_the_list_still_comes_from_the_full_service_member(self):
        # The premise: the family check already re-homes the listing, which
        # is what leaves the window a foreign handle for the two operations
        # below.
        (window,) = self.composite.windows()
        self.assertIs(window.backend, self.x11)

    def test_minimize_goes_to_the_issuer_not_the_priority_provider(self):
        (window,) = self.composite.windows()
        self.composite.minimize_window(window)
        self.assertEqual(self.x11.minimized, [window])
        self.assertEqual(self.native.minimized, [])

    def test_resize_goes_to_the_issuer_not_the_priority_provider(self):
        (window,) = self.composite.windows()
        self.composite.resize_window(window, 800, 600)
        self.assertEqual(self.x11.resized, [window])
        self.assertEqual(self.native.resized, [])

    def test_maximize_and_its_read_go_to_the_issuer(self):
        (window,) = self.composite.windows()
        self.composite.maximize_window(window)
        self.composite.is_window_maximized(window)
        self.assertEqual(self.x11.maximized, [window, window])
        self.assertEqual(self.native.maximized, [])

    def test_close_goes_to_the_issuer_not_the_priority_provider(self):
        # Same hazard as minimize: a close sent to the wrong member is a
        # handle it cannot read -- or, worse, a different window closed.
        (window,) = self.composite.windows()
        self.composite.close_window(window)
        self.assertEqual(self.x11.closed, [window])
        self.assertEqual(self.native.closed, [])

    def test_a_window_the_provider_issued_still_goes_to_the_provider(self):
        # Nothing to re-route: the issuer and the provider are one member.
        composite = CompositeBackend([self.native])
        (window,) = composite.windows()
        composite.minimize_window(window)
        self.assertEqual(self.native.minimized, [0xFF000001])

    def test_a_raw_handle_keeps_the_historic_provider_routing(self):
        # Only the caller knows whose namespace a bare handle is from, so it
        # is handed to the capability's provider exactly as before.
        self.composite.minimize_window(0xFF000001)
        self.assertEqual(self.native.minimized, [0xFF000001])
        self.assertEqual(self.x11.minimized, [])

    def test_a_keyword_spelled_window_is_routed_the_same_way(self):
        # `minimize_window(window=w)` is the same call as the positional
        # spelling, but it used to leave `args` empty, skip _route_window
        # entirely, and hand cosmic the Xlib handle -- the exact bug the
        # positional path was fixed for, reachable through the calling
        # convention alone.
        (window,) = self.composite.windows()
        self.composite.minimize_window(window=window)
        self.assertEqual(self.x11.minimized, [window])
        self.assertEqual(self.native.minimized, [])

    def test_every_window_argument_method_spells_its_parameter_window(self):
        # The keyword fold in _delegate turns `window=` into the positional
        # slot, which is only sound while every routed method's first
        # parameter is literally named `window` on the interface.
        for name in _WINDOW_ARGUMENT:
            parameters = list(inspect.signature(getattr(GUIBackend, name)).parameters)
            self.assertEqual(parameters[1], "window", name)


class TestAnEventsOnlyWindowIsRehomedForAnOperation(unittest.TestCase):
    """A Window from a member that serves nothing but events still works.

    `KWinEventsBackend`'s capabilities are WINDOW_EVENTS alone, so it can
    never serve the operation itself -- and on KDE it speaks the same KWin
    UUIDs `kdotool` does, so handing its Window straight to the provider has
    always worked. Preferring the issuer must not break that: where the
    issuer cannot serve the call, the window is re-homed to the provider
    rather than refused.
    """

    class Events(GUIBackend):
        """Serves window events and nothing else, as KWinEventsBackend does."""

        name = "kwinevents"
        capabilities = CapabilitySet({Capability.WINDOW_EVENTS})

        def wait_for_window(self, title, timeout=None):
            return Window(
                handle="{uuid-1}", backend=self, title="Editor", app_id="org.editor"
            )

    class Lister(GUIBackend):
        """Lists and places windows, speaking the same UUIDs the events do."""

        name = "kdotool"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_PLACEMENT,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_STATE,
            }
        )

        def __init__(self):
            self.asked = []

        def windows(self):
            return [
                Window(
                    handle="{uuid-1}",
                    backend=self,
                    title="Editor",
                    app_id="org.editor",
                )
            ]

        def geometry(self, window):
            self.asked.append(window)
            return (0, 0, 800, 600)

    def setUp(self):
        self.events = self.Events()
        self.lister = self.Lister()
        self.composite = CompositeBackend([self.events, self.lister])

    def test_geometry_reaches_the_lister_with_a_window_of_its_own(self):
        window = self.composite.wait_for_window("Editor")
        self.assertIs(window.backend, self.events)
        self.assertEqual(self.composite.geometry(window), (0, 0, 800, 600))
        (asked,) = self.lister.asked
        self.assertIs(asked.backend, self.lister)

    def test_an_ambiguous_title_hands_over_the_original_window(self):
        # Two candidates are indistinguishable from here, so re-homing
        # declines and the original handle is passed through -- the same
        # answer `_normalize_window` gives, and on KDE it still works.
        self.lister.windows = lambda: [
            Window(handle="{a}", backend=self.lister, title="Editor", app_id="x"),
            Window(handle="{b}", backend=self.lister, title="Editor", app_id="x"),
        ]
        window = Window(
            handle="{uuid-1}", backend=self.events, title="Editor", app_id="x"
        )
        self.composite.geometry(window)
        (asked,) = self.lister.asked
        self.assertIs(asked, window)


class TestNormalizeWindowAcrossEventsAndPlacement(unittest.TestCase):
    """A Window an event feed issued, re-homed before a placement call.

    WINDOW_EVENTS sits outside `_WINDOW_FAMILY`, so `_window_family_provider`
    never had to reconcile it with WINDOW_LIST/GEOMETRY/etc -- on every
    desktop before COSMIC, whichever member offered events also offered
    placement, so the Window it issued was already safe for itself.
    Live-found through pyguitest-recorder on COSMIC plus XWayland: a
    generated script's `expect_window(...)` then `gui.geometry(...)` crashed
    inside X11Backend trying `(0xFF000001).get_geometry()` -- a zcosmic
    toplevel id treated as an Xlib window object.

    The fakes here are KDE's shape rather than COSMIC's, because that is the
    shape the repair still has to serve: `_WINDOW_AUTHORITY` now leaves the
    family with `cosmic` itself (see
    `TestWindowFamilyDefersToAnAuthoritativeWindowSource`), so on COSMIC the
    events member and the family provider are one and the same and there is
    nothing left to re-home. On KDE they are not -- `kwinevents` serves
    WINDOW_EVENTS and nothing else while the family belongs to `kdotool` --
    so every case below is still live there.
    """

    class EventsOnly(GUIBackend):
        """Serves WINDOW_EVENTS alone, as KWinEventsBackend does."""

        name = "kwinevents"
        capabilities = CapabilitySet({Capability.WINDOW_EVENTS})

        def __init__(self, found):
            self._found = found

        def windows(self):
            return list(self._found)

    class ListingEvents(GUIBackend):
        """An events member that can also list: COSMIC's shape, not KDE's."""

        name = "cosmic"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_EVENTS,
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
            }
        )

        def __init__(self, found):
            self._found = found

        def windows(self):
            return list(self._found)

    class PlacementOnly(GUIBackend):
        """Offers the family and WINDOW_PLACEMENT, never WINDOW_EVENTS."""

        name = "x11"
        capabilities = CapabilitySet(
            {
                Capability.WINDOW_LIST,
                Capability.WINDOW_STATE,
                Capability.WINDOW_GEOMETRY,
                Capability.WINDOW_ACTIVATE,
                Capability.WINDOW_PLACEMENT,
            }
        )

        def __init__(self, found):
            self._found = found

        def windows(self):
            return list(self._found)

    def test_a_window_the_events_member_issued_is_re_homed(self):
        events = self.EventsOnly([])
        placement = self.PlacementOnly([])
        from_events = Window(handle=0xFF000001, backend=events, title="Editor")
        from_x11 = Window(handle=object(), backend=placement, title="Editor")
        events._found = [from_events]
        placement._found = [from_x11]
        composite = CompositeBackend([events, placement])

        normalized = composite._normalize_window(from_events)
        self.assertIs(normalized, from_x11)
        self.assertIs(normalized.backend, placement)

    def test_matches_by_title_and_app_id_not_identity(self):
        events = self.EventsOnly([])
        placement = self.PlacementOnly([])
        from_events = Window(
            handle=1, backend=events, title="Editor", app_id="org.editor"
        )
        from_x11 = Window(
            handle=2, backend=placement, title="Editor", app_id="org.editor"
        )
        wrong_app = Window(
            handle=3, backend=placement, title="Editor", app_id="org.other"
        )
        events._found = [from_events]
        placement._found = [wrong_app, from_x11]
        composite = CompositeBackend([events, placement])

        self.assertIs(composite._normalize_window(from_events), from_x11)

    def test_an_ambiguous_match_is_declined_rather_than_guessed(self):
        # Two windows sharing title and app_id -- "Untitled Document" twice
        # is the ordinary case -- are not a real cross-backend identity.
        # Picking the first would risk a later move_window() moving the
        # wrong one.
        events = self.EventsOnly([])
        placement = self.PlacementOnly([])
        from_events = Window(
            handle=1, backend=events, title="Untitled", app_id="org.editor"
        )
        first = Window(
            handle=2, backend=placement, title="Untitled", app_id="org.editor"
        )
        second = Window(
            handle=3, backend=placement, title="Untitled", app_id="org.editor"
        )
        events._found = [from_events]
        placement._found = [first, second]
        composite = CompositeBackend([events, placement])

        self.assertIs(composite._normalize_window(from_events), from_events)

    def test_no_match_hands_back_the_original(self):
        events = self.EventsOnly([])
        placement = self.PlacementOnly([])
        from_events = Window(handle=1, backend=events, title="Closed by now")
        events._found = [from_events]
        placement._found = []
        composite = CompositeBackend([events, placement])

        self.assertIs(composite._normalize_window(from_events), from_events)

    def test_none_passes_through(self):
        composite = CompositeBackend([self.EventsOnly([]), self.PlacementOnly([])])
        self.assertIsNone(composite._normalize_window(None))

    def test_already_the_family_providers_own_window_is_unchanged(self):
        # No mismatch to fix: a Window the consistent provider itself issued
        # should not trigger a windows() re-scan.
        placement = self.PlacementOnly([])
        own = Window(handle=1, backend=placement, title="Editor")
        placement._found = [own]
        composite = CompositeBackend([self.EventsOnly([]), placement])

        self.assertIs(composite._normalize_window(own), own)

    def test_a_twin_the_issuer_can_see_withdraws_the_substitution(self):
        # Unique in the destination's list is not the same as unique. On a
        # COSMIC session with Xwayland a native Wayland window and an
        # Xwayland one can share a title and an app_id: the compositor lists
        # both, x11 lists only the second. Substituting x11's single
        # candidate moves the window the caller did not name -- silently, and
        # reporting success.
        issuer = self.ListingEvents([])
        placement = self.PlacementOnly([])
        native = Window(handle=0xFF000001, backend=issuer, title="Doc", app_id="ed")
        xwayland = Window(handle=0xFF000002, backend=issuer, title="Doc", app_id="ed")
        issuer._found = [native, xwayland]
        placement._found = [
            Window(handle=object(), backend=placement, title="Doc", app_id="ed")
        ]
        composite = CompositeBackend([issuer, placement])

        # x11 has exactly one candidate, so the old rule took it.
        self.assertIs(composite._rehomed(native, placement), native)

    def test_one_window_each_side_still_re_homes(self):
        # The guard must not withdraw the case it was built to serve: one
        # window with that identity on each side is as good an answer as
        # title and app_id can give.
        issuer = self.ListingEvents([])
        placement = self.PlacementOnly([])
        mine = Window(handle=0xFF000001, backend=issuer, title="Doc", app_id="ed")
        theirs = Window(handle=object(), backend=placement, title="Doc", app_id="ed")
        issuer._found = [mine]
        placement._found = [theirs]
        composite = CompositeBackend([issuer, placement])

        self.assertIs(composite._rehomed(mine, placement), theirs)

    def test_a_stale_handle_does_not_borrow_a_survivor_s_identity(self):
        # A handle outlives the window it names. Close the compositor's
        # window and leave a same-titled Xwayland one open: the issuer's
        # single match is now that *other* window, which the destination also
        # matches uniquely -- so counting matches is not enough, and a move
        # of the closed window moved the survivor while reporting success.
        issuer = self.ListingEvents([])
        placement = self.PlacementOnly([])
        closed = Window(handle=0xFF000001, backend=issuer, title="Doc", app_id="ed")
        survivor = Window(handle=0xFF000002, backend=issuer, title="Doc", app_id="ed")
        issuer._found = [survivor]
        placement._found = [
            Window(handle=object(), backend=placement, title="Doc", app_id="ed")
        ]
        composite = CompositeBackend([issuer, placement])

        self.assertIs(composite._rehomed(closed, placement), closed)
        # The survivor itself still translates: it is live and unique.
        self.assertIs(composite._rehomed(survivor, placement).backend, placement)

    def test_a_shared_handle_is_preferred_over_a_title_match(self):
        # On KDE `kwinevents` and `kdotool` speak the same KWin UUIDs, so the
        # window the caller named can be found by identity rather than by
        # name -- which matters when another window shares its title, since
        # the title match alone would be ambiguous and declined.
        events = self.EventsOnly([])
        placement = self.PlacementOnly([])
        from_events = Window(handle="{uuid-1}", backend=events, title="Doc")
        same_handle = Window(handle="{uuid-1}", backend=placement, title="Doc")
        twin = Window(handle="{uuid-2}", backend=placement, title="Doc")
        placement._found = [twin, same_handle]
        composite = CompositeBackend([events, placement])

        self.assertIs(composite._rehomed(from_events, placement), same_handle)

    def test_an_issuer_that_cannot_list_leaves_the_historic_behaviour(self):
        # `kwinevents` serves WINDOW_EVENTS and nothing else, so it cannot be
        # asked -- and on KDE it speaks the same KWin UUIDs `kdotool` does,
        # so its handle needs no translation anyway. An unanswerable question
        # is left open rather than treated as a refusal.
        events = self.EventsOnly([])
        placement = self.PlacementOnly([])
        from_events = Window(handle="{uuid-1}", backend=events, title="Doc")
        theirs = Window(handle=object(), backend=placement, title="Doc")
        placement._found = [theirs]
        composite = CompositeBackend([events, placement])

        self.assertIs(composite._rehomed(from_events, placement), theirs)

    def test_base_guibackend_is_the_identity(self):
        # Every non-composite backend only ever hands out its own windows,
        # so there is nothing to normalize -- confirms the default stays a
        # plain pass-through for every backend that does not override it.
        backend = self.PlacementOnly([])
        window = Window(handle=1, backend=backend, title="Editor")
        self.assertIs(GUIBackend._normalize_window(backend, window), window)


class TestCaptureSurvivesABrokenBackend(unittest.TestCase):
    """One installed-but-broken tool must not take capture down.

    Not hypothetical. On GNOME Shell 50.4, `gnome-screenshot -f` cannot
    reach the Shell's screenshot interface (restricted to an allowlist of
    senders since 42), falls back to X11, which grabs nothing on a Wayland
    session, and then hangs until the 15s timeout -- while python-xlib sat
    in the same composite perfectly able to capture. The README documents
    the same shape for ImageMagick's `import` on Fedora 43.
    """

    class Broken(GUIBackend):
        """Installed, selected, and does not work."""

        name = "capture:gnome-screenshot"
        capabilities = CapabilitySet({Capability.SCREEN_CAPTURE})

        def __init__(self):
            self.calls = 0

        def capture(self, window=None, path=None, region=None):
            self.calls += 1
            raise PyGUITestError("gnome-screenshot did not finish within 15s")

    class Working(GUIBackend):
        """Captures natively, with no tool at all."""

        name = "x11"
        capabilities = CapabilitySet({Capability.SCREEN_CAPTURE})

        def __init__(self):
            self.calls = []

        def capture(self, window=None, path=None, region=None):
            self.calls.append(region)
            return path or "/tmp/x11.png"

    def setUp(self):
        self.broken = self.Broken()
        self.working = self.Working()
        self.composite = CompositeBackend([self.broken, self.working])

    def test_a_failing_member_falls_through_to_the_next(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.assertEqual(self.composite.capture(), "/tmp/x11.png")
        self.assertEqual(self.broken.calls, 1)
        self.assertEqual(self.working.calls, [None])

    def test_falling_back_warns_rather_than_hiding_the_breakage(self):
        # Nothing else would report it: `pyguitest doctor` sees the tool as
        # present, and the capture the fallback rescued did succeed.
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.composite.capture()
        self.assertEqual(len(caught), 1)
        self.assertIs(caught[0].category, CaptureFallbackWarning)
        self.assertIn("gnome-screenshot", str(caught[0].message))

    def test_a_broken_member_is_not_retried(self):
        # It hung for the full timeout; paying that on every capture would
        # make capture_on_failure unusable in a suite with many failures.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for _ in range(4):
                self.composite.capture()
        self.assertEqual(self.broken.calls, 1)
        self.assertEqual(len(self.working.calls), 4)

    def test_the_region_route_falls_back_too(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.composite.capture(region=(1, 2, 3, 4))
        self.assertEqual(self.working.calls, [(1, 2, 3, 4)])

    def test_a_window_resolved_to_a_region_also_falls_back(self):
        shell = TestWindowHandlesStayWithTheirOwnBackend.Shell()
        composite = CompositeBackend([shell, self.broken, self.working])
        window = shell.windows()[0]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            composite.capture(window=window)
        self.assertEqual(self.working.calls, [(10, 20, 300, 200)])

    def test_a_lone_failing_member_raises_its_own_error_unchanged(self):
        # No fallback happened, so nothing should be wrapped or renamed --
        # the tool's own message is the most useful thing to show.
        composite = CompositeBackend([self.Broken()])
        with self.assertRaises(PyGUITestError) as caught:
            composite.capture()
        self.assertEqual(
            str(caught.exception), "gnome-screenshot did not finish within 15s"
        )

    def test_when_every_member_fails_the_error_names_them_all(self):
        composite = CompositeBackend([self.Broken(), self.Broken()])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with self.assertRaises(PyGUITestError) as caught:
                composite.capture()
        message = str(caught.exception)
        self.assertIn("every capture backend failed", message)
        # Both members named, each with its own error beside it.
        self.assertEqual(message.count("capture:gnome-screenshot:"), 2)
        self.assertEqual(message.count("did not finish within 15s"), 2)

    def test_a_caller_mistake_is_not_retried_against_every_member(self):
        # A malformed region would fail identically everywhere, so it must
        # propagate rather than being mistaken for a broken backend.
        with self.assertRaises(ValueError):
            self.composite.capture(region=(0, 0, 0, 0))
        self.assertEqual(self.broken.calls, 0)
        self.assertEqual(self.working.calls, [])

    def test_the_final_error_names_only_a_path_that_was_not_tried(self):
        # Recommending a member the same sentence just reported broken is
        # worse than saying nothing. portalcapture is registered opt_in, so
        # automatic composition never includes it -- it is the one path a
        # reader has genuinely not exhausted.
        composite = CompositeBackend([self.Broken(), self.Broken()])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with self.assertRaises(PyGUITestError) as caught:
                composite.capture()
        message = str(caught.exception)
        self.assertIn('backend="portalcapture"', message)
        self.assertNotIn('backend="x11"', message)

    def test_the_fallback_warning_stays_short_enough_to_read(self):
        # It quotes the member's own error, so a long error message there
        # becomes an unreadable warning here -- which is exactly what
        # happened live before the tool messages were trimmed.
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.composite.capture()
        self.assertLess(len(str(caught[0].message)), 240)

    def test_no_capture_member_at_all_points_at_the_opt_in_path(self):
        # The normal state of a GNOME Wayland session once broken tools stop
        # being selected: nothing is composed automatically, and the error
        # arrives exactly when someone wanted a screenshot -- which is when
        # they most need to know what to try next.
        composite = CompositeBackend([TestWindowHandlesStayWithTheirOwnBackend.Shell()])
        with self.assertRaises(CapabilityUnsupported) as caught:
            composite.capture()
        message = str(caught.exception)
        self.assertIn("SCREEN_CAPTURE", message)
        self.assertIn('backend="portalcapture"', message)
        # The reason is followed by the shared ". Run `pyguitest doctor`..."
        # tail; a reason ending in its own period read "remembers.. Run".
        self.assertNotIn("..", message)

    def test_the_same_advice_appears_for_a_window_capture(self):
        # Two code paths report this; they must not drift apart.
        composite = CompositeBackend([TestWindowHandlesStayWithTheirOwnBackend.Shell()])
        window = composite.windows()[0]
        with self.assertRaises(CapabilityUnsupported) as caught:
            composite.capture(window=window)
        self.assertIn('backend="portalcapture"', str(caught.exception))

    def test_native_window_capture_works_with_no_screen_capture_member(self):
        # The exact shape of a GNOME Wayland session, measured: X11Backend
        # provides WINDOW_CAPTURE, because GetImage on an X11 client's own
        # drawable succeeds under XWayland, while SCREEN_CAPTURE has no
        # provider at all -- the root is unreadable and no screenshot tool
        # can run there. Requiring a pixel-grabbing member up front refused
        # a capture that would have worked.
        class WindowOnly(GUIBackend):
            """Captures a window it issued, and nothing else."""

            name = "x11"
            capabilities = CapabilitySet({Capability.WINDOW_CAPTURE})

            def __init__(self):
                self.calls = []

            def windows(self):
                return [Window(handle=object(), backend=self, title="Editor")]

            def capture(self, window=None, path=None, region=None):
                self.calls.append(window)
                return "/tmp/window.png"

        member = WindowOnly()
        composite = CompositeBackend([member])
        window = member.windows()[0]
        self.assertEqual(composite.capture(window=window), "/tmp/window.png")
        self.assertIs(member.calls[0], window)

    def test_a_whole_screen_capture_still_needs_a_screen_capture_member(self):
        # The same composite cannot shoot the desktop, and must say so
        # rather than quietly handing back one window.
        class WindowOnly(GUIBackend):
            """Captures a window it issued, and nothing else."""

            name = "x11"
            capabilities = CapabilitySet({Capability.WINDOW_CAPTURE})

            def capture(self, window=None, path=None, region=None):
                return "/tmp/window.png"

        composite = CompositeBackend([WindowOnly()])
        with self.assertRaises(CapabilityUnsupported):
            composite.capture()
        with self.assertRaises(CapabilityUnsupported):
            composite.capture(region=(0, 0, 10, 10))


class TestTierSixDispatch(unittest.TestCase):
    """The capabilities only X11Backend serves still have to be reachable.

    Regression: they were absent from _DISPATCH, and CompositeBackend has
    no __getattr__ to fall through to -- so `gui.supports(POINTER_QUERY)`
    answered True (a member declared it) and `gui.pointer_position()`
    then raised AttributeError. `connect()` composes on every real
    desktop, so a bare X11Backend was the only place these ever worked.
    """

    class Tier6(GUIBackend):
        """The X11Backend surface these tests need, and nothing else."""

        name = "x11"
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
            return (640, 480)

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

    def setUp(self):
        self.member = self.Tier6()
        self.composite = CompositeBackend(
            [Fake("atspi", {Capability.ELEMENT_TREE}), self.member]
        )

    def test_pointer_position_reaches_the_member_that_serves_it(self):
        self.assertEqual(self.composite.pointer_position(), (640, 480))

    def test_every_tier_six_operation_is_routed(self):
        self.assertTrue(self.composite.is_button_pressed(1))
        self.assertFalse(self.composite.is_key_pressed("a"))
        self.composite.set_window_title("w", "New")
        self.composite.lower_window("w")
        self.assertTrue(self.composite.is_window_cursor("w", 68))
        self.assertEqual(
            self.member.calls,
            [
                ("is_button_pressed", 1),
                ("is_key_pressed", "a"),
                ("set_window_title", "w", "New"),
                ("lower_window", "w"),
                ("is_window_cursor", "w", 68),
            ],
        )

    def test_what_supports_promises_is_what_dispatch_can_serve(self):
        # The invariant the regression broke: every capability the
        # composite advertises has to have a working call behind it.
        for capability in self.Tier6.capabilities:
            self.assertIn(capability, self.composite.capabilities)

    def test_no_provider_still_raises_the_typed_error(self):
        bare = CompositeBackend([Fake("atspi", {Capability.ELEMENT_TREE})])
        with self.assertRaises(CapabilityUnsupported):
            bare.pointer_position()


class TestWindowIdentityAcrossMembers(unittest.TestCase):
    """One composite is one identity scope for Windows.

    Regression, found 2026-09-03 when KDE became the first desktop to
    serve WINDOW_LIST and WINDOW_EVENTS from *different* members --
    kdotool lists, KWinEventsBackend watches, both speaking the same KWin
    UUIDs. Window.__eq__ compared backend identity, so a window from
    wait_for_window() was unequal to the identical window from windows():
    is_window_open() said False about an open window, refresh_window()
    said None, and wait_window_close() returned True immediately, having
    consumed no events at all.
    """

    def setUp(self):
        self.lister = Fake("kdotool", {Capability.WINDOW_LIST}, marker="listed")
        self.watcher = Fake("kwinevents", {Capability.WINDOW_EVENTS}, marker="watched")
        self.composite = CompositeBackend([self.lister, self.watcher])

    def _pair(self, handle="{uuid}"):
        """The same window as each member would hand it out."""
        return (
            Window(handle=handle, backend=self.lister, title="Editor"),
            Window(handle=handle, backend=self.watcher, title="Editor"),
        )

    def test_members_of_one_composite_share_an_identity_scope(self):
        listed, watched = self._pair()
        self.assertEqual(listed, watched)

    def test_equal_windows_hash_together(self):
        # Otherwise set() and dict() disagree with ==, and Session's own
        # `any(w == window for w in self.windows())` is the cheap half of
        # a contract the other half would break.
        listed, watched = self._pair()
        self.assertEqual(hash(listed), hash(watched))
        self.assertEqual(len({listed, watched}), 1)

    def test_different_handles_still_differ_within_one_composite(self):
        listed, _ = self._pair("{one}")
        _, watched = self._pair("{two}")
        self.assertNotEqual(listed, watched)

    def test_backends_outside_any_composite_keep_the_strict_rule(self):
        # The protection the old rule existed for: two unrelated backends
        # handing out overlapping handle spaces must not false-match.
        loose = Fake("other", {Capability.WINDOW_LIST}, marker="loose")
        self.assertNotEqual(
            Window(handle=106, backend=loose),
            Window(handle=106, backend=Fake("another", set())),
        )

    def test_members_of_different_composites_do_not_match(self):
        other = CompositeBackend(
            [Fake("kdotool", {Capability.WINDOW_LIST}), Fake("kwinevents", set())]
        )
        self.assertNotEqual(
            Window(handle=106, backend=self.lister),
            Window(handle=106, backend=other.members[0]),
        )

    def test_session_answers_correctly_about_a_watched_window(self):
        # The end-to-end shape a KDE session actually has, and the four
        # symptoms measured before the fix: is_window_open False for an
        # open window, refresh_window None, and wait_window_close True in
        # 0.00s having consumed no events.
        from pyguitest import Session
        from pyguitest.backends.windows import WindowEvent
        from pyguitest.session import Compositor, Environment, SessionType

        handle = "{1f2e-3d4c}"
        watcher = self.watcher

        class Watcher(Fake):
            def window_events(self, timeout=None):
                self.consumed = getattr(self, "consumed", 0) + 1
                yield WindowEvent(
                    change="close",
                    window=Window(handle=handle, backend=self, title="Editor"),
                )

        class Lister(Fake):
            def windows(self):
                return [Window(handle=handle, backend=self, title="Editor")]

        lister = Lister("kdotool", {Capability.WINDOW_LIST})
        watcher = Watcher("kwinevents", {Capability.WINDOW_EVENTS})
        gui = Session(
            CompositeBackend([lister, watcher]),
            Environment(SessionType.WAYLAND, Compositor.KWIN),
        )
        watched = Window(handle=handle, backend=watcher, title="Editor")
        self.assertTrue(gui.is_window_open(watched))
        self.assertIsNotNone(gui.refresh_window(watched))
        # Matched off the event itself, not off the timeout fallback.
        self.assertTrue(gui.wait_window_close(gui.windows()[0], timeout=5.0))
        self.assertEqual(watcher.consumed, 1)

    def test_a_member_used_bare_is_unchanged_until_it_is_composed(self):
        # Scope is assigned by CompositeBackend.__init__, so a backend
        # nobody composed compares exactly as it always did.
        bare = Fake("x11", {Capability.WINDOW_LIST})
        self.assertEqual(Window(handle=1, backend=bare), Window(handle=1, backend=bare))
        self.assertNotEqual(
            Window(handle=1, backend=bare),
            Window(handle=1, backend=Fake("x11", {Capability.WINDOW_LIST})),
        )

    def test_a_second_composite_does_not_rebind_a_members_scope(self):
        # Window.__hash__ promises the scope is "set once ... and never
        # changes afterwards". Composing a second composite over a member
        # that has already issued Windows -- CompositeBackend and member()
        # are both public API -- used to rebind it: those Windows' hashes
        # changed while they sat in callers' sets (membership silently
        # broken), and they stopped comparing equal to the first
        # composite's other members' windows, so is_window_open answered
        # False about an open window. First composite wins.
        listed, watched = self._pair()
        held = {listed}
        before = hash(listed)
        aux = CompositeBackend(
            [self.lister, Fake("capture", {Capability.SCREEN_CAPTURE})]
        )
        self.assertEqual(hash(listed), before)
        self.assertIn(listed, held)
        self.assertEqual(listed, watched)
        # The aux composite's fresh member joins the established scope
        # rather than starting a second one: given `aux` itself, a Window
        # from the fresh member compared unequal to the reused lister's
        # Window for the same handle -- is_window_open answering False
        # again, from inside one composite this time.
        self.assertIs(aux.members[1]._identity_scope, self.composite)
        fresh = Window(handle="{uuid}", backend=aux.members[1], title="Editor")
        self.assertEqual(fresh, listed)
        self.assertEqual(hash(fresh), hash(listed))

    def test_two_conflicting_established_scopes_fall_back_to_the_new_one(self):
        # Members already claimed by *different* composites cannot be
        # reconciled without rebinding one -- which the first-wins rule
        # forbids -- so only there does a fresh member take the new
        # composite's own scope.
        other = CompositeBackend(
            [Fake("kdotool", {Capability.WINDOW_LIST}, marker="elsewhere")]
        )
        fresh = Fake("capture", {Capability.SCREEN_CAPTURE})
        merged = CompositeBackend([self.lister, other.members[0], fresh])
        self.assertIs(self.lister._identity_scope, self.composite)
        self.assertIs(other.members[0]._identity_scope, other)
        self.assertIs(fresh._identity_scope, merged)


class TestSyncConfirmsTheInjectingMembers(unittest.TestCase):
    """sync() is a claim about the input *this composite* injected.

    Routed purely by capability, it could ping a member other than the one
    that injected the caller's input. The live shape: an EIS keyboard
    arriving without a keymap makes eiinput withhold KEY_EVENT/TEXT_ENTRY
    while keeping POINTER_* and INPUT_SYNC, so send_keys dispatched to
    uinput while sync() pinged eiinput -- a True that proved nothing about
    the keystrokes, silently reopening the has-my-input-arrived race the
    call exists to close.
    """

    def _syncing(self, name, caps, answer=True):
        log = self.log

        class Member(Fake):
            def sync(self, timeout=1.0):
                log.append((self.name, timeout))
                return answer

        return Member(name, caps)

    def setUp(self):
        self.log = []

    def test_an_unconfirmable_injector_withdraws_the_capability(self):
        # The measured shape: pointer through a member that can sync,
        # keys through one that cannot.
        eiinput = self._syncing(
            "eiinput",
            {
                Capability.POINTER_MOVE,
                Capability.POINTER_BUTTON,
                Capability.INPUT_SYNC,
            },
        )
        uinput = Fake("uinput", {Capability.KEY_EVENT, Capability.TEXT_ENTRY})
        composite = CompositeBackend([eiinput, uinput])
        self.assertNotIn(Capability.INPUT_SYNC, composite.capabilities)
        with self.assertRaises(CapabilityUnsupported):
            composite.sync()
        self.assertEqual(self.log, [])

    def test_every_distinct_injector_is_pinged_once(self):
        pointer = self._syncing(
            "eiinput",
            {
                Capability.POINTER_MOVE,
                Capability.POINTER_BUTTON,
                Capability.POINTER_SCROLL,
                Capability.INPUT_SYNC,
            },
        )
        keys = self._syncing(
            "other",
            {Capability.KEY_EVENT, Capability.TEXT_ENTRY, Capability.INPUT_SYNC},
        )
        composite = CompositeBackend([pointer, keys])
        self.assertIn(Capability.INPUT_SYNC, composite.capabilities)
        self.assertTrue(composite.sync(timeout=2.0))
        # Once each; the order follows the injection-capability table, not
        # member priority.
        self.assertEqual(sorted(name for name, _ in self.log), ["eiinput", "other"])

    def test_one_member_saying_no_is_the_composites_no(self):
        pointer = self._syncing(
            "eiinput", {Capability.POINTER_MOVE, Capability.INPUT_SYNC}
        )
        keys = self._syncing(
            "other", {Capability.KEY_EVENT, Capability.INPUT_SYNC}, answer=False
        )
        composite = CompositeBackend([pointer, keys])
        self.assertFalse(composite.sync())

    def test_a_sync_only_member_with_nothing_injecting_claims_nothing(self):
        # Nothing to confirm is not a confirmation service: INPUT_SYNC is
        # withheld rather than advertised on the strength of a member whose
        # ping describes no input this composite ever sent.
        syncer = self._syncing("eiinput", {Capability.INPUT_SYNC})
        lister = Fake("kdotool", {Capability.WINDOW_LIST})
        composite = CompositeBackend([syncer, lister])
        self.assertNotIn(Capability.INPUT_SYNC, composite.capabilities)
        with self.assertRaises(CapabilityUnsupported):
            composite.sync()


class TestDesktopRegionSpansDesktopFollowsTheMember(unittest.TestCase):
    """The flag answers for the member `desktop_region()` is routed to.

    The Session aim guard reads it off the session's backend before it lets
    a `desktop_region()` bound refuse anything, so a composite fronting the
    macOS member must hand through that member's own "main display only"
    answer -- a composite-level True over a member-level False would
    reintroduce the multi-display refusal on exactly the sessions that
    compose.
    """

    def _info(self, spans):
        class Info(Fake):
            @property
            def desktop_region_spans_desktop(self):
                return spans

        return Info("info", {Capability.SCREEN_INFO})

    def test_the_screen_info_members_own_answer_is_the_composites(self):
        for spans in (True, False):
            composite = CompositeBackend(
                [self._info(spans), Fake("other", {Capability.KEY_EVENT})]
            )
            self.assertIs(composite.desktop_region_spans_desktop, spans)

    def test_with_no_screen_info_member_the_default_stands(self):
        composite = CompositeBackend([Fake("other", {Capability.KEY_EVENT})])
        self.assertTrue(composite.desktop_region_spans_desktop)


class TestTheCompositeLendsItsLogicalEnvelope(unittest.TestCase):
    """A scaled session the capture member cannot measure on its own.

    `fit_to_capture` converts a logical region into the device pixels of
    a scaled screenshot, and it can only do that against a *logical
    desktop size*. A capture backend has no way to learn one: a
    screenshot tool knows pixels and nothing else, and the Screenshot
    portal answers a file and nothing else. Asked alone, the only source
    either has is Mutter's own DisplayConfig -- so the conversion reached
    GNOME and nowhere else, and a KDE session at 150% using spectacle or
    the portal went on cropping the wrong rectangle in silence.

    The composite is where the missing half already is. It is the single
    funnel every region crop passes through (see `_grab`), and it can
    reach its own SCREEN_INFO member, whose `screens()` reports logical
    sizes on every backend that provides it. So it lends what it knows to
    the member doing the cropping, and the capture backends stay as they
    are: no new argument on `capture()`, and a backend used bare keeps
    exactly the probe it had.
    """

    SPECTACLE = next(t for t in tools.CAPTURE_TOOLS if t.name == "spectacle")

    def setUp(self):
        # No Mutter: this is the KDE/wlroots shape, where the only
        # envelope available is the one the composite can supply. Patched
        # at the probe rather than at `logical_envelope`, so the real
        # preference order is what runs.
        self.mutter = mock.patch.object(
            capture_module._displayconfig, "layout_size", return_value=None
        )
        self.mutter.start()
        self.addCleanup(self.mutter.stop)
        self.calls = []

    def _screen(self, index, width, height, scale=1.0):
        return Screen(index=index, width=width, height=height, scale=scale)

    def _info(self, screens, name="kscreen"):
        """A SCREEN_INFO member reporting `screens`, counting its calls."""
        outer = self

        class Info(Fake):
            def screens(self):
                outer.calls.append("screens")
                if isinstance(screens, Exception):
                    raise screens
                return list(screens)

        return Info(name, {Capability.SCREEN_INFO})

    def _capturer(self, device_size):
        """A real ToolCaptureBackend whose tool writes a PNG of that size."""

        def runner(argv):
            self.calls.append(argv)
            if argv[0] in ("magick", "convert"):
                with open(argv[-1], "wb") as handle:
                    handle.write(b"\x89PNG\r\n\x1a\n")
            else:
                width, height = device_size
                write_rgb(argv[-1], width, height, (bytes(3 * width),) * height)
            return argv

        return ToolCaptureBackend(self.SPECTACLE, runner=runner)

    def _cropped(self, composite, region):
        """The `-crop` argument the crop command was handed."""
        composite.capture(path=SHOT, region=region)
        crop = next(c for c in self.calls if c and c[0] in ("magick", "convert"))
        return crop[crop.index("-crop") + 1]

    def test_a_single_output_session_at_150_percent_crops_in_device_pixels(self):
        # KWin at 150% on a 1920x1080 panel: kscreen reports one logical
        # 1280x720 output, spectacle writes 1920x1080 pixels, and the
        # region is in the logical units `geometry()` answers in.
        composite = CompositeBackend(
            [
                self._info([self._screen(0, 1280, 720, scale=1.5)]),
                self._capturer((1920, 1080)),
            ]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "300x150+150+150"
        )

    def test_an_unscaled_single_output_session_is_cropped_exactly_as_before(self):
        # The whole fleet. The region must reach the crop untouched, and
        # it is the same assertion as the bare-backend case.
        composite = CompositeBackend(
            [self._info([self._screen(0, 1920, 1080)]), self._capturer((1920, 1080))]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "200x100+100+100"
        )

    def test_the_members_answer_outranks_the_mutter_probe(self):
        # The lender is the session's own authority, so it answers first
        # and the D-Bus probe is never made. The order used to be the
        # reverse, and it was wrong twice over: inside a nested compositor
        # on a GNOME host (a headless sway rig, a nested kwin_wayland) the
        # session bus still answers for the HOST's Mutter, so the crop was
        # converted against the host desktop's layout while the right
        # answer sat in the lent source -- and every non-GNOME session
        # with PyGObject paid a doomed probe per region crop besides.
        self.mutter.stop()
        probe = mock.patch.object(
            capture_module._displayconfig, "layout_size", return_value=(999, 999)
        )
        with probe as asked:
            composite = CompositeBackend(
                [
                    self._info([self._screen(0, 1280, 720, scale=1.5)]),
                    self._capturer((1920, 1080)),
                ]
            )
            cropped = self._cropped(composite, (100, 100, 200, 100))
            asked.assert_not_called()
        self.mutter.start()
        self.assertEqual(cropped, "300x150+150+150")

    def test_a_multi_output_member_with_desktop_region_converts_the_crop(self):
        # The case the lender used to refuse outright: more than one
        # output. Every backend that reports screens now implements
        # desktop_region() -- the multi-output logical bounding box,
        # origin included -- and the lender asks it first, so a dual
        # 1280x720-at-150% session converts its crops instead of treating
        # logical units as pixels (the exact wrong-rectangle defect this
        # mechanism was built to prevent). screens() is not consulted.
        outer = self

        class Info(Fake):
            def desktop_region(self):
                outer.calls.append("desktop_region")
                return (0, 0, 2560, 720)

            def screens(self):
                outer.calls.append("screens")
                return [
                    outer._screen(0, 1280, 720, 1.5),
                    outer._screen(1, 1280, 720, 1.5),
                ]

        composite = CompositeBackend(
            [
                Info("kscreen", {Capability.SCREEN_INFO}),
                self._capturer((3840, 1080)),
            ]
        )
        # A region on the second output, in logical screen coordinates.
        self.assertEqual(
            self._cropped(composite, (1300, 100, 200, 100)), "300x150+1950+150"
        )
        self.assertIn("desktop_region", self.calls)
        self.assertNotIn("screens", self.calls)

    def test_a_member_whose_desktop_region_is_none_falls_back_to_screens(self):
        # x11's documented answer -- and any member that declines -- keeps
        # the single-output screens() reading.
        outer = self

        class Info(Fake):
            def desktop_region(self):
                outer.calls.append("desktop_region")
                return

            def screens(self):
                outer.calls.append("screens")
                return [outer._screen(0, 1280, 720, 1.5)]

        composite = CompositeBackend(
            [
                Info("kscreen", {Capability.SCREEN_INFO}),
                self._capturer((1920, 1080)),
            ]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "300x150+150+150"
        )
        self.assertIn("screens", self.calls)

    def test_a_multi_output_session_without_mutter_is_left_as_it_was(self):
        # `Screen` carries no origin, so a bounding box cannot be built
        # out of two of them -- the sizes alone cannot say whether the
        # outputs sit side by side, stacked, or mirrored. Rather than
        # guess an envelope, this leaves the old behaviour in place.
        composite = CompositeBackend(
            [
                self._info(
                    [self._screen(0, 1280, 720, 1.5), self._screen(1, 1920, 1080)]
                ),
                self._capturer((3200, 1080)),
            ]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "200x100+100+100"
        )

    def test_a_screen_info_member_that_raises_does_not_fail_the_capture(self):
        # The envelope is an improvement on the crop, not a precondition
        # for it: a kscreen call that fails must leave the capture doing
        # what it did before, not turn a working screenshot into an error.
        composite = CompositeBackend(
            [
                self._info(PyGUITestError("kscreen is not running")),
                self._capturer((1920, 1080)),
            ]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "200x100+100+100"
        )

    def test_a_composite_with_no_screen_info_member_is_unchanged(self):
        composite = CompositeBackend(
            [
                Fake("input:ydotool", {Capability.TEXT_ENTRY}),
                self._capturer((1920, 1080)),
            ]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "200x100+100+100"
        )

    def test_a_member_declaring_screen_info_without_screens_is_skipped(self):
        # The same shape `_INHERITED_DEFAULT` exists for: a declared
        # capability is not an implementation, and the inherited
        # `screens()` raises.
        composite = CompositeBackend(
            [
                Fake("declares-only", {Capability.SCREEN_INFO}),
                self._capturer((1920, 1080)),
            ]
        )
        self.assertEqual(
            self._cropped(composite, (100, 100, 200, 100)), "200x100+100+100"
        )

    def test_a_whole_screen_capture_never_asks_for_an_envelope(self):
        # Nothing is cropped, so nothing needs converting -- and the
        # lookup is lazy precisely so this path pays nothing for it.
        composite = CompositeBackend(
            [
                self._info([self._screen(0, 1280, 720, 1.5)]),
                self._capturer((1920, 1080)),
            ]
        )
        composite.capture(path=SHOT)
        self.assertNotIn("screens", self.calls)

    def test_the_hint_does_not_outlive_the_capture_it_was_lent_for(self):
        # It is lent for the duration of one member's capture and taken
        # back afterwards, so a later bare call cannot be answered with a
        # stale envelope from whatever composite ran last.
        composite = CompositeBackend(
            [
                self._info([self._screen(0, 1280, 720, 1.5)]),
                self._capturer((1920, 1080)),
            ]
        )
        self._cropped(composite, (100, 100, 200, 100))
        self.assertIsNone(capture_module.logical_envelope())


class TestAWindowHangingOffTheDesktop(unittest.TestCase):
    """The caller named a window, so the refusal is about the window."""

    def test_the_refusal_names_the_window_and_not_a_region(self):
        class Places(GUIBackend):
            name = "places"
            capabilities = CapabilitySet({Capability.WINDOW_GEOMETRY})

            def geometry(self, window):
                return (-50, 10, 200, 100)

        class Shoots(GUIBackend):
            name = "shoots"
            capabilities = CapabilitySet({Capability.SCREEN_CAPTURE})

            def capture(self, window=None, path=None, region=None):
                raise ValueError(f"region {region} is off the screen")

        places = Places()
        composite = CompositeBackend([places, Shoots()])
        with self.assertRaises(CaptureRegionUnsupported) as caught:
            composite.capture(window=Window(1, places, "Editor"))
        self.assertIn("Editor", str(caught.exception))
        self.assertIn("move it on screen", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
