"""Tests for the XKB keymap binding.

Where libxkbcommon and xkeyboard-config are both present these run against
*real* compiled keymaps -- a US one and a French AZERTY one -- because that
comparison is the entire point of the module: keymap safety means 'a'
resolves to a different physical key on AZERTY than on QWERTY, and only a
real keymap can demonstrate that. They skip cleanly where the library or
its data files are missing.
"""

from __future__ import annotations

import ctypes
import unittest
import unittest.mock

from pyguitest import xkb

# evdev codes, from <linux/input-event-codes.h>.
KEY_A = 30
KEY_Q = 16
KEY_W = 17
KEY_Z = 44
KEY_1 = 2
KEY_2 = 3
KEY_0 = 11
KEY_ENTER = 28
KEY_LEFTSHIFT = 42
KEY_RIGHTALT = 100


def _real_keymap_text(layout, variant=None):
    """Compile a real keymap for `layout` via xkeyboard-config, or None."""
    try:
        lib = ctypes.CDLL("libxkbcommon.so.0")
    except OSError:
        return None

    class Names(ctypes.Structure):
        _fields_ = [
            ("rules", ctypes.c_char_p),
            ("model", ctypes.c_char_p),
            ("layout", ctypes.c_char_p),
            ("variant", ctypes.c_char_p),
            ("options", ctypes.c_char_p),
        ]

    lib.xkb_context_new.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
    lib.xkb_keymap_get_as_string.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.xkb_keymap_get_as_string.restype = ctypes.c_char_p
    context = lib.xkb_context_new(0)
    if not context:
        return None
    names = Names(
        None, None, layout.encode(), variant.encode() if variant else None, None
    )
    keymap = lib.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
    if not keymap:
        return None
    return lib.xkb_keymap_get_as_string(keymap, 1).decode()


class RealKeymapTestCase(unittest.TestCase):
    layout = "us"

    @classmethod
    def setUpClass(cls):
        if not xkb.available():
            raise unittest.SkipTest("libxkbcommon.so.0 is not available")
        text = _real_keymap_text(cls.layout)
        if text is None:
            raise unittest.SkipTest(
                f"could not compile a real '{cls.layout}' keymap "
                "(xkeyboard-config data missing?)"
            )
        cls.keymap = xkb.Keymap(text)

    @classmethod
    def tearDownClass(cls):
        keymap = getattr(cls, "keymap", None)
        if keymap is not None:
            keymap.close()


class TestUSLayout(RealKeymapTestCase):
    layout = "us"

    def test_plain_letter_needs_no_modifier(self):
        self.assertEqual(self.keymap.for_char("a"), (KEY_A, ()))

    def test_a_digit_is_unshifted(self):
        self.assertEqual(self.keymap.for_char("1"), (KEY_1, ()))

    def test_shifted_symbol_reports_the_shift_key(self):
        self.assertEqual(self.keymap.for_char("!"), (KEY_1, (KEY_LEFTSHIFT,)))

    def test_uppercase_uses_shift(self):
        keycode, modifiers = self.keymap.for_char("A")
        self.assertEqual(keycode, KEY_A)
        self.assertIn(KEY_LEFTSHIFT, modifiers)

    def test_named_keys_resolve(self):
        self.assertEqual(self.keymap.for_name("Return"), (KEY_ENTER, ()))

    def test_a_character_the_layout_cannot_produce_is_none(self):
        # Honest failure: US has no key for this, and guessing one would put
        # the wrong character on screen with no way for a caller to tell.
        self.assertIsNone(self.keymap.for_char("é"))

    def test_unknown_key_name_is_none(self):
        self.assertIsNone(self.keymap.for_name("NoSuchKeyName"))

    def test_a_newline_types_enter_rather_than_linefeed(self):
        # Regression, and the reason keysym_for_char does not simply
        # forward to libxkbcommon: xkb_utf32_to_keysym(0x0A) answers
        # XKB_KEY_Linefeed, which really is on this keymap (evdev 101,
        # KEY_LINEFEED). So the lookup *succeeded* and typing "\n"
        # pressed a key no physical keyboard has and no application
        # treats as Enter -- a silent wrong answer, not a failure.
        self.assertEqual(self.keymap.for_char("\n"), (KEY_ENTER, ()))
        self.assertEqual(self.keymap.for_char("\n"), self.keymap.for_name("Return"))

    def test_the_other_control_characters_need_no_help(self):
        # libxkbcommon already answers these correctly; asserted so that a
        # future table cannot silently start disagreeing with it.
        self.assertEqual(self.keymap.for_char("\r"), (KEY_ENTER, ()))
        self.assertEqual(self.keymap.for_char("\t"), self.keymap.for_name("Tab"))
        self.assertEqual(self.keymap.for_char("\b"), self.keymap.for_name("BackSpace"))
        self.assertEqual(self.keymap.for_char("\x1b"), self.keymap.for_name("Escape"))


