"""One key vocabulary, honoured by every backend that translates it.

`press_key`/`tap_key` take backend-native key names, and this package's
documented vocabulary is the X11 keysym spelling: `GUIBackend.KEY_ALIASES`
maps every brace name (`{ESC}`) to one, and each non-X11 backend carries a
table translating those into its own names -- `_KEYSYM_VK` on Windows,
`_X11_KEYSYMS` on macOS, `_KEYSYM_NAMES` for evdev.

A name missing from one of those tables is not a local problem: the same
script then works on one box and raises on the next, at the far end of a
run rather than at the call. That is how `press_key("Prior")` came to work
on X11, uinput and Windows and refuse on macOS, where `{PGU}` had reached
the key all along.

Pure table lookups, so this runs on every platform and needs no desktop --
which is the point. It is the gate that was missing when the gap went in.
"""

import contextlib
import inspect
import unittest
from unittest import mock

from pyguitest.backends import macquartz, portal, uinput, win32
from pyguitest.backends.base import MEDIA_KEYS, GUIBackend, media_key
from pyguitest.errors import CapabilityUnsupported, PyGUITestError

VOCABULARY = sorted(set(GUIBackend.KEY_ALIASES.values()))
"""Every key name this package documents, as the brace aliases expand."""

KEYS_NO_MAC_KEYBOARD_HAS = frozenset(
    {
        "Break",
        "Cancel",
        "Insert",
        "Menu",
        "Num_Lock",
        "Pause",
        "Print",
        "Scroll_Lock",
    }
)
"""The names macOS refuses on purpose, because the hardware has no such key.

`macquartz` declines rather than aliasing them onto something else -- its own
rule, that a refusal a caller can see beats a silent change of meaning, and
the refusal is a typed `CapabilityUnsupported` naming the vocabulary --
these are real keys that this *desktop* lacks, which is the half of
`Session.send_keys`' contract that type is for; a name that is not a key at
all is the `ValueError` half. Pinned
as an exact set so that teaching macOS one of these reddens this test and
gets it removed from the list, rather than the list quietly growing.
"""

KEYS_NO_STANDARD_KEYBOARD_EMITS = frozenset({"Break", "Cancel", "Help"})
"""The names uinput refuses on purpose: codes its virtual device never carries.

The same three `UinputBackend.KEY_ALIASES` already leaves out as BRE/CAN/HEL
-- `KEY_BREAK`, `KEY_CANCEL` and `KEY_HELP` exist in the kernel header, but no
ordinary keyboard emits them, no compositor is obliged to map them, and the
device declares the keyboard range (KEY_ESC..KEY_COMPOSE) alone. The alias
half of that was already pinned below; the *keysym* half was not, and the
three spelled-out names resolved to those undeclared codes and were dropped
by the kernel with nothing raised. They now take the same typed
`CapabilityUnsupported` macOS gives for a key its hardware lacks, which is
why they are listed here rather than counted as a resolution.
"""


