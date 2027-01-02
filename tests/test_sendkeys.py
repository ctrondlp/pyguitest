"""send_keys(): the ported X11::GUITest SendKeys grammar.

Exercised against a RecordingBackend rather than a real one, since the
grammar itself -- modifiers, grouping, {} aliases, repeats, PAUSE -- is
backend-independent logic sitting on top of press_key/release_key/wait.
"""

import dataclasses
import unittest
from unittest import mock

import pyguitest
from pyguitest.backends.base import GUIBackend
from pyguitest.capabilities import Capability, CapabilitySet
from pyguitest.session import Compositor


class RecordingBackend(GUIBackend):
    """Records every key event in order, instead of touching a display."""

    name = "recording"

    def __init__(self):
        """Start with no recorded events."""
        self.events = []

    @property
    def capabilities(self):
        """What a keyboard-only fake backend can do."""
        return CapabilitySet({Capability.KEY_EVENT, Capability.TEXT_ENTRY})

    def press_key(self, key):
        """Record a press."""
        self.events.append(("press", key))

    def release_key(self, key):
        """Record a release."""
        self.events.append(("release", key))

    def type_text(self, text, delay=0.0, allow_keymap_unsafe=True):
        """Record a type_text call; send_keys should never reach this."""
        self.events.append(("type", text))


def session():
    """A Session over a fresh RecordingBackend.

    Never on KWin, wherever the suite runs: there `send_keys` waits before a
    modifier, and these tests count the sleeps.
    """
    environment = dataclasses.replace(pyguitest.detect(), compositor=Compositor.OTHER)
    return pyguitest.Session(RecordingBackend(), environment)


def tap(name):
    """The (press, release) pair send_keys emits for one key."""
    return [("press", name), ("release", name)]


class TestPlainText(unittest.TestCase):
    def test_lowercase_letters_need_no_shift(self):
        gui = session()
        gui.send_keys("abc")
        self.assertEqual(gui.backend.events, tap("a") + tap("b") + tap("c"))

    def test_uppercase_letter_gets_an_automatic_shift(self):
        gui = session()
        gui.send_keys("A")
        self.assertEqual(
            gui.backend.events,
            [("press", "Shift_L")] + tap("a") + [("release", "Shift_L")],
        )

    def test_tilde_and_newline_both_mean_enter(self):
        for keys in ("~", "\n"):
            with self.subTest(keys=keys):
                gui = session()
                gui.send_keys(keys)
                self.assertEqual(gui.backend.events, tap("Return"))

    def test_tab_character(self):
        gui = session()
        gui.send_keys("\t")
        self.assertEqual(gui.backend.events, tap("Tab"))


