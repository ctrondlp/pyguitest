"""uinput backend tests.

Runs against a fake evdev when the library is absent, and against the real one
when installed -- the backend takes an injected device, so the real `ecodes`
constants are exercised without touching /dev/uinput.
"""

import sys
import types
import unittest
from unittest import mock

from pyguitest.capabilities import Capability
from pyguitest.errors import BackendUnavailable, CapabilityUnsupported, PyGUITestError


class FakeDevice:
    def __init__(self):
        self.events = []
        self.syncs = 0
        self.closed = False

    def write(self, etype, code, value):
        self.events.append((etype, code, value))

    def syn(self):
        self.syncs += 1

    def close(self):
        self.closed = True


def fake_evdev():
    ecodes = types.SimpleNamespace(
        EV_KEY=1,
        EV_REL=2,
        EV_ABS=3,
        ABS_X=0,
        ABS_Y=1,
        REL_WHEEL=8,
        BTN_LEFT=272,
        BTN_MIDDLE=274,
        BTN_RIGHT=273,
        KEY_ESC=1,
        KEY_MAX=249,
        keys={},
        # The two ends of the range this device declares, and two codes
        # outside it. The range is KEY_ESC..KEY_COMPOSE minus KEY_POWER --
        # see `_create_device` -- so KEY_POWER, KEY_MENU and KEY_F13 are all
        # names `_keycode` can resolve against codes the device never
        # carries, which is what the kernel used to drop in silence.
        KEY_COMPOSE=127,
        KEY_POWER=116,
        KEY_MENU=139,
        KEY_F13=183,
        KEY_LEFTSHIFT=42,
        KEY_A=30,
        KEY_B=48,
        KEY_1=2,
        KEY_SPACE=57,
        KEY_MINUS=12,
        KEY_SEMICOLON=39,
        # The keys whose evdev spelling differs from the X11 keysym name the
        # package documents, so the keysym translation can be exercised
        # without evdev installed. Values from the same kernel header
        # `backends/input.py`'s ydotool table was verified against.
        KEY_ENTER=28,
        KEY_TAB=15,
        KEY_BACKSPACE=14,
        KEY_PAGEDOWN=109,
        KEY_PAGEUP=104,
        KEY_SYSRQ=99,
        KEY_CAPSLOCK=58,
        KEY_NUMLOCK=69,
        KEY_SCROLLLOCK=70,
        KEY_LEFTCTRL=29,
        KEY_RIGHTCTRL=97,
        KEY_LEFTALT=56,
        KEY_RIGHTALT=100,
        KEY_RIGHTSHIFT=54,
        KEY_LEFTMETA=125,
        KEY_RIGHTMETA=126,
        # Present so a test can prove these are *not* what a keysym picks:
        # KEY_NEXT/KEY_PREVIOUS are media track controls, and KEY_PRINT is a
        # printer key, not Print Screen.
        KEY_NEXT=407,
        KEY_PREVIOUS=412,
        KEY_PRINT=210,
        # The punctuation and keypad keys evdev spells differently again.
        # Deliberately listed under their evdev names only: a namespace with
        # no KEY_BRACKETLEFT/KEY_PERIOD/KEY_KP_ADD is what makes the keysym
        # translation load-bearing here rather than incidental.
        KEY_LEFTBRACE=26,
        KEY_RIGHTBRACE=27,
        KEY_DOT=52,
        KEY_KPPLUS=78,
        KEY_KPMINUS=74,
        KEY_KPASTERISK=55,
        KEY_KPSLASH=98,
        KEY_KPENTER=96,
        KEY_KPDOT=83,
        KEY_KPCOMMA=121,
        KEY_KP0=82,
        KEY_KP5=76,
        KEY_KP9=73,
    )
    module = types.ModuleType("evdev")
    module.ecodes = ecodes
    module.UInput = lambda *a, **kw: FakeDevice()
    module.AbsInfo = lambda **kw: kw
    return mock.patch.dict(sys.modules, {"evdev": module})


class UinputTestCase(unittest.TestCase):
    def setUp(self):
        patcher = fake_evdev()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import uinput

        self.device = FakeDevice()
        self.gui = uinput.UinputBackend(screen_size=(1920, 1080), device=self.device)