class TestFrenchLayout(RealKeymapTestCase):
    """The whole justification for this module.

    On AZERTY the letters sit on different physical keys, so a hardcoded
    US table -- what uinput.py and ydotool use -- types the wrong text.
    """

    layout = "fr"

    def test_a_is_on_the_physical_q_key(self):
        self.assertEqual(self.keymap.for_char("a"), (KEY_Q, ()))

    def test_q_is_on_the_physical_a_key(self):
        self.assertEqual(self.keymap.for_char("q"), (KEY_A, ()))

    def test_z_and_w_are_swapped_too(self):
        self.assertEqual(self.keymap.for_char("z")[0], KEY_W)
        self.assertEqual(self.keymap.for_char("w")[0], KEY_Z)

    def test_digits_need_shift_on_azerty(self):
        keycode, modifiers = self.keymap.for_char("1")
        self.assertEqual(keycode, KEY_1)
        self.assertIn(KEY_LEFTSHIFT, modifiers)

    def test_altgr_symbols_use_a_conventional_modifier_key(self):
        # '@' is AltGr+0 here. The keymap also binds ISO_Level3_Shift to a
        # synthetic <LVL3> keycode no keyboard has; preferring RIGHTALT is
        # what _CONVENTIONAL_MODIFIERS is for.
        keycode, modifiers = self.keymap.for_char("@")
        self.assertEqual(keycode, KEY_0)
        self.assertEqual(modifiers, (KEY_RIGHTALT,))

    def test_accented_letters_are_reachable_here(self):
        self.assertIsNotNone(self.keymap.for_char("é"))

    def test_a_newline_still_types_enter_on_a_non_us_layout(self):
        # The letters move between layouts; Enter does not, and the
        # newline fix must not have hardcoded a US keycode to get there.
        self.assertEqual(self.keymap.for_char("\n"), (KEY_ENTER, ()))


class _Symbol:
    """Stands in for one ctypes function pointer.

    Accepts the argtypes/restype assignment _bind makes, remembers
    nothing else.
    """

    argtypes = None
    restype = None


class _FakeLib:
    """A library that `dlopen`ed fine but is missing `missing_symbol`.

    The shape measured live on Fedora 19's libxkbcommon 0.3.0 (2013),
    which predates `xkb_keymap_min_keycode`.
    """

    def __init__(self, missing_symbol):
        for name in xkb._REQUIRED_SYMBOLS:
            if name != missing_symbol:
                setattr(self, name, _Symbol())


class TestAvailability(unittest.TestCase):
    def test_available_reports_a_bool(self):
        self.assertIsInstance(xkb.available(), bool)

    def test_a_keymap_that_does_not_compile_raises(self):
        if not xkb.available():
            self.skipTest("libxkbcommon.so.0 is not available")
        with self.assertRaises(RuntimeError):
            xkb.Keymap("this is not a keymap")

    def test_unavailable_when_the_library_will_not_load(self):
        with unittest.mock.patch.object(xkb, "_library", return_value=None):
            self.assertFalse(xkb.available())

    def test_unavailable_when_a_required_symbol_is_missing(self):
        fake = _FakeLib(missing_symbol="xkb_keymap_min_keycode")
        with unittest.mock.patch.object(xkb, "_library", return_value=fake):
            self.assertFalse(xkb.available())

    def test_available_when_every_required_symbol_is_present(self):
        fake = _FakeLib(missing_symbol="")
        with unittest.mock.patch.object(xkb, "_library", return_value=fake):
            self.assertTrue(xkb.available())

    def test_a_missing_symbol_raises_runtimeerror_not_attributeerror(self):
        """The bug measured on Fedora 19.

        `_bind` touching a symbol this old a library does not have used
        to raise a raw AttributeError from deep inside `Keymap.__init__`,
        instead of the same clean RuntimeError a caller already expects
        from "library not found".
        """
        fake = _FakeLib(missing_symbol="xkb_keymap_min_keycode")
        with unittest.mock.patch.object(xkb, "_library", return_value=fake):
            with self.assertRaises(RuntimeError):
                xkb.Keymap("irrelevant: _bind fails before this is read")

    def test_required_symbols_is_exactly_what_bind_touches(self):
        """The one guard on the hand-synced list.

        `_REQUIRED_SYMBOLS` is kept in step with `_bind` by hand, so a new
        `lib.xkb_*` call added to `_bind` without a matching tuple entry
        would quietly let `available()` pass a library missing it -- the
        exact Fedora-19 crash back for that symbol. This records every name
        `_bind` sets argtypes/restype on and asserts the set matches, which
        fails loudly in either drift direction.
        """

        class _Recorder:
            def __init__(self):
                self.touched: set[str] = set()

            def __getattr__(self, name):
                self.touched.add(name)
                return _Symbol()

        recorder = _Recorder()
        xkb._bind(recorder)
        self.assertEqual(recorder.touched, set(xkb._REQUIRED_SYMBOLS))