class TestModifiers(unittest.TestCase):
    def test_lone_modifier_is_pressed_and_released_alone(self):
        gui = session()
        gui.send_keys("+")
        self.assertEqual(gui.backend.events, tap("Shift_L"))

    def test_modifier_without_parens_does_not_combine_with_what_follows(self):
        # Faithful to X11::GUITest: a modifier only combines with a group.
        gui = session()
        gui.send_keys("^a")
        self.assertEqual(gui.backend.events, tap("Control_L") + tap("a"))

    def test_alt_f_then_plain_q(self):
        gui = session()
        gui.send_keys("%(f)q")
        self.assertEqual(
            gui.backend.events,
            [("press", "Alt_L")] + tap("f") + [("release", "Alt_L")] + tap("q"),
        )

    def test_hash_holds_the_super_key_not_meta(self):
        # `#` is the Super/Windows key on every backend. It used to map to
        # `Meta_L`, which a default XKB keymap binds to level 2 of the
        # *Alt* key -- so `#(e)` through x11/eiinput/xdotool pressed Alt+E
        # while uinput, ydotool, wtype, win32 and macquartz all pressed the
        # OS key: one recorded Super chord, two different gestures. The
        # literal Meta keysyms keep their explicit route: `{LMA}`/`{RMA}`.
        gui = session()
        gui.send_keys("#(e)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Super_L")] + tap("e") + [("release", "Super_L")],
        )
        gui = session()
        gui.send_keys("{LMA}")
        self.assertEqual(gui.backend.events, tap("Meta_L"))

    def test_uppercase_via_held_shift(self):
        gui = session()
        gui.send_keys("+(abc)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Shift_L")]
            + tap("a")
            + tap("b")
            + tap("c")
            + [("release", "Shift_L")],
        )

    def test_nested_groups_combine_and_release_together(self):
        gui = session()
        gui.send_keys("^(+(l))")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L"), ("press", "Shift_L")]
            + tap("l")
            + [("release", "Shift_L"), ("release", "Control_L")],
        )

    def test_an_inner_group_closing_keeps_the_outer_modifier_held(self):
        # The case the test above cannot show: with nothing between the two
        # `)`, releasing everything early looks identical to releasing one
        # group. Put a key after the inner `)` and the difference is the
        # whole meaning of the chord -- `^(+(l)x)` is Ctrl+Shift+l then
        # Ctrl+x, and a flat release tapped `x` with nothing held at all.
        gui = session()
        gui.send_keys("^(+(l)x)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L"), ("press", "Shift_L")]
            + tap("l")
            + [("release", "Shift_L")]
            + tap("x")
            + [("release", "Control_L")],
        )

    def test_the_same_modifier_nested_is_pressed_once_and_held_throughout(self):
        """`^(^(a)b)` -- the case where both groups want the same modifier.

        The inner `)` used to release Control while the outer group was
        still open, so `b` was tapped with nothing held: the one shape
        where "release what this group added" and "release what is no
        longer wanted" differ. Control is also pressed once rather than
        twice -- a second key-down for a key already held is what
        autorepeat looks like to anything watching the stream.
        """
        gui = session()
        gui.send_keys("^(^(a)b)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L")] + tap("a") + tap("b") + [("release", "Control_L")],
        )

    def test_the_same_modifier_nested_three_deep_is_still_pressed_once(self):
        gui = session()
        gui.send_keys("+(+(+(a)b)c)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Shift_L")]
            + tap("a")
            + tap("b")
            + tap("c")
            + [("release", "Shift_L")],
        )

    def test_three_deep_groups_unwind_one_at_a_time(self):
        gui = session()
        gui.send_keys("^(%(+(a)b)c)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L"), ("press", "Alt_L"), ("press", "Shift_L")]
            + tap("a")
            + [("release", "Shift_L")]
            + tap("b")
            + [("release", "Alt_L")]
            + tap("c")
            + [("release", "Control_L")],
        )

    def test_an_unmatched_close_paren_still_releases_everything(self):
        # Tolerated before groups were tracked separately, so it stays
        # tolerated: a script relying on it does not gain a new ValueError.
        gui = session()
        gui.send_keys("^(a))")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L")] + tap("a") + [("release", "Control_L")],
        )

    def test_sequential_groups(self):
        gui = session()
        gui.send_keys("%(fa)^(m)")
        self.assertEqual(
            gui.backend.events,
            [("press", "Alt_L")]
            + tap("f")
            + tap("a")
            + [("release", "Alt_L"), ("press", "Control_L")]
            + tap("m")
            + [("release", "Control_L")],
        )

    def test_exception_mid_group_still_releases_the_held_modifier(self):
        # "\x01" resolves to nothing in resolve_char_key's ASCII table, so
        # this raises with Control_L already held -- before the fix, the
        # ValueError propagated straight out of send() and nothing left in
        # that call ever released it.
        gui = session()
        with self.assertRaises(ValueError):
            gui.send_keys("^(\x01)")
        self.assertEqual(
            gui.backend.events, [("press", "Control_L"), ("release", "Control_L")]
        )

    def test_unterminated_group_still_releases_the_held_modifier(self):
        # No closing ")" at all -- not an exception, just malformed input
        # that leaves `grouped` true when the string runs out.
        gui = session()
        gui.send_keys("^(a")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L")] + tap("a") + [("release", "Control_L")],
        )