class TestDeclaredAbsoluteRange(unittest.TestCase):
    """The axes must address exactly the screen's pixels.

    Measured live on a 1920x974 GNOME session: `move_mouse(523, 220)` arrived
    at (522, 219), `(817, 691)` at (816, 690) -- always one short. libinput
    transforms an absolute value as `(v - min) * size / (max - min + 1)`, so an
    axis declared 0..size spreads size+1 values over size pixels.
    """

    @staticmethod
    def _libinput_transform(value, maximum, size, minimum=0):
        # evdev_device_transform_x() in libinput, integer arithmetic as there.
        return (value - minimum) * size // (maximum - minimum + 1)

    def _declared(self, screen_size):
        captured = {}
        patcher = fake_evdev()
        patcher.start()
        self.addCleanup(patcher.stop)
        module = sys.modules["evdev"]
        # _create_device() reads two codes the shared fake does not carry.
        module.ecodes.KEY_COMPOSE = 127
        module.ecodes.REL_HWHEEL = 6

        def make(capabilities, **_kw):
            captured.update(capabilities)
            return FakeDevice()

        module.UInput = make
        from pyguitest.backends import uinput

        with mock.patch("os.path.exists", return_value=False):
            # _udev_settle too, so no host udevadm is spawned from a test.
            with (
                mock.patch("time.sleep"),
                mock.patch.object(uinput, "_udev_settle", return_value=False),
            ):
                uinput.UinputBackend(screen_size=screen_size)
        return dict(captured[module.ecodes.EV_ABS]), module.ecodes

    def test_each_axis_ends_at_the_last_pixel_not_one_past_it(self):
        axes, e = self._declared((1920, 974))
        self.assertEqual(axes[e.ABS_X]["min"], 0)
        self.assertEqual(axes[e.ABS_X]["max"], 1919)
        self.assertEqual(axes[e.ABS_Y]["max"], 973)

    def test_every_pixel_maps_to_itself_through_libinputs_transform(self):
        for size in ((1920, 974), (1920, 1080), (3840, 2160), (800, 600)):
            axes, e = self._declared(size)
            for axis, pixels in ((e.ABS_X, size[0]), (e.ABS_Y, size[1])):
                top = axes[axis]["max"]
                wrong = [
                    p
                    for p in range(pixels)
                    if self._libinput_transform(p, top, pixels) != p
                ]
                self.assertEqual(wrong, [], f"{size} axis {axis}")

    def test_the_old_declaration_really_was_off_by_one(self):
        # What the live measurement showed, reproduced arithmetically: declared
        # 0..1920, pixel 523 lands on 522, and the last pixel is unreachable.
        self.assertEqual(self._libinput_transform(523, 1920, 1920), 522)
        self.assertEqual(self._libinput_transform(1919, 1920, 1920), 1918)


class TestDeclaredKeyCapabilities(unittest.TestCase):
    """KEY_POWER must never be among the keys this device declares.

    Confirmed live (Debian 13, GNOME/Wayland, surviving a reboot): declaring
    it -- even alongside the rest of a complete keyboard range -- makes
    systemd-udevd classify the whole virtual device `power-switch`, which
    (confirmed via `udevadm info`) leaves it without the `seat`/`uaccess`
    tags logind grants an ordinary input device for the active session.
    Without those, Mutter never opens the device at all: every synthetic
    click and keystroke this backend sends is silently dropped, session-wide,
    with no exception anywhere to catch.
    """

    def test_key_power_is_never_declared(self):
        captured = {}
        patcher = fake_evdev()
        patcher.start()
        self.addCleanup(patcher.stop)
        module = sys.modules["evdev"]
        module.ecodes.KEY_COMPOSE = 127
        module.ecodes.REL_HWHEEL = 6
        module.ecodes.KEY_POWER = 116
        # The real evdev.ecodes.keys maps every known code to its name(s);
        # the shared fake leaves it empty (so the keyboard-range sweep this
        # guards is a no-op in every other test here). Populate the full
        # KEY_ESC..KEY_COMPOSE range, KEY_POWER included, so this test
        # actually exercises the exclusion rather than vacuously passing.
        module.ecodes.keys = {code: f"KEY_{code}" for code in range(1, 128)}

        def make(capabilities, **_kw):
            captured.update(capabilities)
            return FakeDevice()

        module.UInput = make
        from pyguitest.backends import uinput

        with mock.patch("os.path.exists", return_value=False):
            # _udev_settle too, so no host udevadm is spawned from a test.
            with (
                mock.patch("time.sleep"),
                mock.patch.object(uinput, "_udev_settle", return_value=False),
            ):
                uinput.UinputBackend(screen_size=(1920, 974))

        declared = captured[module.ecodes.EV_KEY]
        self.assertNotIn(module.ecodes.KEY_POWER, declared)
        # The exclusion is specific to KEY_POWER -- confirm the rest of the
        # swept range (an ordinary key on either side of it) still declares,
        # so this is not just an empty/truncated capability list.
        self.assertIn(module.ecodes.KEY_POWER - 1, declared)
        self.assertIn(module.ecodes.KEY_POWER + 1, declared)


