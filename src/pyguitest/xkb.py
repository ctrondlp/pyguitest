"""Resolve characters to keycodes through a compositor-supplied XKB keymap.

This is what makes libei typing keymap-*safe*, and the reason `eiinput.py`
can offer TEXT_ENTRY at all. Every other injection path in this package
either sends abstract keysyms and lets the compositor resolve them
(`portal.py`) or sends raw scancodes from a US-layout table -- which is
`uinput.py` here, and ydotool outside this package. Scancodes carry no
layout, so both are keymap-dependent in the same way: the constraint
`uinput.py` already warns about for TEXT_ENTRY, rather than a flaw in either
one, and the reason a non-US layout silently gets different characters.

libei takes neither. `ei_device_keyboard_key()` wants a keycode, and the
compositor applies *the keymap it handed the client* to interpret it. So
the mapping is not a guess: read that keymap, and which keycode produces
which character is a fact you can look up. That is all this module does.

A ctypes binding rather than a dependency: the whole surface needed is a
dozen libxkbcommon calls, and every desktop this package targets already
has libxkbcommon.so.0 loaded -- adding a build-time Python dependency
(python-xkbcommon) to reach functions already resident in the process is a
poor trade. Importing is always safe where the library is absent;
`available()` reports it, matching the pattern in `portal.py`/`uinput.py`.

Keycode bases differ by one constant and it bites every time: XKB keycodes
are evdev keycodes plus 8. libei speaks evdev, xkbcommon speaks XKB, so
every value crossing this boundary is converted exactly once, here.
"""

from __future__ import annotations

import ctypes

__all__ = ["Keymap", "available", "group_level_counts", "keysym_for_codepoint"]

_XKB_CONTEXT_NO_FLAGS = 0
_XKB_KEYMAP_FORMAT_TEXT_V1 = 1
_XKB_KEYMAP_COMPILE_NO_FLAGS = 0

EVDEV_OFFSET = 8
"""XKB keycode minus evdev keycode. Fixed by the X11 protocol's history."""

_KEY_UP, _KEY_DOWN = 0, 1
"""`enum xkb_key_direction`."""

_MODS_DEPRESSED, _MODS_LATCHED, _MODS_LOCKED = 1, 2, 4
"""`enum xkb_state_component`, the three modifier components."""

_REAL_MODS = 0xFF
"""The eight core modifiers -- Shift, Lock, Control, Mod1..Mod5 -- which are
the low byte of every XKB modifier mask. A level's mask and a key's effect
are compared on these: what a newer libxkbcommon adds above them are the
virtual names for the same bits."""

_CONVENTIONAL_MODIFIERS = frozenset(
    {
        42,  # KEY_LEFTSHIFT
        54,  # KEY_RIGHTSHIFT
        29,  # KEY_LEFTCTRL
        97,  # KEY_RIGHTCTRL
        56,  # KEY_LEFTALT
        100,  # KEY_RIGHTALT -- AltGr, and so ISO_Level3_Shift in practice
        125,  # KEY_LEFTMETA
        126,  # KEY_RIGHTMETA
        58,  # KEY_CAPSLOCK
        69,  # KEY_NUMLOCK
    }
)
"""Evdev codes for the keys a person would actually press for a modifier.

A keymap often binds one modifier keysym to several keycodes -- a French
layout reaches ISO_Level3_Shift through both RIGHTALT and a synthetic
<LVL3> key -- and the lowest-numbered match can be one no physical keyboard
has. Both work, since the compositor resolves whatever it is sent through
this same keymap, but pressing an obscure code is a poor bet against
compositors that sanity-check input. These are only ever used after the
keymap itself confirms they produce the modifier."""


_LIBRARY: list = []
"""The loaded library, or a recorded `None`. See `_library`.

A one-slot list rather than a module global so that a test patching
`_library` itself still bypasses this entirely, which every caller's tests
do."""