class TestBraceSets(unittest.TestCase):
    def test_abbreviated_alias(self):
        gui = session()
        gui.send_keys("{BAC}")
        self.assertEqual(gui.backend.events, tap("BackSpace"))

    def test_unabbreviated_name_passes_through(self):
        gui = session()
        gui.send_keys("{BackSpace}")
        self.assertEqual(gui.backend.events, tap("BackSpace"))

    def test_alias_lookup_is_case_insensitive(self):
        gui = session()
        gui.send_keys("{bac}")
        self.assertEqual(gui.backend.events, tap("BackSpace"))

    def test_multiple_keys_in_one_brace_set(self):
        gui = session()
        gui.send_keys("{F1 F2 F3}")
        self.assertEqual(gui.backend.events, tap("F1") + tap("F2") + tap("F3"))

    def test_repeat_count(self):
        gui = session()
        gui.send_keys("{TAB 3}")
        self.assertEqual(gui.backend.events, tap("Tab") * 3)

    def test_repeat_count_after_a_literal_character(self):
        gui = session()
        gui.send_keys("{SPC 3 a b c}")
        self.assertEqual(
            gui.backend.events, tap("space") * 3 + tap("a") + tap("b") + tap("c")
        )

    def test_pause_sleeps_milliseconds(self):
        gui = session()
        with mock.patch("time.sleep") as sleep:
            gui.send_keys("{PAUSE 500}")
        sleep.assert_called_once_with(0.5)
        self.assertEqual(gui.backend.events, [])

    def test_quote_a_special_character(self):
        gui = session()
        gui.send_keys("{{}")
        self.assertEqual(
            gui.backend.events,
            [("press", "Shift_L")] + tap("bracketleft") + [("release", "Shift_L")],
        )

    def test_doubled_closing_brace_quotes_a_literal_brace(self):
        gui = session()
        gui.send_keys("{}}")
        self.assertEqual(
            gui.backend.events,
            [("press", "Shift_L")] + tap("bracketright") + [("release", "Shift_L")],
        )

    def test_a_literal_brace_after_a_named_token_is_typed_not_swallowed(self):
        # The `{}}` escape belongs to an *empty* pair alone. Applied after
        # any token, the absorbed `}` turned "{TAB}}" -- Tab, then a typed
        # closing brace, both halves valid grammar -- into the unknown key
        # name "TAB}", a ValueError that blamed the caller for a
        # well-formed string.
        gui = session()
        gui.send_keys("{TAB}}")
        self.assertEqual(
            gui.backend.events,
            tap("Tab")
            + [("press", "Shift_L")]
            + tap("bracketright")
            + [("release", "Shift_L")],
        )

    def test_a_literal_brace_after_a_repeat_count_is_typed_too(self):
        gui = session()
        gui.send_keys("{TAB 2}}")
        self.assertEqual(
            gui.backend.events,
            tap("Tab") * 2
            + [("press", "Shift_L")]
            + tap("bracketright")
            + [("release", "Shift_L")],
        )

    def test_shift_held_by_an_outer_group_is_not_re_added(self):
        gui = session()
        gui.send_keys("+({a b c})")
        self.assertEqual(
            gui.backend.events,
            [("press", "Shift_L")]
            + tap("a")
            + tap("b")
            + tap("c")
            + [("release", "Shift_L")],
        )

    def test_unterminated_brace_raises(self):
        gui = session()
        with self.assertRaises(ValueError):
            gui.send_keys("{TAB")

    def test_empty_brace_raises(self):
        gui = session()
        with self.assertRaises(ValueError):
            gui.send_keys("{}")

    def test_repeat_count_with_nothing_before_it_raises(self):
        gui = session()
        with self.assertRaises(ValueError):
            gui.send_keys("{3}")

    def test_zero_repeat_count_raises(self):
        gui = session()
        with self.assertRaises(ValueError):
            gui.send_keys("{TAB 0}")