class TestPointer(UinputTestCase):
    def test_absolute_motion_writes_both_axes_then_syncs(self):
        self.gui.move_mouse(1, 1)
        self.device.events.clear()
        self.device.syncs = 0
        self.gui.move_mouse(100, 200)
        codes = [(c, v) for _, c, v in self.device.events]
        self.assertIn((0, 100), codes)  # ABS_X
        self.assertIn((1, 200), codes)  # ABS_Y
        self.assertEqual(self.device.syncs, 1)

    def _motions(self):
        """The (x, y) pairs written, one per sync."""
        xs = [v for _, c, v in self.device.events if c == 0]
        ys = [v for _, c, v in self.device.events if c == 1]
        return list(zip(xs, ys, strict=True))

    def test_a_move_to_the_last_position_steps_aside_first(self):
        # evdev drops a repeated absolute value, so the second call would
        # otherwise be no event at all -- and a compositor that re-picks the
        # surface under the pointer only on motion (Hyprland) would send the
        # click that follows to whatever was there before.
        self.gui.move_mouse(100, 200)
        self.device.events.clear()
        self.device.syncs = 0
        self.gui.move_mouse(100, 200)
        self.assertEqual(self._motions(), [(101, 200), (100, 200)])
        self.assertEqual(self.device.syncs, 2)

    def test_a_move_somewhere_else_is_one_motion(self):
        self.gui.move_mouse(100, 200)
        self.device.events.clear()
        self.gui.move_mouse(100, 201)
        self.assertEqual(self._motions(), [(100, 201)])

    def test_the_first_move_steps_aside_wherever_it_goes(self):
        # An earlier session's device may have left the pointer right there,
        # and to Hyprland a move to where the pointer is counts as none.
        self.gui.move_mouse(100, 200)
        self.assertEqual(self._motions(), [(101, 200), (100, 200)])

    def test_the_first_move_to_the_origin_is_still_a_motion(self):
        # A new device's axes start at the declared value, 0 on both.
        self.gui.move_mouse(0, 0)
        self.assertEqual(self._motions(), [(1, 0), (0, 0)])

    def test_a_repeated_move_at_the_last_column_steps_left(self):
        self.gui.move_mouse(1919, 5)
        self.device.events.clear()
        self.gui.move_mouse(1919, 5)
        self.assertEqual(self._motions(), [(1918, 5), (1919, 5)])

    def test_button_press_and_release(self):
        self.gui.press_button(1)
        self.gui.release_button(1)
        values = [v for _, c, v in self.device.events if c == 272]
        self.assertEqual(values, [1, 0])

    def test_unsupported_button_is_rejected(self):
        with self.assertRaises(ValueError):
            self.gui.press_button(9)

    def test_scroll_uses_a_relative_wheel_axis(self):
        self.gui.scroll(dy=1)
        self.assertEqual(self.device.events[-1], (2, 8, 1))