def _library():
    """Load libxkbcommon once, or return None where it is not present.

    Cached because `keysym_for_codepoint` is called per character typed
    above U+00FF, and a fresh `ctypes.CDLL` for each one is not free:
    measured here at 3.6 us of the 4.5 us that call took, against the
    33 us `x11.type_text` spends on a whole character. `CDLL` also never
    `dlclose`s what it opened, so the uncached version added a dlopen
    reference per character for the life of the process.

    A failure to load is cached too, and deliberately: a machine without
    the library does not grow one mid-session, and `available()` is asked
    on paths that must not pay for finding that out twice.
    """
    if not _LIBRARY:
        try:
            _LIBRARY.append(ctypes.CDLL("libxkbcommon.so.0"))
        except OSError:
            _LIBRARY.append(None)
    return _LIBRARY[0]


_REQUIRED_SYMBOLS = (
    "xkb_context_new",
    "xkb_context_unref",
    "xkb_keymap_new_from_string",
    "xkb_keymap_unref",
    "xkb_keymap_min_keycode",
    "xkb_keymap_max_keycode",
    "xkb_keymap_num_layouts_for_key",
    "xkb_keymap_num_levels_for_key",
    "xkb_keymap_key_get_syms_by_level",
    "xkb_keymap_key_get_mods_for_level",
    "xkb_keymap_num_mods",
    "xkb_keymap_mod_get_name",
    "xkb_state_new",
    "xkb_state_unref",
    "xkb_state_update_key",
    "xkb_state_serialize_mods",
    "xkb_state_key_get_level",
    "xkb_utf32_to_keysym",
    "xkb_keysym_from_name",
)
"""Every symbol `_bind` configures. Kept in sync with it by hand -- there is
no introspection that would derive one from the other automatically."""


def available() -> bool:
    """Whether libxkbcommon can be loaded here.

    Checks every symbol this module needs, not just the library file
    itself. A library old enough
    to be missing one (measured: 0.3.0 from 2013, which predates
    xkb_keymap_min_keycode) still `dlopen`s fine; only `_bind` touching the
    missing name raises, which is too late for a caller deciding whether to
    offer TEXT_ENTRY at all.
    """
    lib = _library()
    if lib is None:
        return False
    return all(hasattr(lib, name) for name in _REQUIRED_SYMBOLS)


def keysym_for_codepoint(codepoint: int) -> int:
    """The keysym libxkbcommon assigns a Unicode codepoint, or 0.

    The whole of `xkb_utf32_to_keysym` and none of the keymap machinery
    around it, because the question it answers is useful on its own and to
    a caller with no keymap string to compile: *which* of the two or three
    keysyms that denote a character is the one a keyboard layout actually
    binds. Unicode gives every character the arithmetic keysym
    `0x01000000 | codepoint`, but a layout's own symbol files predate that
    rule and use the legacy name -- Polish s-acute is `sacute` (0x1b6),
    Russian ef is `Cyrillic_ef` (0x6c6), the euro sign is `EuroSign`
    (0x20ac) -- and libxkbcommon ships the full table mapping one to the
    other. Measured against libxkbcommon here: those three codepoints
    answer exactly those legacy values, and U+4E2D, which no legacy keysym
    covers, answers the arithmetic 0x1004e2d.

    0 where the library is absent or too old to export the symbol, which
    is the same "ask something else" answer `available()` exists to give:
    every caller has an arithmetic fallback, and a wrong keysym would be
    worse than no keysym.
    """
    lib = _library()
    if lib is None:
        return 0
    try:
        resolve = lib.xkb_utf32_to_keysym
    except AttributeError:
        return 0
    resolve.argtypes = [ctypes.c_uint32]
    resolve.restype = ctypes.c_uint32
    return int(resolve(codepoint))


class _RuleNames(ctypes.Structure):
    """`struct xkb_rule_names`: the RMLVO a keymap is compiled from."""

    _fields_ = [
        ("rules", ctypes.c_char_p),
        ("model", ctypes.c_char_p),
        ("layout", ctypes.c_char_p),
        ("variant", ctypes.c_char_p),
        ("options", ctypes.c_char_p),
    ]