class TestDocumentedGrammarEdges(unittest.TestCase):
    """The shapes `Session.send_keys`'s docstring promises, pinned.

    Each of these is now stated in the reference, and none of them had a
    test: the parser could change and the documentation would quietly
    become wrong. They are odd shapes rather than ones anybody writes on
    purpose, which is exactly why nothing would notice.
    """

    def test_a_bare_group_with_no_modifier_groups_nothing(self):
        gui = session()
        gui.send_keys("(ab)")
        self.assertEqual(gui.backend.events, tap("a") + tap("b"))

    def test_an_unmatched_close_paren_is_tolerated(self):
        gui = session()
        gui.send_keys("a)b")
        self.assertEqual(gui.backend.events, tap("a") + tap("b"))

    def test_an_unmatched_close_paren_releases_what_is_held(self):
        """It lets go of the modifier rather than carrying it onward."""
        gui = session()
        gui.send_keys("^(a)b)c")
        self.assertEqual(
            gui.backend.events,
            [("press", "Control_L")]
            + tap("a")
            + [("release", "Control_L")]
            + tap("b")
            + tap("c"),
        )

    def test_a_repeat_count_works_on_a_literal_character(self):
        gui = session()
        gui.send_keys("{a 3}")
        self.assertEqual(gui.backend.events, tap("a") * 3)

    def test_a_non_positive_repeat_count_is_refused(self):
        for keys in ("{a 0}", "{a -1}"):
            with self.subTest(keys=keys):
                gui = session()
                with self.assertRaises(ValueError):
                    gui.send_keys(keys)

    def test_pause_may_share_a_brace_with_keys(self):
        gui = session()
        with mock.patch.object(pyguitest.Session, "wait") as waited:
            gui.send_keys("{TAB PAUSE 100}")
        self.assertEqual(gui.backend.events, tap("Tab"))
        waited.assert_called_once_with(0.1)

    def test_a_zero_pause_is_a_legal_no_op(self):
        """Legal, and it does not even reach `wait`."""
        gui = session()
        with mock.patch.object(pyguitest.Session, "wait") as waited:
            gui.send_keys("{PAUSE 0}")
        self.assertEqual(gui.backend.events, [])
        waited.assert_not_called()

    def test_a_negative_pause_is_refused(self):
        """Or it would reach `wait` with a negative number of seconds.

        Reachable only since a signed token began counting as numeric: a
        `-5` used to be rejected one branch earlier, as a key name that is
        not a number of milliseconds.
        """
        gui = session()
        with mock.patch.object(pyguitest.Session, "wait") as waited:
            with self.assertRaises(ValueError):
                gui.send_keys("{PAUSE -5}")
        waited.assert_not_called()

    def test_a_negative_repeat_count_is_a_count_not_a_key_name(self):
        """`isdigit()` is False for "-1", which hid this for a long time.

        The token fell through to the key-name branch and was pressed as a
        key called "-1" -- surfacing from a real backend as `unknown key
        name '-1'`, blaming the key vocabulary for a malformed count, and
        leaving the "non-positive" guard reachable only by a literal zero.
        """
        gui = session()
        with self.assertRaises(ValueError) as caught:
            gui.send_keys("{a -1}")
        self.assertIn("repeat count", str(caught.exception))
        self.assertEqual(gui.backend.events, tap("a"))

    def test_pause_without_a_number_is_refused(self):
        for keys in ("{PAUSE}", "{PAUSE TAB}"):
            with self.subTest(keys=keys):
                gui = session()
                with self.assertRaises(ValueError):
                    gui.send_keys(keys)

    def test_carriage_return_is_enter(self):
        r"""A carriage return is Enter, like `~` and `\n`.

        Which is why quote_for_type sends two Returns for a CRLF.
        """
        gui = session()
        gui.send_keys("\r")
        self.assertEqual(gui.backend.events, tap("Return"))


class TestCombination(unittest.TestCase):
    def test_the_module_docstrings_own_example(self):
        gui = session()
        with mock.patch("time.sleep") as sleep:
            gui.send_keys("abc+(abc){TAB PAUSE 500}")
        self.assertEqual(
            gui.backend.events,
            tap("a")
            + tap("b")
            + tap("c")
            + [("press", "Shift_L")]
            + tap("a")
            + tap("b")
            + tap("c")
            + [("release", "Shift_L")]
            + tap("Tab"),
        )
        sleep.assert_called_once_with(0.5)

    def test_never_falls_back_to_type_text(self):
        gui = session()
        gui.send_keys("Hello, how are you?\n")
        self.assertNotIn("type", [kind for kind, _ in gui.backend.events])