class TestKeyboard(UinputTestCase):
    def test_key_names_are_normalised(self):
        self.gui.press_key("a")
        self.gui.press_key("KEY_B")
        codes = [c for _, c, _ in self.device.events]
        self.assertEqual(codes, [30, 48])

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(ValueError):
            self.gui.press_key("nonexistent")

    def test_x11_keysym_names_are_accepted(self):
        # press_key/tap_key take the name this package documents -- the X11
        # keysym, which is what KEY_ALIASES resolves to and what X11Backend
        # and the xdotool/wdotool/wtype adapters all expect. Deriving
        # KEY_<NAME> from it works only where evdev happens to agree, so a
        # recorded script replayed on a uinput session died on
        # `gui.tap_key("Return")`.
        for name, code in [
            ("Return", 28),  # KEY_ENTER, not KEY_RETURN
            ("Escape", 1),  # KEY_ESC
            ("Control_L", 29),  # KEY_LEFTCTRL
            ("Shift_R", 54),
            ("ISO_Level3_Shift", 100),  # AltGr is right Alt here
            ("Caps_Lock", 58),
            ("Num_Lock", 69),
            ("Scroll_Lock", 70),
        ]:
            with self.subTest(name=name):
                self.device.events.clear()
                self.gui.press_key(name)
                self.assertEqual(self.device.events[-1][1], code)

    def test_keysyms_that_named_a_real_but_wrong_key_are_corrected(self):
        # The dangerous half: these resolved to a genuine evdev code for the
        # wrong physical key, so they ran cleanly and pressed something else.
        # X11's Next/Prior are Page Down/Up, but KEY_NEXT/KEY_PREVIOUS are
        # media track controls; X11's Print is Print Screen, KEY_PRINT is a
        # printer key.
        for name, code in [("Next", 109), ("Prior", 104), ("Print", 99)]:
            with self.subTest(name=name):
                self.device.events.clear()
                self.gui.press_key(name)
                self.assertEqual(self.device.events[-1][1], code)

    def test_the_documented_page_up_spelling_is_accepted_not_just_prior(self):
        # docs/input.md's own key-name table teaches `Page_Up`/`Page_Down`,
        # and X11 accepts them as aliases for Prior/Next -- so did Windows
        # and macOS, while this backend raised `unknown key name` for the
        # spelling the documentation hands the reader.
        for name, code in [("Page_Up", 104), ("Page_Down", 109)]:
            with self.subTest(name=name):
                self.device.events.clear()
                self.gui.press_key(name)
                self.assertEqual(self.device.events[-1][1], code)

    def test_punctuation_and_keypad_keysyms_are_accepted(self):
        # The same divergence class as Return/Escape, found by asking which
        # keysym names the other backends take that this one refused:
        # evdev spells these LEFTBRACE/DOT/KPPLUS/KP0.
        for name, code in [
            ("bracketleft", 26),
            ("bracketright", 27),
            ("period", 52),
            ("KP_Add", 78),
            ("KP_Subtract", 74),
            ("KP_Multiply", 55),
            ("KP_Divide", 98),
            ("KP_Enter", 96),
            ("KP_Decimal", 83),
            ("KP_Separator", 121),
            ("KP_0", 82),
            ("KP_5", 76),
            ("KP_9", 73),
        ]:
            with self.subTest(name=name):
                self.device.events.clear()
                self.gui.press_key(name)
                self.assertEqual(self.device.events[-1][1], code)

    def test_the_menu_keysym_reaches_the_context_menu_key(self):
        # The same two-spellings-of-one-key split `PRT` had, the other way
        # round: `KEY_ALIASES` already mapped `MNU` to COMPOSE (127), the
        # physical context-menu key, while `_KEYSYM_NAMES` had no `menu`
        # entry -- so `press_key("Menu")` derived KEY_MENU (139) instead, a
        # code outside what this device declares, which the kernel drops
        # without a word. `send_keys("{MNU}")` worked and `press_key("Menu")`
        # silently did nothing.
        from pyguitest.backends import uinput

        self.assertEqual(uinput._KEYSYM_NAMES["menu"], "COMPOSE")
        self.gui.press_key("Menu")
        self.assertEqual(self.device.events[-1][1], 127)  # KEY_COMPOSE

    def test_a_code_this_device_never_declared_is_refused_not_dropped(self):
        # `_keycode` resolves any KEY_* name evdev knows, but the device
        # declares only KEY_ESC..KEY_COMPOSE minus KEY_POWER -- so KEY_F13
        # (183), KEY_MENU (139) and KEY_POWER (116) each resolved to a real
        # code this device cannot emit, and the kernel discarded the write
        # with no error anywhere. A key the mechanism cannot serve is
        # `CapabilityUnsupported`, the same half of `send_keys`'s two-type
        # contract eiinput and macquartz use for a key their keymap or
        # hardware lacks -- not a ValueError, which means the *name* is
        # wrong.
        for name in ("KEY_F13", "KEY_MENU", "KEY_POWER"):
            with self.subTest(name=name):
                with self.assertRaises(CapabilityUnsupported) as caught:
                    self.gui.press_key(name)
                self.assertIn(name, str(caught.exception))
        self.assertEqual(self.device.events, [])

    def test_an_undeclared_code_is_refused_on_release_too(self):
        with self.assertRaises(CapabilityUnsupported):
            self.gui.release_key("KEY_F13")

    def test_sys_req_is_print_screen_like_print(self):
        self.gui.press_key("Sys_Req")
        self.assertEqual(self.device.events[-1][1], 99)  # KEY_SYSRQ

    def test_evdev_names_still_work(self):
        # This backend's own KEY_ALIASES emit evdev spellings, so the keysym
        # table has to be consulted before the KEY_<NAME> fallback, not
        # instead of it.
        for name, code in [("ENTER", 28), ("ESC", 1), ("KEY_TAB", 15)]:
            with self.subTest(name=name):
                self.device.events.clear()
                self.gui.press_key(name)
                self.assertEqual(self.device.events[-1][1], code)

    def test_typing_wraps_capitals_in_shift(self):
        with self.assertWarns(Warning):
            self.gui.type_text("aB")
        codes = [(c, v) for _, c, v in self.device.events]
        self.assertIn((42, 1), codes)  # shift down for 'B'
        self.assertIn((42, 0), codes)  # shift up

    def test_a_write_that_dies_mid_character_does_not_leave_shift_held(self):
        # The device is held open for the whole session, so a write that
        # fails between Shift going down and coming back up leaves Shift
        # logically held in the kernel for every later keystroke: the rest
        # of the run types capitals and symbols with nothing raised to say
        # why. Same invariant Session.drag and send_keys already keep.
        class DyingDevice(FakeDevice):
            def write(self, etype, code, value):
                # Fail on the character's own key-down, after Shift is down.
                if code == 48 and value == 1:  # KEY_B
                    raise OSError(19, "No such device")
                super().write(etype, code, value)

        from pyguitest.backends import uinput

        device = DyingDevice()
        gui = uinput.UinputBackend(screen_size=(1920, 1080), device=device)
        with self.assertWarns(Warning), self.assertRaises(OSError):
            gui.type_text("B")
        self.assertIn((1, 42, 1), device.events)  # Shift pressed
        self.assertIn((1, 42, 0), device.events)  # and released on the way out

    def test_a_failing_key_up_does_not_leave_the_character_held(self):
        """The other half of mid-character: the press landed, the release did not.

        Only Shift was unwound before, so KEY_B stayed down on a device
        held open for the rest of the session -- a stuck character key
        repeats into everything typed afterwards, which is worse than a
        stuck Shift and was not covered by the test above (that one fails
        on the key-*down*, when there is nothing of the character to
        release).
        """

        class DyingOnRelease(FakeDevice):
            # `events` records writes that landed; `attempted` records every
            # call, which is the only way to see a cleanup write whose own
            # failure is suppressed.
            def __init__(self):
                super().__init__()
                self.attempted = []

            def write(self, etype, code, value):
                self.attempted.append((etype, code, value))
                if code == 48 and value == 0:  # KEY_B's own key-up
                    raise OSError(19, "No such device")
                super().write(etype, code, value)

        from pyguitest.backends import uinput

        device = DyingOnRelease()
        gui = uinput.UinputBackend(screen_size=(1920, 1080), device=device)
        with self.assertWarns(Warning), self.assertRaises(OSError):
            gui.type_text("B")
        self.assertIn((1, 48, 1), device.events)  # the character went down
        self.assertIn((1, 42, 0), device.events)  # Shift came back up
        # And the cleanup tried the character's release again rather than
        # leaving it down -- its failure is suppressed, so what is asserted
        # is that it was attempted after the press.
        self.assertGreaterEqual(
            len([e for e in device.attempted if e == (1, 48, 0)]),
            2,
            "the character's key-up was not retried during cleanup",
        )

    def test_a_key_never_pressed_is_not_released_during_cleanup(self):
        """A key-up no client asked for is its own defect.

        When the character's key-*down* is the write that fails, there is
        nothing of it to release, and emitting one anyway would hand every
        client a release for a key that was never pressed.
        """

        class DyingOnPress(FakeDevice):
            def __init__(self):
                super().__init__()
                self.attempted = []

            def write(self, etype, code, value):
                self.attempted.append((etype, code, value))
                if code == 48 and value == 1:
                    raise OSError(19, "No such device")
                super().write(etype, code, value)

        from pyguitest.backends import uinput

        device = DyingOnPress()
        gui = uinput.UinputBackend(screen_size=(1920, 1080), device=device)
        with self.assertWarns(Warning), self.assertRaises(OSError):
            gui.type_text("B")
        self.assertNotIn((1, 48, 0), device.attempted)

    def test_the_original_error_survives_a_failing_shift_release(self):
        # Not a plain `finally`, for Session.drag's reason: when the device
        # is gone, the unwinding release fails too, and the caller must
        # still learn what actually broke rather than "release failed".
        class FullyDeadDevice(FakeDevice):
            def write(self, etype, code, value):
                if code == 48:  # KEY_B: the character, and then everything
                    raise OSError(19, "No such device")
                if self.events and code == 42 and value == 0:
                    raise OSError(5, "Input/output error")
                super().write(etype, code, value)

        from pyguitest.backends import uinput

        device = FullyDeadDevice()
        gui = uinput.UinputBackend(screen_size=(1920, 1080), device=device)
        with self.assertWarns(Warning), self.assertRaises(OSError) as caught:
            gui.type_text("B")
        self.assertEqual(caught.exception.errno, 19)  # the cause, not the cleanup

    def test_typing_is_keymap_unsafe_and_can_be_refused(self):
        # Same trap as ydotool: injection happens below the compositor.
        self.assertFalse(self.gui.keymap_safe)
        with self.assertRaises(PyGUITestError):
            self.gui.type_text("hello", allow_keymap_unsafe=False)

    def test_untypeable_character_is_reported(self):
        with self.assertWarns(Warning):
            with self.assertRaises(PyGUITestError):
                self.gui.type_text("é")