class TestKeysymForCodepoint(unittest.TestCase):
    """`xkb_utf32_to_keysym` on its own, with no keymap to compile.

    Which of the keysyms that denote a character a keyboard layout actually
    binds is a question with one authoritative answer, and the X11 backend
    needs it without having a compositor keymap to hand: `keysym_to_keycode`
    matches exactly, so asking for Unicode's arithmetic
    `0x01000000 | codepoint` where the layout's symbol files name the legacy
    keysym finds no keycode and refuses the character.
    """

    EXPECTED = {
        "ś": 0x1B6,  # sacute -- what a Polish layout binds
        "ф": 0x6C6,  # Cyrillic_ef
        "ä": 0xE4,  # adiaeresis, where keysym == codepoint anyway
        "€": 0x20AC,  # EuroSign
        "a": 0x61,
        "中": 0x01004E2D,  # no legacy keysym: the arithmetic form
    }

    def test_the_measured_keysyms(self):
        if not xkb.available():
            self.skipTest("libxkbcommon.so.0 is not available")
        for char, keysym in self.EXPECTED.items():
            with self.subTest(char=char):
                self.assertEqual(xkb.keysym_for_codepoint(ord(char)), keysym)

    def test_the_library_is_loaded_once_and_reused(self):
        # `x11._char_keysym` calls this per character typed above U+00FF,
        # and a fresh `ctypes.CDLL` each time cost 3.6 us of the 4.5 us this
        # call took -- against the 33 us `type_text` spends on a whole
        # character. CDLL never dlcloses either, so the uncached version
        # added a dlopen reference per character for the life of the
        # process.
        if not xkb.available():
            self.skipTest("libxkbcommon.so.0 is not available")
        xkb._LIBRARY.clear()
        self.addCleanup(xkb._LIBRARY.clear)
        with unittest.mock.patch.object(
            xkb.ctypes, "CDLL", wraps=xkb.ctypes.CDLL
        ) as load:
            for _ in range(5):
                self.assertEqual(xkb.keysym_for_codepoint(ord("ś")), 0x1B6)
        self.assertEqual(load.call_count, 1)

    def test_zero_where_the_library_will_not_load(self):
        # The same "ask something else" answer `available()` gives: every
        # caller has an arithmetic fallback, and a wrong keysym is worse
        # than no keysym.
        with unittest.mock.patch.object(xkb, "_library", return_value=None):
            self.assertEqual(xkb.keysym_for_codepoint(ord("ś")), 0)

    def test_zero_where_the_library_is_too_old_for_the_symbol(self):
        # The Fedora-19 shape again: a library that dlopens but is missing
        # a name must not raise AttributeError out of a lookup.
        fake = _FakeLib(missing_symbol="xkb_utf32_to_keysym")
        with unittest.mock.patch.object(xkb, "_library", return_value=fake):
            self.assertEqual(xkb.keysym_for_codepoint(ord("ś")), 0)