class TestUnwinding(unittest.TestCase):
    """A send that dies must not leave keys held or mask its own cause."""

    def test_a_failing_tap_still_releases_the_automatic_shift(self):
        # The auto-Shift of a shifted literal is not in `held`, so send()'s
        # own cleanup cannot release it -- press_literal has to pair it
        # even when the tap raises, or Shift outlives the script on the
        # real keyboard, silently shift-modifying everything typed next.
        class TapDies(RecordingBackend):
            def press_key(self, key):
                if key != "Shift_L":
                    raise pyguitest.PyGUITestError("backend died on the tap")
                super().press_key(key)

        gui = pyguitest.Session(TapDies(), pyguitest.detect())
        with self.assertRaises(pyguitest.PyGUITestError) as caught:
            gui.send_keys("A")
        self.assertEqual(str(caught.exception), "backend died on the tap")
        self.assertEqual(gui.backend.events[-1], ("release", "Shift_L"))

    def test_a_failing_cleanup_release_does_not_mask_the_cause(self):
        # A chord that died usually means the backend died, so the cleanup
        # release of the held modifier fails too -- and the caller must
        # still see which keystroke never arrived, not "release failed".
        class DiesMidChord(RecordingBackend):
            def __init__(self):
                super().__init__()
                self.presses = 0

            def press_key(self, key):
                self.presses += 1
                if self.presses > 1:
                    raise pyguitest.PyGUITestError("the backend died mid-chord")
                super().press_key(key)

            def release_key(self, key):
                raise pyguitest.PyGUITestError("release failed")

        gui = pyguitest.Session(DiesMidChord(), pyguitest.detect())
        with self.assertRaises(pyguitest.PyGUITestError) as caught:
            gui.send_keys("^(s)")
        self.assertEqual(str(caught.exception), "the backend died mid-chord")