class TestSendKeysMapping(UinputTestCase):
    """The tables send_keys() reads to drive this backend.

    Evdev names, not X11 keysym names -- the point of overriding them at all.
    """

    def test_resolve_char_key_delegates_to_the_type_text_table(self):
        self.assertEqual(self.gui.resolve_char_key("a"), ("A", False))
        self.assertEqual(self.gui.resolve_char_key("A"), ("A", True))
        self.assertEqual(self.gui.resolve_char_key("1"), ("1", False))
        self.assertEqual(self.gui.resolve_char_key("!"), ("1", True))

    def test_both_line_break_characters_are_enter(self):
        # type_text()'s documented contract: `\n` and `\r` each send Enter
        # (x11 says Return, win32 says VK_RETURN); this table raising on
        # `\r` made a CRLF-bearing text replay everywhere except here, and
        # a CRLF still arrives as two Returns, exactly as documented.
        self.assertEqual(self.gui.resolve_char_key("\n"), ("ENTER", False))
        self.assertEqual(self.gui.resolve_char_key("\r"), ("ENTER", False))

    def test_modifier_keys_are_evdev_names(self):
        self.assertEqual(
            self.gui.MODIFIER_KEYS,
            {
                "^": "LEFTCTRL",
                "%": "LEFTALT",
                "+": "LEFTSHIFT",
                "#": "LEFTMETA",
                "&": "RIGHTALT",
            },
        )

    def test_key_aliases_are_evdev_names(self):
        self.assertEqual(self.gui.KEY_ALIASES["BAC"], "BACKSPACE")
        self.assertEqual(self.gui.KEY_ALIASES["ENT"], "ENTER")
        self.assertEqual(self.gui.KEY_ALIASES["TAB"], "TAB")
        self.assertEqual(self.gui.KEY_ALIASES["F1"], "F1")

    def test_uncertain_aliases_are_left_out_rather_than_guessed(self):
        # BRE(ak)/CAN(cel)/HEL(p) have no settled evdev key on a standard
        # keyboard; send_keys should raise for them here, not press the
        # wrong thing.
        for name in ("BRE", "CAN", "HEL"):
            with self.subTest(name=name):
                self.assertNotIn(name, self.gui.KEY_ALIASES)

    def test_prt_reaches_the_same_key_as_the_keysym_spelling(self):
        # PRT used to sit in the list above, while `_KEYSYMS` already mapped
        # `print` -> SYSRQ -- so `press_key("Print")` pressed Print Screen
        # and `send_keys("{PRT}")` raised, two spellings of one key
        # disagreeing on one backend. SYSRQ (99) is Print Screen; KEY_PRINT
        # (210) is a printer key, which is the wrong-key trap this module's
        # own docstring records.
        from pyguitest.backends import uinput

        self.assertEqual(self.gui.KEY_ALIASES["PRT"], "SYSRQ")
        self.assertEqual(uinput._KEYSYM_NAMES["print"], "SYSRQ")