class TestEveryBackendKnowsTheDocumentedNames(unittest.TestCase):
    """The vocabulary resolves everywhere, bar the macOS hardware exceptions."""

    def test_windows_translates_every_documented_name(self):
        for name in VOCABULARY:
            with self.subTest(key=name):
                self.assertIn(
                    name.lower(),
                    win32._KEYSYM_VK,
                    f"{name!r} is documented but win32 cannot resolve it",
                )

    def test_macos_translates_every_documented_name_it_has_a_key_for(self):
        for name in VOCABULARY:
            if name in KEYS_NO_MAC_KEYBOARD_HAS:
                continue
            with self.subTest(key=name):
                resolved = macquartz._key_name(name)
                known = (
                    macquartz._KEYCODES.get(resolved) is not None
                    or resolved in macquartz._MODIFIER_FLAGS
                )
                self.assertTrue(
                    known,
                    f"{name!r} is documented but macOS resolved it to "
                    f"{resolved!r}, which is not a key it knows",
                )

    def test_the_macos_exceptions_are_exactly_the_keys_it_cannot_reach(self):
        """So the list stays honest in both directions."""
        refused = set()
        for name in VOCABULARY:
            resolved = macquartz._key_name(name)
            if (
                macquartz._KEYCODES.get(resolved) is None
                and resolved not in macquartz._MODIFIER_FLAGS
            ):
                refused.add(name)
        self.assertEqual(refused, set(KEYS_NO_MAC_KEYBOARD_HAS))

    def test_uinput_translates_every_documented_name(self):
        try:
            from evdev import ecodes
        except Exception:  # noqa: BLE001 - evdev is an optional extra
            self.skipTest("evdev is not installed, so its names cannot be checked")
        from pyguitest.backends import uinput

        backend = object.__new__(uinput.UinputBackend)
        backend._ecodes = ecodes
        for name in VOCABULARY:
            if name in KEYS_NO_STANDARD_KEYBOARD_EMITS:
                continue
            with self.subTest(key=name):
                try:
                    code = backend._keycode(name)
                except Exception as exc:  # noqa: BLE001 - the failure under test
                    self.fail(
                        f"{name!r} is documented but uinput cannot resolve it: {exc}"
                    )
                self.assertIsInstance(code, int)

    def test_the_uinput_exceptions_are_exactly_the_codes_it_never_declares(self):
        """The other direction, so that list cannot grow by assumption either.

        And it is the list's *keysym* half: the aliases were already pinned
        (`NO_STANDARD_EVDEV_KEY` below), while `press_key("Help")` resolved
        to KEY_HELP and wrote an event for a code the device does not
        declare -- which the kernel discards, so the call returned normally
        and pressed nothing.
        """
        try:
            from evdev import ecodes
        except Exception:  # noqa: BLE001 - evdev is an optional extra
            self.skipTest("evdev is not installed, so its names cannot be checked")
        from pyguitest.backends import uinput

        backend = object.__new__(uinput.UinputBackend)
        backend._ecodes = ecodes
        refused = set()
        for name in VOCABULARY:
            try:
                backend._keycode(name)
            except CapabilityUnsupported:
                refused.add(name)
        self.assertEqual(refused, set(KEYS_NO_STANDARD_KEYBOARD_EMITS))

    def test_ydotool_translates_every_documented_name(self):
        """The ydotool bridge, held to the same vocabulary as uinput's."""
        from pyguitest.backends.input import _ydotool_key_code

        for name in VOCABULARY:
            if name in KEYS_NO_STANDARD_KEYBOARD_EMITS:
                continue
            with self.subTest(key=name):
                try:
                    code = _ydotool_key_code(name)
                except ValueError as exc:
                    self.fail(
                        f"{name!r} is documented but ydotool cannot resolve it: {exc}"
                    )
                self.assertTrue(code.isdigit())

    def test_the_ydotool_names_cover_every_name_uinput_translates(self):
        """A name uinput's table translates is one ydotool's translates too."""
        from pyguitest.backends.input import _YDOTOOL_KEYSYM_NAMES
        from pyguitest.backends.uinput import _KEYSYM_NAMES

        self.assertEqual(sorted(set(_KEYSYM_NAMES) - set(_YDOTOOL_KEYSYM_NAMES)), [])

    def test_ydotool_codes_agree_with_uinput_about_which_key_each_name_is(self):
        """The two evdev tables name the same physical key, code for code.

        ydotool's table restates uinput's keysym corrections (print is SYSRQ,
        prior is PAGEUP, menu is COMPOSE) as bare numbers, because importing
        evdev from the tool backend would make a kernel-bindings package a
        requirement of a subprocess wrapper. Numbers drift silently -- the
        name tests above stay green while a wrong code presses a different
        key -- so wherever evdev is importable, each ydotool code is checked
        against the key uinput's rules resolve the same name to.
        """
        try:
            from evdev import ecodes
        except Exception:  # noqa: BLE001 - evdev is an optional extra
            self.skipTest("evdev is not installed, so its names cannot be checked")
        from pyguitest.backends.input import _YDOTOOL_KEYSYM_NAMES
        from pyguitest.backends.uinput import _KEYSYM_NAMES

        for name, code in _YDOTOOL_KEYSYM_NAMES.items():
            if media_key(name) is not None:
                continue  # TestMediaKeysAreTheSameKeysEverywhere compares them
            with self.subTest(key=name):
                # uinput's own resolution rule: the correction table first,
                # then the KEY_<NAME> fallback.
                key = "KEY_" + _KEYSYM_NAMES.get(name, name).upper()
                self.assertEqual(int(code), ecodes.ecodes[key])

    def test_the_modifier_table_names_keys_each_backend_can_press(self):
        """`send_keys("#(a)")` presses whatever `MODIFIER_KEYS` names.

        macOS overrides the table (`#` is `command` there, and `&` is dropped
        rather than aliased onto Option), which is why this asks each backend
        about its *own* table rather than the inherited one.
        """
        for name in GUIBackend.MODIFIER_KEYS.values():
            with self.subTest(backend="win32", key=name):
                self.assertIn(name.lower(), win32._KEYSYM_VK)
        for name in macquartz.MacquartzBackend.MODIFIER_KEYS.values():
            with self.subTest(backend="macos", key=name):
                resolved = macquartz._key_name(name)
                self.assertTrue(
                    macquartz._KEYCODES.get(resolved) is not None
                    or resolved in macquartz._MODIFIER_FLAGS,
                    f"macOS names {name!r} as a send_keys modifier but cannot press it",
                )