class TestGroupLevelCounts(unittest.TestCase):
    """Per-key group widths, the fact the flattened core map cannot carry.

    The X11 backend uses these to tell a core index belonging to the active
    group (type it) from one belonging to an inactive group (refuse it),
    which `GetKeyboardMapping`'s flattening leaves ambiguous once the first
    group is not four levels wide. Measured here against the real library;
    the live end-to-end check is in docs/validation.md.
    """

    def _require_native_widths(self):
        """Skip only when the native prerequisites are genuinely missing.

        Checked independently of `group_level_counts` itself -- via the same
        direct `xkb_keymap_new_from_names` the other real-keymap tests use --
        so that a regression making `group_level_counts` always return None
        fails these tests rather than skipping them silently.
        """
        if not xkb.available():
            self.skipTest("libxkbcommon.so.0 is not available")
        if _real_keymap_text("us") is None:
            self.skipTest("xkeyboard-config data is not available")

    def test_a_single_four_level_layout_reports_width_four(self):
        self._require_native_widths()
        counts = xkb.group_level_counts(("evdev", "pc105", "us", "intl", ""))
        # Not skipped once the prerequisites are present: a None here is a
        # regression in group_level_counts, not a missing dependency.
        self.assertIsNotNone(counts)
        # Keycode 24 is `q`, in the X server's own keycode space.
        self.assertEqual(counts.get((24, 0)), 4)

    def test_an_asymmetric_pairing_reports_each_groups_own_width(self):
        """Each group's own width, the case the X11 bug needed.

        `us,de` has a two-level first group and a four-level second, so index
        4/5 are de's AltGr, not us's.
        """
        self._require_native_widths()
        counts = xkb.group_level_counts(("evdev", "pc105", "us,de", ",", ""))
        self.assertIsNotNone(counts)
        self.assertEqual(counts.get((24, 0)), 2)  # us: q, Q
        self.assertEqual(counts.get((24, 1)), 4)  # de: q, Q, @, and more
        # And the symmetric, four-level-first pairing keeps group 0 at 4.
        wide = xkb.group_level_counts(("evdev", "pc105", "us,ru", "intl,", ""))
        self.assertIsNotNone(wide)
        self.assertEqual(wide.get((24, 0)), 4)

    def test_none_where_the_library_will_not_load(self):
        with unittest.mock.patch.object(xkb, "_library", return_value=None):
            self.assertIsNone(xkb.group_level_counts(("evdev", "", "us", "", "")))

    def test_none_where_the_symbol_is_missing(self):
        # A library too old for xkb_keymap_new_from_names degrades, not raises.
        fake = _FakeLib(missing_symbol="xkb_keymap_new_from_names")
        with unittest.mock.patch.object(xkb, "_library", return_value=fake):
            self.assertIsNone(xkb.group_level_counts(("evdev", "", "us", "", "")))

    def test_none_where_the_names_do_not_compile(self):
        if not xkb.available():
            self.skipTest("libxkbcommon.so.0 is not available")
        # A layout that does not exist cannot compile, which is a None answer
        # (fall back to the core map), not an exception out of the typing path.
        self.assertIsNone(
            xkb.group_level_counts(("evdev", "pc105", "nonesuch-layout-xyz", "", ""))
        )


class TestNeededMods(unittest.TestCase):
    """The modifier-mask decode, pinned where a real keymap cannot reach it.

    A real keymap names its modifier indices densely, so `len(mod_names) ==
    num_mods` and the old `range(len(mod_names))` happened to cover every
    bit. The bug only bites a keymap with a NULL-named index *below* a named
    one -- a hole in the dict -- which libxkbcommon can produce but the
    bundled us/fr layouts do not, so it is exercised directly here.
    """

    def test_a_named_modifier_past_the_dict_length_is_not_dropped(self):
        # Index 2 is unnamed (a hole), so len(mod_names) == 3 while the real
        # indices run to 4. The old range(len(mod_names)) == {0,1,2} never
        # checked bit 3 or bit 4, silently dropping those modifiers.
        mod_names = {0: "Shift", 1: "Lock", 3: "Mod3", 4: "Mod5"}
        self.assertEqual(xkb.Keymap._needed_mods(mod_names, 1 << 3), ("Mod3",))
        self.assertEqual(xkb.Keymap._needed_mods(mod_names, 1 << 4), ("Mod5",))
        self.assertEqual(
            xkb.Keymap._needed_mods(mod_names, (1 << 0) | (1 << 4)),
            ("Shift", "Mod5"),
        )

    def test_ascending_index_order_and_no_modifier_cases(self):
        mod_names = {0: "Shift", 1: "Lock", 3: "Mod3"}
        self.assertEqual(
            xkb.Keymap._needed_mods(mod_names, (1 << 3) | (1 << 0)),
            ("Shift", "Mod3"),
        )
        self.assertEqual(xkb.Keymap._needed_mods(mod_names, 0), ())
        # A set bit at an unnamed index names nothing (same as before -- an
        # unnamed modifier cannot be expressed as a name anyway).
        self.assertEqual(xkb.Keymap._needed_mods(mod_names, 1 << 2), ())