class TestLifecycle(UinputTestCase):
    def test_capabilities(self):
        for cap in (
            Capability.POINTER_MOVE,
            Capability.KEY_EVENT,
            Capability.TEXT_ENTRY,
        ):
            self.assertIn(cap, self.gui.capabilities)
        self.assertNotIn(Capability.WINDOW_LIST, self.gui.capabilities)

    def test_close_releases_the_device(self):
        self.gui.close()
        self.assertTrue(self.device.closed)


class TestDeviceReadiness(unittest.TestCase):
    """Creation waits for both halves: udev settled, then the consumer.

    `udevadm settle` only empties udev's queue; the compositor still has to
    notice the new device and open it, and nothing announces when it has.
    The fixed sleep is the only cover that second half has ever had, so a
    clean settle must not skip it -- skipping it is how the session's first
    injected event silently vanished on CodeRabbit's reading of 0.39.0's
    settle change, and this pins the repair.
    """

    def _create(self, settle_result):
        patcher = fake_evdev()
        patcher.start()
        self.addCleanup(patcher.stop)
        module = sys.modules["evdev"]
        module.ecodes.KEY_COMPOSE = 127
        module.ecodes.REL_HWHEEL = 6
        module.UInput = lambda *_a, **_kw: FakeDevice()
        from pyguitest.backends import uinput

        with mock.patch("os.path.exists", return_value=False):
            with (
                mock.patch("time.sleep") as slept,
                mock.patch.object(
                    uinput, "_udev_settle", return_value=settle_result
                ) as settled,
            ):
                uinput.UinputBackend(screen_size=(1920, 1080))
        return settled, slept, uinput

    def test_a_clean_settle_still_waits_for_the_consumer(self):
        settled, slept, uinput = self._create(settle_result=True)
        settled.assert_called_once()
        slept.assert_called_once_with(uinput._CONSUMER_DELAY)

    def test_no_udevadm_still_waits_the_same_delay(self):
        settled, slept, uinput = self._create(settle_result=False)
        settled.assert_called_once()
        slept.assert_called_once_with(uinput._CONSUMER_DELAY)


class TestUnavailable(unittest.TestCase):
    def test_missing_evdev_refuses_with_an_install_hint(self):
        from pyguitest.backends import uinput

        with mock.patch.object(uinput, "_evdev", return_value=None):
            self.assertFalse(uinput.available())
            with self.assertRaises(BackendUnavailable) as ctx:
                uinput.UinputBackend()
            self.assertIn("pyguitest[uinput]", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