def group_level_counts(names):
    """How many shift levels each (keycode, group) has, or None.

    `names` is the RMLVO 5-tuple `(rules, model, layout, variant, options)`
    a desktop sets -- exactly what the X server records in `_XKB_RULES_NAMES`
    -- and the answer is `{(keycode, group): levels}` over every key the
    compiled keymap defines. The keycodes are **X11 keycodes** (q is 24),
    not evdev scancodes: a keymap compiled from the `evdev` rules names its
    keys in the X server's own keycode space, so a caller holding an X11
    keycode looks it up directly. Measured: `num_levels_for_key(km, 24, 0)`
    is 4 under `us(intl)` and 2 under plain `us`.

    This is the one fact the flattened core keymap `GetKeyboardMapping`
    returns cannot carry: it interleaves the groups and appends their extra
    levels, so a core index past the base pairs means a (group, level) whose
    group can only be recovered from the groups' *widths*, and a trailing
    NoSymbol is indistinguishable from an absent level. libxkbcommon keeps
    the widths, and `xkb_keymap_num_levels_for_key` reads them. The X11
    backend uses this to refuse a character that sits at a core index
    belonging to an inactive group rather than type it under the active one
    -- see `X11Backend._active_group_level_counts`.

    None where libxkbcommon is absent, too old for `xkb_keymap_new_from_names`,
    or cannot compile these names (no XKB data files, a bad RMLVO): the
    caller then has no authoritative widths and falls back to the core map's
    own layout, which is right wherever the first group is four levels wide.
    """
    lib = _library()
    if lib is None:
        return None
    try:
        new_from_names = lib.xkb_keymap_new_from_names
        num_layouts = lib.xkb_keymap_num_layouts_for_key
        num_levels = lib.xkb_keymap_num_levels_for_key
        first = lib.xkb_keymap_min_keycode
        last = lib.xkb_keymap_max_keycode
    except AttributeError:
        return None
    p = ctypes.c_void_p
    u32 = ctypes.c_uint32
    new_from_names.argtypes = [p, ctypes.POINTER(_RuleNames), ctypes.c_int]
    new_from_names.restype = p
    num_layouts.argtypes = [p, u32]
    num_layouts.restype = u32
    num_levels.argtypes = [p, u32, u32]
    num_levels.restype = u32
    first.argtypes = last.argtypes = [p]
    first.restype = last.restype = u32
    lib.xkb_context_new.argtypes = [ctypes.c_int]
    lib.xkb_context_new.restype = p
    lib.xkb_context_unref.argtypes = [p]
    lib.xkb_keymap_unref.argtypes = [p]

    def field(value):
        # An empty rules/model/layout/variant is passed as NULL so
        # libxkbcommon takes its own default -- which is what an absent RMLVO
        # slot means for those.
        return value.encode("utf-8") if value else None

    rules, model, layout, variant, options = names
    rmlvo = _RuleNames(
        rules=field(rules),
        model=field(model),
        layout=field(layout),
        variant=field(variant),
        # Options is the exception: libxkbcommon reads NULL as "apply
        # `XKB_DEFAULT_OPTIONS`" but an empty string as "no options at all",
        # and the two produce different keymaps when that variable is set
        # (`eurosign:e` adds a level, say). `_XKB_RULES_NAMES` records what
        # the server actually used, so an empty options field means no
        # options, and passing NULL would compile widths for a configuration
        # the server is not running. Encoded as `b""`, never None.
        options=options.encode("utf-8"),
    )
    context = lib.xkb_context_new(_XKB_CONTEXT_NO_FLAGS)
    if not context:
        return None
    keymap = new_from_names(context, ctypes.byref(rmlvo), _XKB_KEYMAP_COMPILE_NO_FLAGS)
    if not keymap:
        lib.xkb_context_unref(context)
        return None
    try:
        counts = {}
        for keycode in range(first(keymap), last(keymap) + 1):
            groups = num_layouts(keymap, keycode)
            if not groups:
                continue
            for group in range(groups):
                counts[(keycode, group)] = int(num_levels(keymap, keycode, group))
        return counts
    finally:
        lib.xkb_keymap_unref(keymap)
        lib.xkb_context_unref(context)