SECOND_SPELLINGS = {"Page_Up": "Prior", "Page_Down": "Next"}
"""Names X11 accepts for a key the vocabulary already has under another.

`keysymdef.h` gives 0xFF55 and 0xFF56 two names each, python-xlib resolves
both, and `docs/input.md` teaches the `Page_` pair -- so a script written on
X11 uses either. The vocabulary above holds one name per key, which is how
the other spelling went unchecked: `press_key("Page_Up")` worked on X11,
uinput, ydotool and macOS and was a ValueError on Windows and through the
portal, partway through a replay.
"""


class TestASecondSpellingIsTheSameKeyEverywhere(unittest.TestCase):
    """Both names of one key resolve, to that one key, on every backend."""

    def test_the_second_spellings_are_not_already_in_the_vocabulary(self):
        # Or this class checks nothing the first one does not.
        for second, first in SECOND_SPELLINGS.items():
            self.assertNotIn(second, VOCABULARY)
            self.assertIn(first, VOCABULARY)

    def test_windows(self):
        for second, first in SECOND_SPELLINGS.items():
            with self.subTest(key=second):
                self.assertEqual(
                    win32.virtual_key_code(second), win32.virtual_key_code(first)
                )

    def test_portal(self):
        for second, first in SECOND_SPELLINGS.items():
            with self.subTest(key=second):
                self.assertEqual(
                    portal._keysym_for_name(second), portal._keysym_for_name(first)
                )

    def test_macos(self):
        for second, first in SECOND_SPELLINGS.items():
            with self.subTest(key=second):
                resolved = macquartz._key_name(second)
                self.assertIsNotNone(macquartz._KEYCODES.get(resolved))
                self.assertEqual(resolved, macquartz._key_name(first))

    def test_ydotool(self):
        from pyguitest.backends.input import _ydotool_key_code

        for second, first in SECOND_SPELLINGS.items():
            with self.subTest(key=second):
                self.assertEqual(_ydotool_key_code(second), _ydotool_key_code(first))

    def test_uinput(self):
        try:
            from evdev import ecodes
        except Exception:  # noqa: BLE001 - evdev is an optional extra
            self.skipTest("evdev is not installed, so its names cannot be checked")
        backend = object.__new__(uinput.UinputBackend)
        backend._ecodes = ecodes
        for second, first in SECOND_SPELLINGS.items():
            with self.subTest(key=second):
                self.assertEqual(backend._keycode(second), backend._keycode(first))

    def test_x11(self):
        try:
            from Xlib import XK
        except ImportError:
            self.skipTest("python-xlib is not installed")
        for second, first in SECOND_SPELLINGS.items():
            with self.subTest(key=second):
                self.assertNotEqual(XK.string_to_keysym(second), 0)
                self.assertEqual(
                    XK.string_to_keysym(second), XK.string_to_keysym(first)
                )