class _Simulator:
    """libxkbcommon's own state machine, driven directly.

    Independent of `xkb.Keymap` on purpose: it is what says which keysym a
    key produces with a given set of keys held, so a route `Keymap` resolved
    can be checked against the library rather than against `Keymap`.
    """

    DOWN, UP = 1, 0
    LOCKED = 4

    def __init__(self, text):
        lib = ctypes.CDLL("libxkbcommon.so.0")
        pointer, u32 = ctypes.c_void_p, ctypes.c_uint32
        lib.xkb_context_new.restype = pointer
        lib.xkb_keymap_new_from_string.argtypes = [
            pointer,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.xkb_keymap_new_from_string.restype = pointer
        lib.xkb_state_new.argtypes = [pointer]
        lib.xkb_state_new.restype = pointer
        lib.xkb_state_unref.argtypes = [pointer]
        lib.xkb_state_update_key.argtypes = [pointer, u32, ctypes.c_int]
        lib.xkb_state_key_get_syms.argtypes = [
            pointer,
            u32,
            ctypes.POINTER(ctypes.POINTER(u32)),
        ]
        lib.xkb_state_serialize_mods.argtypes = [pointer, ctypes.c_int]
        lib.xkb_state_serialize_mods.restype = u32
        self.lib = lib
        self.keymap = lib.xkb_keymap_new_from_string(
            lib.xkb_context_new(0), text.encode(), 1, 0
        )

    def state(self):
        return self.lib.xkb_state_new(self.keymap)

    def key(self, state, evdev, direction):
        self.lib.xkb_state_update_key(state, evdev + xkb.EVDEV_OFFSET, direction)

    def syms(self, state, evdev):
        out = ctypes.POINTER(ctypes.c_uint32)()
        count = self.lib.xkb_state_key_get_syms(
            state, evdev + xkb.EVDEV_OFFSET, ctypes.byref(out)
        )
        return [out[i] for i in range(count)]

    def locked(self, state):
        return self.lib.xkb_state_serialize_mods(state, self.LOCKED)

    def produced(self, evdev, modifiers):
        """The keysyms `evdev` yields with `modifiers` held, from a fresh state."""
        state = self.state()
        try:
            for modifier in modifiers:
                self.key(state, modifier, self.DOWN)
            return self.syms(state, evdev)
        finally:
            self.lib.xkb_state_unref(state)


class TestEveryResolvedRouteProducesItsKeysym(unittest.TestCase):
    """What `Keymap` says to press is what libxkbcommon says it types.

    Compared across layouts rather than pinned on the one that was noticed.
    Both defects this answers were invisible on `us`, `de` and `fr`: the
    modifier name table was wrong only where a layout puts a level behind
    something other than AltGr (73 keysyms on `ca(multix)` resolved to a
    route that typed another character or none), and the one-route index
    failed only where the first key carrying a keysym held it behind a
    modifier (123 keysyms on the Neo family, `Tab` and the arrows among
    them, answered None).
    """

    LAYOUTS = (
        ("us", None),
        ("us", "intl"),
        ("us", "dvorak"),
        ("de", None),
        ("de", "neo"),
        ("de", "neo_qwertz"),
        ("de", "bone"),
        ("fr", None),
        ("ca", "multix"),
        ("ch", "fr"),
        ("es", None),
        ("gb", None),
        ("ru", None),
    )

    @classmethod
    def setUpClass(cls):
        if not xkb.available():
            raise unittest.SkipTest("libxkbcommon.so.0 is not available")
        cls.texts = {}
        for layout, variant in cls.LAYOUTS:
            text = _real_keymap_text(layout, variant)
            if text is not None:
                cls.texts[(layout, variant)] = text
        if ("us", None) not in cls.texts:
            raise unittest.SkipTest("could not compile a real keymap")

    def _each(self):
        for names, text in self.texts.items():
            keymap = xkb.Keymap(text)
            self.addCleanup(keymap.close)
            yield names, keymap, _Simulator(text)

    def test_every_keysym_on_the_layout_resolves_to_a_route_that_types_it(self):
        for names, keymap, simulator in self._each():
            wrong, unreachable = [], []
            for keysym in keymap._routes:
                found = keymap._resolve(keysym)
                if found is None:
                    unreachable.append(hex(keysym))
                    continue
                keycode, modifiers = found
                if keysym not in simulator.produced(keycode, modifiers):
                    wrong.append((hex(keysym), keycode, modifiers))
            with self.subTest(layout=names):
                self.assertEqual(wrong, [])
                self.assertEqual(unreachable, [])

    def test_the_fifth_level_is_reached_through_its_own_modifier(self):
        text = self.texts.get(("ca", "multix"))
        if text is None:
            self.skipTest("no ca(multix) in this xkeyboard-config")
        keymap = xkb.Keymap(text)
        self.addCleanup(keymap.close)
        simulator = _Simulator(text)
        for char in "\u00f8\u0153":  # o-slash and the oe ligature
            with self.subTest(char=char):
                keycode, modifiers = keymap.for_char(char)
                self.assertNotEqual(modifiers, (KEY_RIGHTALT,))
                self.assertIn(
                    keymap.keysym_for_char(char),
                    simulator.produced(keycode, modifiers),
                )

    def test_the_plain_key_is_found_past_a_modified_one_on_neo(self):
        text = self.texts.get(("de", "neo"))
        if text is None:
            self.skipTest("no de(neo) in this xkeyboard-config")
        keymap = xkb.Keymap(text)
        self.addCleanup(keymap.close)
        for name, evdev in (("Tab", 15), ("Left", 105), ("Home", 102)):
            with self.subTest(key=name):
                self.assertEqual(keymap.for_name(name), (evdev, ()))
        for char in ",.":
            with self.subTest(char=char):
                self.assertIsNotNone(keymap.for_char(char))

    def test_the_simplest_route_wins(self):
        # A digit is on the top row with nothing held, and also on the
        # keypad behind Num Lock; a capital is behind Shift, and also
        # behind Caps Lock.
        keymap = xkb.Keymap(self.texts[("us", None)])
        self.addCleanup(keymap.close)
        self.assertEqual(keymap.for_char("7"), (8, ()))
        self.assertEqual(keymap.for_char("A"), (KEY_A, (KEY_LEFTSHIFT,)))

    def test_a_lock_key_is_held_only_where_nothing_else_reaches_the_level(self):
        for names, keymap, _simulator in self._each():
            locks = keymap.lock_keys
            with self.subTest(layout=names):
                if names == ("us", None):
                    # Not every layout: Neo has neither key locking.
                    self.assertIn(69, locks)  # KEY_NUMLOCK
                    self.assertIn(58, locks)  # KEY_CAPSLOCK
                self.assertNotIn(KEY_LEFTSHIFT, locks)
                for char in "aA1!":
                    found = keymap.for_char(char)
                    if found is not None:
                        self.assertFalse(locks & set(found[1]))

    def test_the_tap_after_a_held_lock_key_restores_the_lock_either_way(self):
        # The promise `lock_keys` makes, checked against the state machine
        # from both starting points: hold the lock key around the key, then
        # tap it once more.
        text = self.texts[("us", None)]
        keymap = xkb.Keymap(text)
        self.addCleanup(keymap.close)
        simulator = _Simulator(text)
        keycode, modifiers = keymap.for_name("KP_7")
        (lock,) = modifiers
        self.assertIn(lock, keymap.lock_keys)
        for initially_on in (False, True):
            state = simulator.state()
            self.addCleanup(simulator.lib.xkb_state_unref, state)
            if initially_on:
                simulator.key(state, lock, simulator.DOWN)
                simulator.key(state, lock, simulator.UP)
            before = simulator.locked(state)
            simulator.key(state, lock, simulator.DOWN)
            typed = simulator.syms(state, keycode)
            simulator.key(state, lock, simulator.UP)
            simulator.key(state, lock, simulator.DOWN)
            simulator.key(state, lock, simulator.UP)
            with self.subTest(num_lock_was_on=initially_on):
                self.assertEqual(typed, [keymap.keysym_for_name("KP_7")])
                self.assertEqual(simulator.locked(state), before)


if __name__ == "__main__":
    unittest.main()