def _bind(lib):
    """Declare the argument and return types ctypes cannot infer.

    Omitting these is the classic ctypes bug: pointers get truncated to
    32 bits on a 64-bit build and the failure looks like a corrupt keymap
    rather than a missing declaration.
    """
    p = ctypes.c_void_p
    u32 = ctypes.c_uint32
    lib.xkb_context_new.argtypes = [ctypes.c_int]
    lib.xkb_context_new.restype = p
    lib.xkb_context_unref.argtypes = [p]
    lib.xkb_context_unref.restype = None
    lib.xkb_keymap_new_from_string.argtypes = [
        p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
    ]
    lib.xkb_keymap_new_from_string.restype = p
    lib.xkb_keymap_unref.argtypes = [p]
    lib.xkb_keymap_unref.restype = None
    lib.xkb_keymap_min_keycode.argtypes = [p]
    lib.xkb_keymap_min_keycode.restype = u32
    lib.xkb_keymap_max_keycode.argtypes = [p]
    lib.xkb_keymap_max_keycode.restype = u32
    lib.xkb_keymap_num_layouts_for_key.argtypes = [p, u32]
    lib.xkb_keymap_num_layouts_for_key.restype = u32
    lib.xkb_keymap_num_levels_for_key.argtypes = [p, u32, u32]
    lib.xkb_keymap_num_levels_for_key.restype = u32
    lib.xkb_keymap_key_get_syms_by_level.argtypes = [
        p,
        u32,
        u32,
        u32,
        ctypes.POINTER(ctypes.POINTER(u32)),
    ]
    lib.xkb_keymap_key_get_syms_by_level.restype = ctypes.c_int
    lib.xkb_keymap_key_get_mods_for_level.argtypes = [
        p,
        u32,
        u32,
        u32,
        ctypes.POINTER(u32),
        ctypes.c_size_t,
    ]
    lib.xkb_keymap_key_get_mods_for_level.restype = ctypes.c_size_t
    lib.xkb_keymap_num_mods.argtypes = [p]
    lib.xkb_keymap_num_mods.restype = u32
    lib.xkb_keymap_mod_get_name.argtypes = [p, u32]
    lib.xkb_keymap_mod_get_name.restype = ctypes.c_char_p
    lib.xkb_state_new.argtypes = [p]
    lib.xkb_state_new.restype = p
    lib.xkb_state_unref.argtypes = [p]
    lib.xkb_state_unref.restype = None
    lib.xkb_state_update_key.argtypes = [p, u32, ctypes.c_int]
    lib.xkb_state_update_key.restype = ctypes.c_int
    lib.xkb_state_serialize_mods.argtypes = [p, ctypes.c_int]
    lib.xkb_state_serialize_mods.restype = u32
    lib.xkb_state_key_get_level.argtypes = [p, u32, u32]
    lib.xkb_state_key_get_level.restype = u32
    lib.xkb_utf32_to_keysym.argtypes = [u32]
    lib.xkb_utf32_to_keysym.restype = u32
    lib.xkb_keysym_from_name.argtypes = [ctypes.c_char_p, ctypes.c_int]
    lib.xkb_keysym_from_name.restype = u32
    return lib