_RECORDED_TEXT = """
    KP_Add KP_Subtract KP_Multiply KP_Divide KP_Decimal KP_Enter KP_Equal
    KP_Home KP_End KP_Prior KP_Next KP_Page_Up KP_Page_Down KP_Left KP_Up
    KP_Right KP_Down KP_Insert KP_Delete KP_Separator KP_Begin ISO_Left_Tab
    Sys_Req Clear Undo Redo Find Select
"""
RECORDED_KEYS = (
    *_RECORDED_TEXT.split(),
    *(f"KP_{digit}" for digit in range(10)),
    *(f"F{number}" for number in range(1, 25)),
)
"""Names a recording made on X11 or Wayland can hold beside the documented ones."""


class TestEveryRecordedNameIsAKeyEverywhere(unittest.TestCase):
    """A key one backend names is never "not a key" on another.

    Either it resolves or this desktop has no such key, which is
    `CapabilityUnsupported`. `ValueError` says the script is wrong, and it is
    the same script.
    """

    def _resolvers(self):
        from pyguitest.backends.input import _ydotool_key_code

        mac = object.__new__(macquartz.MacquartzBackend)
        resolvers = {
            "ydotool": _ydotool_key_code,
            "macquartz": mac._keycode,
            "portal": portal._keysym_for_name,
        }
        modules = uinput._evdev()
        if modules is not None:
            backend = object.__new__(uinput.UinputBackend)
            backend._ecodes = modules[2]
            resolvers["uinput"] = backend._keycode
        win = object.__new__(win32.Win32Backend)
        resolvers["win32"] = win._virtual_key
        return resolvers

    def test_none_of_them_is_an_unknown_name(self):
        for backend, resolve in self._resolvers().items():
            for key in RECORDED_KEYS:
                with self.subTest(backend=backend, key=key):
                    with contextlib.suppress(CapabilityUnsupported):
                        resolve(key)

    def test_the_keypads_second_layer_is_the_key_it_stands_for(self):
        for backend, resolve in self._resolvers().items():
            if backend == "portal":  # a keysym transport: they are two keysyms
                continue
            for name in ("Home", "End", "Left", "Delete", "Page_Up"):
                with self.subTest(backend=backend, key=name):
                    self.assertEqual(resolve(f"KP_{name}"), resolve(name))

    def test_a_new_name_did_not_rename_a_key(self):
        # The recorder asks for a code's name, and the first one listed wins.
        self.assertEqual(
            win32.key_name_for_virtual_key(win32.VK["VK_OEM_PLUS"]), "equal"
        )
        self.assertEqual(win32.key_name_for_virtual_key(win32.VK["VK_HOME"]), "home")


class TestMediaKeysAreTheSameKeysEverywhere(unittest.TestCase):
    """Volume, playback and browser keys, in X11's spelling and python-xlib's."""

    def _both(self, resolve, name):
        found = resolve(name)
        self.assertEqual(found, resolve(name.replace("XF86", "XF86_", 1)))
        return found

    def test_windows(self):
        for name, (_, _, _, code) in MEDIA_KEYS.items():
            with self.subTest(key=name):
                self.assertEqual(self._both(win32.virtual_key_code, name), code)
                self.assertIn(code, win32._EXTENDED_VK_CODES)

    def test_portal(self):
        for name, (keysym, _, _, _) in MEDIA_KEYS.items():
            with self.subTest(key=name):
                self.assertEqual(self._both(portal._keysym_for_name, name), keysym)

    def test_a_mac_says_it_has_no_such_key(self):
        mac = object.__new__(macquartz.MacquartzBackend)
        for name in MEDIA_KEYS:
            with self.subTest(key=name), self.assertRaises(CapabilityUnsupported):
                mac._keycode(name)

    def test_uinput_sends_what_ydotool_does(self):
        from pyguitest.backends.input import _ydotool_key_code

        modules = uinput._evdev()
        if modules is None:
            self.skipTest("evdev is not installed, so its names cannot be checked")
        backend = object.__new__(uinput.UinputBackend)
        backend._ecodes = modules[2]
        for name in MEDIA_KEYS:
            with self.subTest(key=name):
                code = self._both(backend._keycode, name)
                self.assertEqual(self._both(_ydotool_key_code, name), str(code))

    def test_x11_finds_the_keysym_under_either_spelling(self):
        from pyguitest.backends import x11

        bundle = x11._xlib()
        if bundle is None:
            self.skipTest("python-xlib is not installed")
        backend = object.__new__(x11.X11Backend)
        backend._XK = bundle[1]
        backend._refresh_keymap = lambda: None
        backend._display = mock.Mock()
        backend._display.keysym_to_keycode.side_effect = lambda keysym: keysym
        for name, (keysym, _, _, _) in MEDIA_KEYS.items():
            with self.subTest(key=name):
                self.assertEqual(self._both(backend._keycode, name), keysym)