class TestQuoteForType(unittest.TestCase):
    def test_meta_is_now_escaped(self):
        # Regression: X11::GUITest's QuoteStringForSendKeys omitted # despite
        # it being a modifier there too -- a literal # slipped through
        # unescaped. quote_for_type fixes that.
        self.assertEqual(pyguitest.quote_for_type("#"), "{#}")

    def test_a_carriage_return_round_trips(self):
        # quote_for_type promises send_keys(quote_for_type(text)) sends
        # `text` literally, with `&` as the single documented exception.
        # `\r` is not send_keys syntax, so it passed through unescaped --
        # and then raised ValueError("no static key mapping"), because the
        # shared character table had `\n` and `\t` and not `\r`. Any text
        # with Windows line endings hit it.
        gui = session()
        gui.send_keys(pyguitest.quote_for_type("a\rb"))
        self.assertEqual(gui.backend.events, tap("a") + tap("Return") + tap("b"))

    def test_a_crlf_sends_two_returns_rather_than_swallowing_one(self):
        # Both characters are line endings; dropping one would be a silent
        # edit of the caller's own text.
        gui = session()
        gui.send_keys(pyguitest.quote_for_type("\r\n"))
        self.assertEqual(gui.backend.events, tap("Return") + tap("Return"))

    def test_altgr_is_deliberately_left_unescaped(self):
        # Matches upstream: & is the one modifier this helper does not quote.
        self.assertEqual(pyguitest.quote_for_type("&"), "&")

    def test_the_documented_escape_for_altgr_types_a_literal_ampersand(self):
        # The docstring tells callers to write {&} by hand; that spelling
        # has to reach the screen as the character itself, with no modifier.
        gui = session()
        gui.send_keys("{&}")

        name, needs_shift = gui.backend.resolve_char_key("&")
        expected = [("press", "Shift_L")] if needs_shift else []
        expected += tap(name)
        expected += [("release", "Shift_L")] if needs_shift else []
        self.assertEqual(gui.backend.events, expected)

    def test_a_sigil_the_backend_has_no_key_for_is_refused_not_typed(self):
        # What the modifier table in docs/api.md states for `&` on macOS, and
        # the behaviour it used to get wrong: falling through to the
        # character tables typed a literal ampersand (it is shift-7 there)
        # and reported success, turning a chord into an edit of whatever had
        # focus. macquartz's own table is the real case -- it offers ^%+#
        # and no `&` -- so the test drives that table rather than inventing
        # one, and asserts nothing reached the keyboard.
        from pyguitest.backends.macquartz import MacquartzBackend

        backend = RecordingBackend()
        backend.MODIFIER_KEYS = MacquartzBackend.MODIFIER_KEYS
        gui = pyguitest.Session(backend, pyguitest.detect())

        with self.assertRaises(pyguitest.CapabilityUnsupported) as caught:
            gui.send_keys("&(q)")
        self.assertIn("no key for", str(caught.exception))
        self.assertEqual(backend.events, [])

    def test_the_escape_cannot_be_fed_through_the_helper(self):
        # Why the docstring's order matters: braces are escaped too, so
        # quoting "{&}" hands back "{{}&{}}" -- a literal brace, a live AltGr
        # modifier, a literal brace. Documented as the wrong way round once.
        self.assertEqual(pyguitest.quote_for_type("{&}"), "{{}&{}}")

    def test_the_documented_recipe_types_the_ampersand_literally(self):
        # quote_for_type(text).replace("&", "{&}") -- the order the docstring
        # gives. Every character must arrive as itself, modifying nothing.
        gui = session()
        gui.send_keys(pyguitest.quote_for_type("a&b").replace("&", "{&}"))

        backend = RecordingBackend()
        expected = []
        for char in "a&b":
            name, needs_shift = backend.resolve_char_key(char)
            if needs_shift:
                expected += [("press", "Shift_L")]
            expected += tap(name)
            if needs_shift:
                expected += [("release", "Shift_L")]
        self.assertEqual(gui.backend.events, expected)

    def test_round_trips_through_send_keys_as_literal_text(self):
        # Every character that needs quoting also has a static key mapping,
        # so quote_for_type's output is fully consumable -- none of it is
        # read back as a modifier or a group.
        text = "Hello: ~%^(){}+#"
        gui = session()
        gui.send_keys(pyguitest.quote_for_type(text))

        backend = RecordingBackend()
        expected = []
        for char in text:
            name, needs_shift = backend.resolve_char_key(char)
            if needs_shift:
                expected += [("press", "Shift_L")]
            expected += tap(name)
            if needs_shift:
                expected += [("release", "Shift_L")]
        self.assertEqual(gui.backend.events, expected)


class TestYdotoolIntegration(unittest.TestCase):
    """send_keys() wired to a real backend, not just the fake.

    ydotool is the one whose key-name vocabulary genuinely differs (numeric
    evdev codes), so it is the case most likely to break silently.
    """

    def _session(self):
        from pyguitest import tools
        from pyguitest.backends.input import ToolInputBackend

        class Recorder:
            def __init__(self):
                self.calls = []

            def __call__(self, argv):
                self.calls.append(argv)
                return argv

        by_name = {t.name: t for t in tools.INPUT_TOOLS}
        runner = Recorder()
        backend = ToolInputBackend(by_name["ydotool"], runner=runner)
        return pyguitest.Session(backend, pyguitest.detect()), runner

    def test_ctrl_c_uses_numeric_evdev_codes(self):
        gui, runner = self._session()
        gui.send_keys("^(c)")
        self.assertEqual(
            runner.calls,
            [
                ["ydotool", "key", "29:1"],  # KEY_LEFTCTRL down
                ["ydotool", "key", "46:1"],  # KEY_C down
                ["ydotool", "key", "46:0"],  # KEY_C up
                ["ydotool", "key", "29:0"],  # KEY_LEFTCTRL up
            ],
        )

    def test_named_key_uses_numeric_code_not_x11_name(self):
        gui, runner = self._session()
        gui.send_keys("{BAC}")
        self.assertEqual(
            runner.calls,
            [["ydotool", "key", "14:1"], ["ydotool", "key", "14:0"]],
        )


if __name__ == "__main__":
    unittest.main()