class Keymap:
    """A compiled XKB keymap, queried for how to type a character."""

    def __init__(self, text: str) -> None:
        """Compile `text`, the keymap string a compositor handed over."""
        lib = _library()
        if lib is None:
            raise RuntimeError("libxkbcommon.so.0 is not available")
        try:
            self._lib = _bind(lib)
        except AttributeError as exc:
            raise RuntimeError(
                f"libxkbcommon.so.0 is missing a required symbol: {exc}"
            ) from exc
        self._context = self._lib.xkb_context_new(_XKB_CONTEXT_NO_FLAGS)
        if not self._context:
            raise RuntimeError("xkb_context_new() failed")
        self._keymap = self._lib.xkb_keymap_new_from_string(
            self._context,
            text.encode("utf-8"),
            _XKB_KEYMAP_FORMAT_TEXT_V1,
            _XKB_KEYMAP_COMPILE_NO_FLAGS,
        )
        if not self._keymap:
            self._lib.xkb_context_unref(self._context)
            self._context = None
            raise RuntimeError("the keymap did not compile")
        self._routes: dict[int, list[tuple[int, int, tuple[int, ...]]]] = {}
        """keysym -> every (xkb keycode, level, masks) that carries it."""
        self._resolved: dict[int, tuple[int, tuple[int, ...]] | None] = {}
        self._modifier_keys: list[tuple[int, int]] | None = None
        self._lock_keys: set[int] = set()
        self._build_index()

    def close(self) -> None:
        """Release the keymap and context."""
        if getattr(self, "_keymap", None):
            self._lib.xkb_keymap_unref(self._keymap)
            self._keymap = None
        if getattr(self, "_context", None):
            self._lib.xkb_context_unref(self._context)
            self._context = None

    def __del__(self):
        """Release the keymap when it is collected; close() does the work."""
        self.close()

    def __enter__(self):
        """Return self; nothing needs building before the first lookup."""
        return self

    def __exit__(self, *exc):
        """Close the keymap on the way out, and never swallow the exception."""
        self.close()
        return False

    # -- index building ----------------------------------------------------

    def _mod_names(self):
        """Modifier index -> name, as this keymap names them."""
        names = {}
        for index in range(self._lib.xkb_keymap_num_mods(self._keymap)):
            raw = self._lib.xkb_keymap_mod_get_name(self._keymap, index)
            if raw:
                names[index] = raw.decode("utf-8")
        return names

    def _syms_at(self, keycode, layout, level):
        """The keysyms a key produces at one layout/level."""
        syms = ctypes.POINTER(ctypes.c_uint32)()
        count = self._lib.xkb_keymap_key_get_syms_by_level(
            self._keymap, keycode, layout, level, ctypes.byref(syms)
        )
        return [syms[i] for i in range(count)]

    def _masks_at(self, keycode, layout, level):
        """Every modifier mask that selects one level, fewest modifiers first.

        Fewest held is the least surprising way to reach a level, and puts
        plain Shift ahead of a Caps_Lock-based route to the same capital.
        All of them are kept, not only the first: which one can actually be
        *pressed* is not known until `_resolve` has looked for the keys.
        """
        masks = (ctypes.c_uint32 * 16)()
        count = self._lib.xkb_keymap_key_get_mods_for_level(
            self._keymap, keycode, layout, level, masks, 16
        )
        found = {int(masks[i]) for i in range(count)} or {0}
        return tuple(sorted(found, key=lambda mask: (bin(mask).count("1"), mask)))

    @staticmethod
    def _needed_mods(mod_names, mask):
        """The names of the modifiers `mask` selects, in ascending index order.

        Walks the real modifier indices (`mod_names`'s keys), not
        `range(len(mod_names))`: `_mod_names` skips any index whose name is
        NULL, so the dict has holes, and the truncated range both stops short
        of a named modifier sitting at a high index -- dropping it, e.g. an
        AltGr/ISO_Level3_Shift at a bit the range never reaches, so the
        character would be typed WITHOUT its needed modifier -- and wastes
        steps on unnamed low indices.
        """
        return tuple(mod_names[i] for i in sorted(mod_names) if mask & (1 << i))

    def _build_index(self):
        """Record every key and level that carries each keysym.

        Only layout 0 is indexed. A multi-layout keymap (a user with two
        languages configured) would need a layout switch to reach the
        others, which is a stateful operation this does not attempt --
        typing is resolved against the layout that is active.

        Every route is kept. This used to keep one per keysym -- whichever
        the keycode-ordered walk met first -- and `_resolve` gave up when
        that one could not be pressed. On the Neo family of layouts the
        first key carrying `Tab` holds it at a level behind a modifier, so
        `for_name("Tab")` answered None with the ordinary Tab key sitting
        further along; arrows, Home, End, Delete, comma and period went the
        same way, 123 keysyms in all on `de(neo)`.
        """
        first = self._lib.xkb_keymap_min_keycode(self._keymap)
        last = self._lib.xkb_keymap_max_keycode(self._keymap)
        for keycode in range(first, last + 1):
            if not self._lib.xkb_keymap_num_layouts_for_key(self._keymap, keycode):
                continue
            levels = self._lib.xkb_keymap_num_levels_for_key(self._keymap, keycode, 0)
            for level in range(levels):
                masks = self._masks_at(keycode, 0, level)
                for keysym in self._syms_at(keycode, 0, level):
                    self._routes.setdefault(keysym, []).append((keycode, level, masks))
        for routes in self._routes.values():
            # Simplest first: fewest modifiers, then the lowest level, then
            # the lowest keycode -- the order the single kept route was
            # documented to have and, walking keycodes outermost, did not.
            routes.sort(
                key=lambda route: (bin(route[2][0]).count("1"), route[1], route[0])
            )

    def _modifier_key_effects(self):
        """`(mask, xkb keycode)` for every key that engages a modifier while held.

        Asked of the keymap rather than assumed from names: each key is
        pressed in a fresh state and the modifiers it *depresses* are read
        back. A name table stood here -- Mod5 and Mod3 both "ISO_Level3_Shift
        or Alt_R" -- and was wrong wherever a layout binds a modifier to
        something else. xkeyboard-config puts the fifth level on Mod3 behind
        `ISO_Level5_Shift`; on `ca(multix)` the table held AltGr for it, so
        `ø` typed `§`, `œ` typed `€`, and 73 keysyms resolved to a key
        that produced something else or nothing.

        Ordered so the first key that fits is the one to press: plain
        modifiers before locking ones, and keys a real keyboard has
        (`_CONVENTIONAL_MODIFIERS`) before synthetic ones. A *locking* key
        -- Num Lock, Caps Lock -- engages its modifier while held like any
        other, and is the only way to some levels: the keypad digits sit
        behind Num Lock alone on a current xkeyboard-config. It is last
        because holding one has a cost the others do not, which
        `lock_keys` is there to let a caller undo. A latching key is left
        out altogether; what it leaves behind is spent by the next key
        pressed, which is not this module's to arrange.
        """
        if self._modifier_keys is None:
            lib = self._lib
            found = []
            first = lib.xkb_keymap_min_keycode(self._keymap)
            last = lib.xkb_keymap_max_keycode(self._keymap)
            for keycode in range(first, last + 1):
                state = lib.xkb_state_new(self._keymap)
                if not state:
                    continue
                try:
                    lib.xkb_state_update_key(state, keycode, _KEY_DOWN)
                    held = lib.xkb_state_serialize_mods(state, _MODS_DEPRESSED)
                    lib.xkb_state_update_key(state, keycode, _KEY_UP)
                    latched = lib.xkb_state_serialize_mods(state, _MODS_LATCHED)
                    locked = lib.xkb_state_serialize_mods(state, _MODS_LOCKED)
                finally:
                    lib.xkb_state_unref(state)
                if not held & _REAL_MODS or latched:
                    continue
                found.append((held & _REAL_MODS, keycode))
                if locked:
                    self._lock_keys.add(keycode)
            found.sort(
                key=lambda entry: (
                    entry[1] in self._lock_keys,
                    entry[1] - EVDEV_OFFSET not in _CONVENTIONAL_MODIFIERS,
                    entry[1],
                )
            )
            self._modifier_keys = found
        return self._modifier_keys

    @property
    def lock_keys(self) -> frozenset[int]:
        """Evdev codes of the modifier keys that lock -- Num Lock, Caps Lock.

        A route from `for_char`/`for_name` may hold one of these, and
        releasing it leaves the lock *toggled*: on when it was off, off
        when it was on. Tapping the same key once more after the release
        puts the lock back whichever it was -- held while locked, a lock
        key unlocks on release and the tap locks again; held while
        unlocked, it locks and the tap unlocks. A caller that sends the
        route owes that tap, or typing a keypad digit flips the user's
        Num Lock.
        """
        self._modifier_key_effects()
        return frozenset(code - EVDEV_OFFSET for code in self._lock_keys)

    def _keys_for_mask(self, mask):
        """Xkb keycodes that together hold exactly `mask`, or None.

        Each key chosen engages only modifiers the mask wants, so nothing
        extra is held; None where some wanted modifier has no such key.
        """
        wanted = mask & _REAL_MODS
        chosen, held = [], 0
        for effect, keycode in self._modifier_key_effects():
            if held == wanted:
                break
            if effect & ~wanted or not effect & ~held:
                continue
            chosen.append(keycode)
            held |= effect
        return chosen if held == wanted else None

    def _reaches(self, keycode, level, modifier_keys):
        """Whether holding `modifier_keys` really puts `keycode` at `level`.

        The keymap's own answer, from a state with those keys down. It is
        what makes a resolved route a measurement rather than an inference:
        whatever this module got wrong about masks or keys, a route that
        would type something else is not returned.
        """
        lib = self._lib
        state = lib.xkb_state_new(self._keymap)
        if not state:
            return False
        try:
            for modifier in modifier_keys:
                lib.xkb_state_update_key(state, modifier, _KEY_DOWN)
            return lib.xkb_state_key_get_level(state, keycode, 0) == level
        finally:
            lib.xkb_state_unref(state)

    # -- lookups -----------------------------------------------------------

    def keysym_for_char(self, char: str) -> int:
        r"""The keysym for a single character, or 0 if it has none.

        `\n` is redirected to Return rather than asked of libxkbcommon.
        `xkb_utf32_to_keysym(0x0A)` answers XKB_KEY_Linefeed, which is a
        real keysym and a real entry on the US keymap (evdev 101,
        KEY_LINEFEED) -- so the lookup succeeded and typing a newline
        pressed a key no physical keyboard has and no application treats
        as Enter. Every other backend here maps `\n` to Enter/Return
        (see uinput.py's `_PLAIN` and x11.py's `_CONTROL_KEYSYMS`), and
        callers write `type_text("name\n")` meaning exactly that.

        The other control characters need no such help: libxkbcommon
        already answers Return for `\r`, Tab for `\t`, BackSpace for
        `\b` and Escape for `\x1b`.
        """
        if char == "\n":
            return self.keysym_for_name("Return")
        return self._lib.xkb_utf32_to_keysym(ord(char))

    def keysym_for_name(self, name: str) -> int:
        """The keysym named `name` (e.g. 'Return'), or 0 if unknown."""
        return self._lib.xkb_keysym_from_name(name.encode("utf-8"), 0)

    def _resolve(self, keysym):
        """The keycode and modifiers for a keysym, or None if it cannot be pressed.

        The first route, simplest first, whose modifiers this keymap has
        plain keys for and which the keymap confirms lands on the level
        that carries the keysym. Remembered, since a keymap does not change.
        """
        if keysym not in self._resolved:
            self._resolved[keysym] = self._first_pressable(keysym)
        return self._resolved[keysym]

    def _first_pressable(self, keysym):
        for keycode, level, masks in self._routes.get(keysym, ()):
            for mask in masks:
                modifiers = self._keys_for_mask(mask)
                if modifiers is None or keycode in modifiers:
                    continue
                if self._reaches(keycode, level, modifiers):
                    return (
                        keycode - EVDEV_OFFSET,
                        tuple(code - EVDEV_OFFSET for code in modifiers),
                    )
        return None

    def for_char(self, char: str):
        """(evdev keycode, modifier evdev keycodes) to type `char`, or None.

        None means this keymap cannot produce the character at all -- on a
        US layout that is true of most accented letters, and the caller
        should say so rather than press something arbitrary.
        """
        keysym = self.keysym_for_char(char)
        return self._resolve(keysym) if keysym else None

    def for_name(self, name: str):
        """Same, for a named key such as 'Return' or 'F5'."""
        keysym = self.keysym_for_name(name)
        return self._resolve(keysym) if keysym else None