class TestThePortalKnowsTheDocumentedNames(unittest.TestCase):
    """The portal backend, which the conformance above never included.

    It translates names through a table of its own like the other three, and
    was the one backend this file did not import -- which is how it came to
    refuse a spelling the rest accepted with nothing here to say so.
    """

    def test_portal_translates_every_documented_name(self):
        for name in VOCABULARY:
            with self.subTest(key=name):
                self.assertIsInstance(portal._keysym_for_name(name), int)


class TestEveryBraceAliasResolvesOnEveryBackend(unittest.TestCase):
    """The `{CAP}`-style abbreviations, in the direction nothing checked.

    The tests above resolve `VOCABULARY` -- the X11 key *names* -- against
    each backend's translation table. The alias table is a second,
    independent vocabulary: `sendkeys.py` looks a brace token up in the
    KEY_EVENT provider's own `KEY_ALIASES` and falls back to the raw token,
    so an alias a backend omits is handed to `press_key` verbatim and
    refused there. Nothing asked whether each backend's table covers the
    portable one, so nine aliases were unreachable on macOS -- `{CAP}` among
    them, while `press_key("Caps_Lock")` worked on the same Mac -- and the
    table's own docstring miscounted them as seven.

    A backend may still omit an alias, but it has to say so here, which is
    what keeps the docstrings' claims honest.
    """

    PORTABLE = GUIBackend.KEY_ALIASES

    NO_MAC_KEY = frozenset({"BRE", "CAN", "INS", "MNU", "NUM", "PAU", "PRT", "SCR"})
    """Aliases a Mac keyboard has no key for; each must also lack a keycode."""

    NO_STANDARD_EVDEV_KEY = frozenset({"BRE", "CAN", "HEL"})
    """Aliases with no settled evdev equivalent on an ordinary keyboard."""

    def test_macos_covers_every_portable_alias_but_its_declared_exceptions(self):
        missing = set(self.PORTABLE) - set(macquartz.MacquartzBackend.KEY_ALIASES)
        self.assertEqual(missing, set(self.NO_MAC_KEY))

    def test_the_macos_alias_exceptions_really_have_no_key(self):
        """Both directions, so the exception list cannot grow by assumption."""
        for alias in sorted(self.NO_MAC_KEY):
            resolved = macquartz._key_name(self.PORTABLE[alias])
            with self.subTest(alias=alias):
                self.assertIsNone(
                    macquartz._KEYCODES.get(resolved),
                    f"{alias} is listed as a key a Mac lacks, but "
                    f"{resolved!r} has a keycode -- map the alias instead",
                )

    def test_uinput_covers_every_portable_alias_but_its_declared_exceptions(self):
        missing = set(self.PORTABLE) - set(uinput.UinputBackend.KEY_ALIASES)
        self.assertEqual(missing, set(self.NO_STANDARD_EVDEV_KEY))

    def test_every_alias_a_backend_does_map_names_a_key_it_knows(self):
        for alias, target in sorted(macquartz.MacquartzBackend.KEY_ALIASES.items()):
            with self.subTest(backend="macquartz", alias=alias):
                known = (
                    macquartz._KEYCODES.get(target) is not None
                    or target in macquartz._MODIFIER_FLAGS
                )
                self.assertTrue(known, f"{alias} -> {target!r} is not a key")


