"""CLI input adapters: the command built, and what a failure does.

Command construction is checked closely because the tools disagree about
flags, and the rest is honesty: an adapter that cannot do something has to
say so rather than appear to have tried.
"""

import string
import subprocess
import unittest
import warnings
from unittest import mock

import pyguitest
from pyguitest import tools
from pyguitest.backends.input import _WTYPE_SHIFTED, KeymapWarning, ToolInputBackend
from pyguitest.capabilities import Capability
from pyguitest.errors import BackendUnavailable, CapabilityUnsupported, PyGUITestError

BY_NAME = {t.name: t for t in tools.INPUT_TOOLS}


class Recorder:
    """Stands in for subprocess.run so argv can be asserted without a session."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        return argv


class TestCommandConstruction(unittest.TestCase):
    def _backend(self, name):
        self.runner = Recorder()
        return ToolInputBackend(BY_NAME[name], runner=self.runner)

    def test_wdotool_is_xdotool_compatible(self):
        gui = self._backend("wdotool")
        gui.move_mouse(100, 200)
        gui.press_button(1)
        gui.type_text("hello")
        self.assertEqual(
            self.runner.calls,
            [
                ["wdotool", "mousemove", "--", "100", "200"],
                ["wdotool", "mousedown", "1"],
                # --delay 0 is explicit: with no flag, the tool applies its
                # own 12ms-per-key default in place of the documented 0.
                ["wdotool", "type", "--delay", "0", "--", "hello"],
            ],
        )

    def test_type_uses_a_double_dash_so_text_is_never_read_as_flags(self):
        gui = self._backend("wdotool")
        gui.type_text("--version")
        self.assertEqual(
            self.runner.calls[0],
            ["wdotool", "type", "--delay", "0", "--", "--version"],
        )

    def test_ydotool_uses_evdev_button_codes_not_x11_numbers(self):
        gui = self._backend("ydotool")
        gui.press_button(1)
        gui.release_button(1)
        # 0x40 is press, 0x80 release; left button is evdev 0x00.
        self.assertEqual(self.runner.calls[0], ["ydotool", "click", "0x40"])
        self.assertEqual(self.runner.calls[1], ["ydotool", "click", "0x80"])

    def test_ydotool_all_three_buttons_map_correctly(self):
        # Regression: middle and right were swapped -- X11 button 2 (middle)
        # went to ydotool's 0x01 (RIGHT), and button 3 (right) to 0x02
        # (MIDDLE). A test asserting only button 1 passed under either table.
        gui = self._backend("ydotool")
        gui.press_button(1)
        gui.press_button(2)
        gui.press_button(3)
        self.assertEqual(
            self.runner.calls,
            [
                ["ydotool", "click", "0x40"],  # left
                ["ydotool", "click", "0x42"],  # middle
                ["ydotool", "click", "0x41"],  # right
            ],
        )

    def test_ydotool_unmapped_button_is_a_typed_error(self):
        gui = self._backend("ydotool")
        with self.assertRaises(CapabilityUnsupported):
            gui.press_button(4)

    def test_ydotool_refuses_text_it_would_leave_out(self):
        gui = self._backend("ydotool")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for text in ("caf\u00e9", "\u20ac5"):
                with self.subTest(text=text), self.assertRaises(ValueError):
                    gui.type_text(text)
            self.assertEqual(self.runner.calls, [])
            gui.type_text("".join(map(chr, range(32, 127))) + "\n\t")
        self.assertEqual(len(self.runner.calls), 1)

    def test_ydotool_absolute_motion(self):
        gui = self._backend("ydotool")
        gui.move_mouse(5, 6)
        self.assertIn("--absolute", self.runner.calls[0])

    def test_scroll_honours_magnitude_on_both_axes(self):
        gui = self._backend("wdotool")
        gui.scroll(dx=2, dy=3)
        self.assertEqual(
            self.runner.calls[0],
            ["wdotool", "click", "--repeat", "3", "4", "click", "--repeat", "2", "7"],
        )

    def test_pure_horizontal_scroll_touches_no_vertical_button(self):
        gui = self._backend("xdotool")
        gui.scroll(dx=-1)
        self.assertEqual(
            self.runner.calls[0], ["xdotool", "click", "--repeat", "1", "6"]
        )

    def test_scroll_with_nothing_to_do_runs_no_command(self):
        gui = self._backend("wdotool")
        gui.scroll()
        self.assertEqual(self.runner.calls, [])


class TestSendKeysMapping(unittest.TestCase):
    """The tables send_keys() reads from ToolInputBackend.

    xdotool/wdotool/wtype share GUIBackend's X11-keysym-name defaults
    unmodified; ydotool alone needs numeric evdev codes, chosen per instance
    since it depends on which tool this backend wraps.
    """

    def _backend(self, name):
        return ToolInputBackend(BY_NAME[name], runner=Recorder())

    def test_xdotool_like_tools_use_the_x11_keysym_defaults(self):
        for name in ("xdotool", "wdotool", "wtype"):
            with self.subTest(tool=name):
                gui = self._backend(name)
                self.assertEqual(gui.MODIFIER_KEYS["^"], "Control_L")
                self.assertEqual(gui.KEY_ALIASES["BAC"], "BackSpace")
                self.assertEqual(gui.resolve_char_key("A"), ("a", True))

    def test_ydotool_uses_numeric_evdev_codes(self):
        gui = self._backend("ydotool")
        self.assertEqual(
            gui.MODIFIER_KEYS,
            {"^": "29", "%": "56", "+": "42", "#": "125", "&": "100"},
        )
        self.assertEqual(gui.KEY_ALIASES["BAC"], "14")
        self.assertEqual(gui.KEY_ALIASES["ENT"], "28")
        self.assertEqual(gui.KEY_ALIASES["F1"], "59")

    def test_ydotool_resolves_characters_to_numeric_codes(self):
        gui = self._backend("ydotool")
        self.assertEqual(gui.resolve_char_key("a"), ("30", False))
        self.assertEqual(gui.resolve_char_key("A"), ("30", True))
        self.assertEqual(gui.resolve_char_key("1"), ("02", False))
        self.assertEqual(gui.resolve_char_key("!"), ("02", True))

    def test_ydotool_sends_enter_for_both_newline_spellings(self):
        # \n and \r both send Enter -- the contract base.py, x11 and uinput
        # already state in their own tables. Without \r here, send_keys on
        # CRLF text (quote_for_type passes \r through untouched) raised
        # ValueError mid-string on this backend alone, leaving the text
        # half-typed where every other backend typed Enter.
        gui = self._backend("ydotool")
        self.assertEqual(gui.resolve_char_key("\n"), ("28", False))
        self.assertEqual(gui.resolve_char_key("\r"), ("28", False))

    def test_ydotool_uncertain_aliases_are_left_out(self):
        gui = self._backend("ydotool")
        for name in ("BRE", "CAN", "HEL", "PRT"):
            with self.subTest(name=name):
                self.assertNotIn(name, gui.KEY_ALIASES)


class TestCapabilityHonesty(unittest.TestCase):
    def test_wtype_advertises_no_pointer_capabilities(self):
        gui = ToolInputBackend(BY_NAME["wtype"], runner=Recorder())
        self.assertIn(Capability.TEXT_ENTRY, gui.capabilities)
        self.assertNotIn(Capability.POINTER_MOVE, gui.capabilities)
        with self.assertRaises(CapabilityUnsupported):
            gui.move_mouse(1, 1)

    def test_unmapped_tool_is_refused_rather_than_half_working(self):
        fake = tools.ExternalTool("some-future-tool", frozenset())
        with self.assertRaises(BackendUnavailable):
            ToolInputBackend(fake)


class TestWtypeModifierBatching(unittest.TestCase):
    """wtype batches a held chord into one invocation instead of one per key.

    Found live on COSMIC: send_keys("^(a)") issued as three separate wtype
    processes (press Control_L, tap a, release Control_L) typed a plain "a"
    and selected nothing, because wtype's own man page says held modifiers
    "get released automatically once the program terminates" -- the first
    process was long gone before the second even started. Every other tool
    here holds state outside the CLI process (the X server for xdotool, a
    uinput device for ydotool), so only wtype needs this.
    """

    LAST = ("-p", "VoidSymbol")
    """GTK3 cannot see the last key of the keymap wtype uploads, so every
    invocation ends with one nobody needs. Without it Return, the arrows and
    Ctrl+C did nothing in a GTK3 application on Hyprland."""

    def _backend(self):
        self.runner = Recorder()
        return ToolInputBackend(BY_NAME["wtype"], runner=self.runner)

    def test_a_held_modifier_and_key_become_one_invocation(self):
        gui = self._backend()
        gui.press_key("Control_L")
        gui.press_key("a")
        gui.release_key("a")
        gui.release_key("Control_L")
        self.assertEqual(
            self.runner.calls,
            [["wtype", "-M", "ctrl", "-P", "a", "-p", "a", "-m", "ctrl", *self.LAST]],
        )

    def test_a_recognized_modifier_uses_dash_m_not_dash_capital_p(self):
        # -P Control_L presses the physical key but does not register as a
        # held *modifier* the way -M ctrl does -- confirmed live on COSMIC
        # by testing both directly against the same app, one call apart.
        gui = self._backend()
        for name, short in [
            ("Control_L", "ctrl"),
            ("Shift_R", "shift"),
            ("Alt_L", "alt"),
            ("Super_L", "logo"),
            ("ISO_Level3_Shift", "altgr"),
        ]:
            with self.subTest(name=name):
                gui.press_key(name)
                gui.release_key(name)
                self.assertEqual(
                    self.runner.calls[-1],
                    ["wtype", "-M", short, "-m", short, *self.LAST],
                )

    def test_a_plain_tap_still_becomes_one_invocation(self):
        gui = self._backend()
        gui.press_key("a")
        gui.release_key("a")
        self.assertEqual(
            self.runner.calls, [["wtype", "-P", "a", "-p", "a", *self.LAST]]
        )

    def test_nothing_runs_until_every_held_key_is_released(self):
        gui = self._backend()
        gui.press_key("Control_L")
        self.assertEqual(self.runner.calls, [])
        gui.press_key("Shift_L")
        self.assertEqual(self.runner.calls, [])

    def test_a_nested_group_still_batches_as_one_call(self):
        # send_keys("^(+(l))"): Ctrl-Shift-l.
        gui = self._backend()
        gui.press_key("Control_L")
        gui.press_key("Shift_L")
        gui.press_key("l")
        gui.release_key("l")
        gui.release_key("Shift_L")
        gui.release_key("Control_L")
        self.assertEqual(
            self.runner.calls,
            [
                [
                    "wtype",
                    "-M", "ctrl", "-M", "shift", "-P", "l",
                    "-p", "l", "-m", "shift", "-m", "ctrl", *self.LAST,
                ]
            ],
        )  # fmt: skip

    def _keys(self, press):
        gui = self._backend()
        press(gui)
        (argv,) = self.runner.calls
        return argv[1 : -len(self.LAST)]

    def test_shift_on_its_own_sends_what_the_key_types_with_it(self):
        # wtype's keymap has one symbol a key, so Shift alone changed nothing:
        # `+(x)` typed "x" and `+(1)` typed "1" on Hyprland.
        for key, symbol in (("x", "U0058"), ("1", "exclam"), ("Tab", "ISO_Left_Tab")):
            for shift in ("Shift_L", "Shift_R"):
                with self.subTest(key=key, shift=shift):

                    def chord(gui, key=key, shift=shift):
                        gui.press_key(shift)
                        gui.press_key(key)
                        gui.release_key(key)
                        gui.release_key(shift)

                    self.assertEqual(
                        self._keys(chord),
                        ["-M", "shift", "-P", symbol, "-p", symbol, "-m", "shift"],
                    )

    def test_a_key_is_released_under_the_name_it_was_pressed_by(self):
        def rolled(gui):
            gui.press_key("Shift_L")
            gui.press_key("x")
            gui.release_key("Shift_L")
            gui.release_key("x")

        self.assertEqual(
            self._keys(rolled),
            ["-M", "shift", "-P", "U0058", "-m", "shift", "-p", "U0058"],
        )

    def test_a_key_shift_does_not_change_keeps_its_name(self):
        def chord(gui):
            gui.press_key("Shift_L")
            gui.press_key("Left")
            gui.release_key("Left")
            gui.release_key("Shift_L")

        self.assertEqual(
            self._keys(chord),
            ["-M", "shift", "-P", "Left", "-p", "Left", "-m", "shift"],
        )

    def test_every_character_send_keys_can_shift_comes_out_as_itself(self):
        # The names X11's keysymdef.h gives these characters, and code points
        # for the capitals: wtype reads "X" as "x".
        names = {
            "!": "exclam", "@": "at", "#": "numbersign", "$": "dollar",
            "%": "percent", "^": "asciicircum", "&": "ampersand",
            "*": "asterisk", "(": "parenleft", ")": "parenright",
            "_": "underscore", "+": "plus", "{": "braceleft",
            "}": "braceright", "|": "bar", ":": "colon", '"': "quotedbl",
            "<": "less", ">": "greater", "?": "question", "~": "asciitilde",
            **{letter: f"U{ord(letter):04X}" for letter in string.ascii_uppercase},
        }  # fmt: skip
        gui = self._backend()
        shifted = {}
        for char in map(chr, range(32, 127)):
            key, needs_shift = gui.resolve_char_key(char)
            if needs_shift:
                shifted[char] = _WTYPE_SHIFTED[key]
        self.assertEqual(shifted, names)

    def test_type_text_while_a_modifier_is_held_is_refused_not_silent(self):
        # press_key("Control_L"); type_text("a"); release_key("Control_L")
        # is a real, documented call pattern (Session exposes all three
        # separately), and it is one this adapter cannot honor: type_text
        # would run in its own process, started after the held key's own
        # process -- and the hold with it -- has already ended, so "a"
        # would arrive unmodified with nothing telling the caller why.
        # send_keys() never hits this: every character inside a chord goes
        # through tap_key, never type_text.
        gui = self._backend()
        gui.press_key("Control_L")
        with self.assertRaises(PyGUITestError) as caught:
            gui.type_text("a")
        self.assertIn("Control_L", str(caught.exception))
        self.assertEqual(self.runner.calls, [])

    def test_type_text_is_unaffected_once_nothing_is_held(self):
        gui = self._backend()
        gui.press_key("a")
        gui.release_key("a")
        gui.type_text("hello")
        # No -d at zero: wtype REFUSES "-d 0" ("Invalid sleep time",
        # measured live on COSMIC), and its own default is no inter-key
        # sleep -- so for this one tool the bare spelling is the
        # documented 0. A nonzero delay still gets the flag.
        self.assertEqual(self.runner.calls[-1], ["wtype", "--", "hello"])
        gui.type_text("hello", delay=0.005)
        self.assertEqual(self.runner.calls[-1], ["wtype", "-d", "5", "--", "hello"])

    def test_typed_enter_tab_and_escape_are_not_the_last_key_either(self):
        # An option after `--` is text, so this shape goes without it, and a
        # leading dash has to be the key it is.
        gui = self._backend()
        for text, delay, argv in [
            ("Ada\n", 0, ["Ada\n"]),
            ("a\tb", 0.005, ["-d", "5", "a\tb"]),
            ("\x1b", 0, ["\x1b"]),
            ("--x\n", 0, ["-k", "minus", "-k", "minus", "x\n"]),
            # `-k` waits out the `-d` before it, so the dash needs no `-s`.
            ("-\n", 0.005, ["-d", "5", "-k", "minus", "\n"]),
        ]:
            with self.subTest(text=text):
                gui.type_text(text, delay=delay)
                self.assertEqual(self.runner.calls[-1], ["wtype", *argv, *self.LAST])


class TestWtypeReportsItsUndeliveredHolds(unittest.TestCase):
    """The surface CompositeBackend's cross-member guard reads.

    A wtype press is queued, not delivered (see the batching class above),
    so between press_key and the final release_key the desktop has seen
    nothing -- and an injection routed to any *other* member in that window
    lands unmodified. The composite refuses that interleaving, and
    `undelivered_held_keys` is how it can see the queue from outside.
    """

    def _backend(self, name):
        self.runner = Recorder()
        return ToolInputBackend(BY_NAME[name], runner=self.runner)

    def test_wtype_names_its_queued_holds(self):
        gui = self._backend("wtype")
        self.assertEqual(gui.undelivered_held_keys, ())
        gui.press_key("Control_L")
        gui.press_key("Shift_L")
        self.assertEqual(gui.undelivered_held_keys, ("Control_L", "Shift_L"))
        gui.release_key("Shift_L")
        self.assertEqual(gui.undelivered_held_keys, ("Control_L",))
        gui.release_key("Control_L")
        self.assertEqual(gui.undelivered_held_keys, ())

    def test_a_non_batching_tool_never_reports_a_hold(self):
        # xdotool's press reaches the X server before press_key returns, so
        # there is nothing undelivered to report, held or not.
        gui = self._backend("xdotool")
        gui.press_key("Control_L")
        self.assertEqual(gui.undelivered_held_keys, ())


class TestYdotoolKeyNames(unittest.TestCase):
    """press_key/tap_key take the documented key names on ydotool too.

    The tool itself speaks only numeric codes, and answers `Return:1` by
    pressing nothing and exiting 0.
    """

    def _backend(self):
        self.runner = Recorder()
        return ToolInputBackend(BY_NAME["ydotool"], runner=self.runner)

    def test_keysym_names_resolve_to_codes(self):
        gui = self._backend()
        gui.press_key("Return")
        gui.release_key("Return")
        self.assertEqual(
            self.runner.calls,
            [["ydotool", "key", "28:1"], ["ydotool", "key", "28:0"]],
        )

    def test_the_two_keys_that_press_the_wrong_thing_elsewhere(self):
        # X11's Next/Prior are Page Down/Up; the naive evdev reading
        # (KEY_NEXT/KEY_PREVIOUS) is a media track control -- the exact trap
        # uinput's table documents. Print likewise must be SYSRQ, not the
        # printer key.
        gui = self._backend()
        gui.press_key("Next")
        gui.press_key("Prior")
        gui.press_key("Print")
        self.assertEqual(
            [call[-1] for call in self.runner.calls],
            ["109:1", "104:1", "99:1"],
        )

    def test_single_characters_resolve_through_the_char_tables(self):
        gui = self._backend()
        gui.press_key("a")
        gui.press_key("-")
        self.assertEqual([call[-1] for call in self.runner.calls], ["30:1", "12:1"])

    def test_one_digit_is_the_digit_key_as_on_every_other_backend(self):
        gui = self._backend()
        for digit in "0123456789":
            gui.press_key(digit)
        self.assertEqual(
            [call[-1] for call in self.runner.calls],
            [f"{code}:1" for code in (11, 2, 3, 4, 5, 6, 7, 8, 9, 10)],
        )

    def test_two_or_more_digits_are_a_raw_code(self):
        gui = self._backend()
        gui.press_key("125")
        gui.press_key("01")
        self.assertEqual([call[-1] for call in self.runner.calls], ["125:1", "1:1"])

    def test_send_keys_still_reaches_the_keys_whose_codes_are_one_digit(self):
        # The grammar resolves to a code and hands that code to press_key,
        # which is where a lone digit now means the digit key.
        gui = pyguitest.Session(self._backend(), pyguitest.detect())
        gui.send_keys("{ESC}18!")
        pressed = [c[-1] for c in self.runner.calls if c[-1].endswith(":1")]
        self.assertEqual(pressed, ["1:1", "2:1", "9:1", "42:1", "2:1"])

    def test_an_unknown_name_is_a_value_error_naming_the_vocabulary(self):
        gui = self._backend()
        with self.assertRaises(ValueError) as caught:
            gui.press_key("NoSuchKey")
        self.assertIn("NoSuchKey", str(caught.exception))
        self.assertIn("keysym", str(caught.exception))
        self.assertEqual(self.runner.calls, [])


class TestYdotoolConstructionGate(unittest.TestCase):
    """A ydotool the command table cannot drive is refused at construction.

    Ubuntu/Debian still ship 0.1.8, whose CLI takes none of the 1.0 syntax
    the adapter emits -- found live on Pop!_OS 24.04, where it would have
    advertised pointer capabilities that exit with a usage error on every
    call. An injected runner skips the probe, which is what keeps every
    other test in this file hermetic.
    """

    class _Help:
        returncode = 0
        stderr = ""

        def __init__(self, stdout):
            self.stdout = stdout

    def _construct(self, help_text, exists, env=None):
        """Build the backend with `exists` wired into os.path.exists.

        A bool becomes its return value; a callable becomes its side_effect,
        so a precedence test can assert *which* path was actually checked.
        """
        patched_exists = (
            mock.patch("os.path.exists", side_effect=exists)
            if callable(exists)
            else mock.patch("os.path.exists", return_value=exists)
        )
        with mock.patch(
            "pyguitest.backends.input.subprocess.run",
            return_value=self._Help(help_text),
        ):
            with patched_exists:
                with mock.patch.dict("os.environ", env or {}, clear=True):
                    return ToolInputBackend(BY_NAME["ydotool"])

    def test_the_pre_1_0_cli_is_refused(self):
        with self.assertRaises(BackendUnavailable) as caught:
            self._construct("Usage: mousemove [--delay <ms>] <x> <y>", False)
        self.assertIn("predates 1.0", str(caught.exception))

    def test_1_0_with_the_daemon_socket_constructs(self):
        backend = self._construct("-a, --absolute", True)
        self.assertEqual(backend.tool.name, "ydotool")

    def test_1_0_without_the_daemon_socket_is_refused(self):
        # Writable /dev/uinput does not help: ydotool 1.0's CLI only ever
        # talks to ydotoold over this socket (confirmed against the
        # client's own source) -- it never falls back to uinput itself.
        with mock.patch("os.access", return_value=True):
            with self.assertRaises(BackendUnavailable) as caught:
                self._construct("-a, --absolute", False)
        self.assertIn("ydotoold is not running", str(caught.exception))

    def test_socket_path_prefers_the_env_var_over_xdg_runtime_dir(self):
        # Matches ydotool's own client/ydotool.c precedence: $YDOTOOL_SOCKET
        # first, $XDG_RUNTIME_DIR/.ydotool_socket second, /tmp/.ydotool_socket
        # last. If this adapter checked the wrong path, a real daemon
        # listening on the env-var path would be reported as not running.
        backend = self._construct(
            "-a, --absolute",
            lambda path: path == "/custom/sock",
            env={"YDOTOOL_SOCKET": "/custom/sock", "XDG_RUNTIME_DIR": "/run/user/1000"},
        )
        self.assertEqual(backend.tool.name, "ydotool")

    def test_socket_path_falls_back_to_xdg_runtime_dir(self):
        backend = self._construct(
            "-a, --absolute",
            lambda path: path == "/run/user/1000/.ydotool_socket",
            env={"XDG_RUNTIME_DIR": "/run/user/1000"},
        )
        self.assertEqual(backend.tool.name, "ydotool")

    def test_socket_path_falls_back_to_tmp_with_no_env_at_all(self):
        backend = self._construct(
            "-a, --absolute", lambda path: path == "/tmp/.ydotool_socket", env={}
        )
        self.assertEqual(backend.tool.name, "ydotool")

    def test_a_missing_binary_is_refused_not_crashed_on(self):
        with mock.patch(
            "pyguitest.backends.input.subprocess.run", side_effect=OSError("no ydotool")
        ):
            with self.assertRaises(BackendUnavailable):
                ToolInputBackend(BY_NAME["ydotool"])


class TestKeymapSafety(unittest.TestCase):
    def test_keymap_unsafe_tool_warns_when_typing(self):
        gui = ToolInputBackend(BY_NAME["ydotool"], runner=Recorder())
        with self.assertWarns(KeymapWarning):
            gui.type_text("hello")

    def test_keymap_unsafe_tool_can_be_refused_outright(self):
        gui = ToolInputBackend(BY_NAME["ydotool"], runner=Recorder())
        with self.assertRaises(PyGUITestError):
            gui.type_text("hello", allow_keymap_unsafe=False)

    def test_keymap_safe_tool_types_without_warning(self):
        gui = ToolInputBackend(BY_NAME["wdotool"], runner=Recorder())
        with warnings.catch_warnings():
            warnings.simplefilter("error", KeymapWarning)
            gui.type_text("hello")


class TestFailurePropagation(unittest.TestCase):
    def test_nonzero_exit_raises_rather_than_returning_a_falsy_value(self):
        # X11::GUITest returned zero here, indistinguishable from a missed
        # click. A failing tool must be an exception.
        class Failing:
            returncode = 1
            stderr = "no protocol"
            stdout = ""

        gui = ToolInputBackend(BY_NAME["wdotool"])
        gui._runner = lambda argv: gui._run(argv)
        import subprocess

        original = subprocess.run
        subprocess.run = lambda *a, **k: Failing()
        try:
            with self.assertRaises(PyGUITestError) as ctx:
                gui.move_mouse(1, 1)
            self.assertIn("no protocol", str(ctx.exception))
        finally:
            subprocess.run = original

    def test_falls_back_to_stdout_when_stderr_is_empty(self):
        # Live regression: ydotool failed with an empty stderr, and the
        # exception said "no output" even though the real reason was sitting
        # on stdout the whole time.
        class FailingQuietStderr:
            returncode = 2
            stderr = ""
            stdout = "ydotool: could not connect to ydotoold"

        gui = ToolInputBackend(BY_NAME["wdotool"])
        gui._runner = lambda argv: gui._run(argv)
        import subprocess

        original = subprocess.run
        subprocess.run = lambda *a, **k: FailingQuietStderr()
        try:
            with self.assertRaises(PyGUITestError) as ctx:
                gui.move_mouse(1, 1)
            self.assertIn("could not connect to ydotoold", str(ctx.exception))
        finally:
            subprocess.run = original

    def test_no_output_at_all_still_says_so(self):
        class FailingSilently:
            returncode = 1
            stderr = ""
            stdout = ""

        gui = ToolInputBackend(BY_NAME["wdotool"])
        gui._runner = lambda argv: gui._run(argv)
        import subprocess

        original = subprocess.run
        subprocess.run = lambda *a, **k: FailingSilently()
        try:
            with self.assertRaises(PyGUITestError) as ctx:
                gui.move_mouse(1, 1)
            self.assertIn("no output", str(ctx.exception))
        finally:
            subprocess.run = original


class TestAnUnknownKeyName(unittest.TestCase):
    """The caller's mistake, raised as `ValueError` like every other backend."""

    def _run(self, tool, returncode, stderr):
        done = subprocess.CompletedProcess([], returncode, "", stderr)
        gui = ToolInputBackend(BY_NAME[tool])
        with mock.patch("pyguitest.backends.input.subprocess.run", return_value=done):
            gui.press_key("Nonsense")
            gui.release_key("Nonsense")

    def test_xdotool_ignores_it_and_exits_0(self):
        said = "(symbol) No such key name 'Nonsense'. Ignoring it.\n"
        with self.assertRaisesRegex(ValueError, "Nonsense"):
            self._run("xdotool", 0, said)

    def test_wtype_fails(self):
        with self.assertRaisesRegex(ValueError, "Nonsense"):
            self._run("wtype", 1, "Unknown key 'Nonsense'\n")


if __name__ == "__main__":
    unittest.main()