class TestOneExceptionTypePerFailureKind(unittest.TestCase):
    """`Session.send_keys` documents two failure types; backends disagreed.

    The contract, from its own docstring: "A `ValueError` means the string
    itself is wrong: a character with no static key mapping, malformed `{}`
    syntax, or a `{}` name that is not a key at all. A
    `CapabilityUnsupported` means the string is fine and this *desktop*
    cannot serve it."

    For a name nothing resolves, x11, uinput, win32 and portal raised
    `ValueError`; macquartz raised `CapabilityUnsupported` and eiinput a bare
    `PyGUITestError`. Neither is a `ValueError` -- they share no ancestor but
    `Exception` -- so the documented `except ValueError` caught nothing on
    macOS and nothing on a libei-driven Wayland session, and eiinput
    collapsed both halves of the contract into one unclassifiable type.
    """

    UNKNOWN = "Nonexistent_Key"

    def test_the_two_documented_types_are_unrelated(self):
        # Which is why picking the wrong one is not a cosmetic difference.
        self.assertFalse(issubclass(CapabilityUnsupported, ValueError))
        self.assertFalse(issubclass(PyGUITestError, ValueError))

    def test_macquartz_refuses_an_unknown_name_as_a_value_error(self):
        backend = object.__new__(macquartz.MacquartzBackend)
        with self.assertRaises(ValueError):
            backend._keycode(self.UNKNOWN)

    def test_macquartz_refuses_an_omitted_portable_alias_as_unsupported(self):
        """The abbreviation has to be classified like the name it stands for.

        `send_keys("{INS}")` reaches `_keycode` as the *alias*: `KeySender.brace`
        resolves it against this backend's own table, finds nothing there, and
        passes "INS" through. Classified against the portable vocabulary --
        which holds the spelled-out "insert" -- the abbreviation missed and
        every one of the seven aliases a Mac lacks raised `ValueError`, while
        `{Insert}` on the same Mac raised `CapabilityUnsupported`. Two answers
        for one key, and the abbreviation is the spelling a ported
        X11::GUITest script actually uses.
        """
        backend = object.__new__(macquartz.MacquartzBackend)
        omitted = set(GUIBackend.KEY_ALIASES) - set(
            macquartz.MacquartzBackend.KEY_ALIASES
        )
        self.assertTrue(omitted, "nothing is omitted, so this proves nothing")
        for alias in sorted(omitted):
            with self.subTest(alias=alias):
                with self.assertRaises(CapabilityUnsupported):
                    backend._keycode(alias)
                # And the name it stands for agrees, which is the point.
                with self.assertRaises(CapabilityUnsupported):
                    backend._keycode(GUIBackend.KEY_ALIASES[alias])

    def test_uinput_refuses_an_unknown_name_as_a_value_error(self):
        try:
            from evdev import ecodes
        except Exception:  # noqa: BLE001 - evdev is an optional extra
            self.skipTest("evdev is not installed")
        backend = object.__new__(uinput.UinputBackend)
        backend._ecodes = ecodes
        with self.assertRaises(ValueError):
            backend._keycode(self.UNKNOWN)

    def test_a_key_no_ordinary_keyboard_sends_is_unsupported_not_unknown(self):
        """`{HEL}` and `{Help}` are one key, and it is not a typo."""
        from pyguitest.backends.input import _ydotool_key_code

        resolvers = {"ydotool": _ydotool_key_code}
        modules = uinput._evdev()  # None where the optional extra is absent
        if modules is not None:
            backend = object.__new__(uinput.UinputBackend)
            backend._ecodes = modules[2]
            resolvers["uinput"] = backend._keycode
        for name, resolve in resolvers.items():
            for key in (*sorted(KEYS_NO_STANDARD_KEYBOARD_EMITS), "BRE", "CAN", "HEL"):
                with self.subTest(backend=name, key=key):
                    with self.assertRaises(CapabilityUnsupported):
                        resolve(key)
            with self.subTest(backend=name, key=self.UNKNOWN):
                with self.assertRaises(ValueError):
                    resolve(self.UNKNOWN)

    def test_no_key_event_backend_raises_the_bare_base_class(self):
        """The shape eiinput had: a failure neither documented type covers.

        Read from the source of each resolver, because constructing these
        backends needs their platform. A bare `PyGUITestError` for a key
        name is what this forbids; the two documented types both remain
        available, and `CapabilityUnsupported` is itself a `PyGUITestError`,
        so the check is for the *bare* spelling at a raise.
        """
        from pyguitest.backends import eiinput

        source = inspect.getsource(eiinput.LibeiBackend._resolve_name)
        self.assertNotIn("raise PyGUITestError(", source)
        self.assertIn("raise ValueError(", source)
        self.assertIn("raise CapabilityUnsupported(", source)


if __name__ == "__main__":
    unittest.main()
