"""Input injection on macOS: `CGEventPost`, and nothing else.

Split from `macos` because the two halves need different grants and different
PyObjC distributions. This one posts events and never calls an AX API, so it
preflights **PostEvent** (`kTCCServicePostEvent`) and not Accessibility --
Apple's own guidance is explicit that the Accessibility privilege is not what
`CGEventPost` requires, even though System Settings files the two under one
pane. Conflating them would make this backend refuse itself on a machine that
had granted exactly what it needs.

Coordinates here are global display space with the origin at the *top left* of
the primary display. That is not a choice this module gets to make: it is the
only space `CGEventPost` accepts, and it is the space `CGEventGetLocation`
answers in, which is why `pointer_position()` needs no grant at all on a Mac
and no translation either.

`CGEventPost` reports nothing. There is no return value meaning "the target
received it", so `INPUT_SYNC` is absent from `capabilities` rather than
implemented as a no-op -- a `sync()` that always returned True would be a lie
a test could be built on, which is the same reason ADR 004 calls it a
permanent refusal.

The *requesting* form of the grant is called only where a caller asks for it,
with `connect(backend="macquartz", backend_options={"request": True})`. A plain
`connect()` composes this backend too, and asks for nothing.

Requesting and *prompting* came apart under measurement, which is worth being
precise about because the ADR that chose this shape was written from the
documentation: on macOS 26.7, called from a process started in a terminal,
`CGRequestPostEventAccess()` put no dialog on screen and answered False -- see
docs/validation.md, where that is recorded as measured on one machine. The
grant itself is made by hand in System Settings > Privacy & Security >
Accessibility, and TCC then records the answer against the app that launched
this process (Terminal, or an IDE) or against the signed interpreter it runs,
rather than against a user or the virtualenv path this process starts from.
Over SSH there is no such app at all: tccd attributes the process to the
session's own `sshd-keygen-wrapper`, an Apple platform binary whose prompt
policy is "no prompt", so the SSH route grants nothing by asking and a row
filed by hand under that name does not match either.

With the grant in place the rest of this module is measured rather than
transcribed. The Unicode path carries an accented letter, a euro sign and a Han
character; `~` and a bare newline both break a line; named keys and held
modifiers arrive where they were aimed; `move_mouse` lands exactly where
`CGEventGetLocation` reads; and `scroll`'s sign is a reading rather than an
assumption. docs/validation.md has each of them, and the numbers.
"""

from __future__ import annotations

import importlib
import time
from typing import ClassVar

from ..capabilities import Capability, CapabilitySet
from ..errors import BackendUnavailable, CapabilityUnsupported
from . import _macapi
from .base import KEYS_NOT_EVERYWHERE, GUIBackend, media_key

__all__ = ["MacquartzBackend", "available", "client", "request_post_event"]

_PORTABLE_KEY_NAMES = KEYS_NOT_EVERYWHERE | {
    name.lower() for name in GUIBackend.KEY_ALIASES.values()
}
"""Key names this package documents as portable, lower-cased for lookup.

Mostly derived from `GUIBackend.KEY_ALIASES` rather than listed, so it cannot drift
from the vocabulary the book and `send_keys` promise. Its only use is telling
`Session.send_keys`' two documented failures apart on this backend: a name in
here that this Mac has no keycode for is a real key the *desktop* lacks, so
`CapabilityUnsupported`; a name that is not in here at all is not a key, so
`ValueError`. Collapsing both into one type broke a caller's fallback in one
direction and the documented `except ValueError` in the other.
"""

_NEEDED = (
    "CGEventCreateMouseEvent",
    "CGEventCreateScrollWheelEvent",
    "CGEventCreateKeyboardEvent",
    "CGEventCreate",
    "CGEventGetLocation",
    "CGEventPost",
    "CGEventSetFlags",
    "CGEventSetIntegerValueField",
    "CGEventSourceCreate",
    "CGEventKeyboardSetUnicodeString",
    "CGRequestPostEventAccess",
)
"""Quartz entry points this backend calls, by the names PyObjC gives them.

Only the functions, and every one of them: a missing symbol is a PyObjC too
old for this backend, which is a condition to report rather than an
AttributeError from inside `move_mouse`. The `kCG*` constants are deliberately
not listed -- they are read straight off `Quartz` at the call site, where the
documented name is its own documentation, and a test's fake module can answer
any `kCG*` name without a table of its own.
"""


def client():
    """PyObjC's `Quartz` module, or raise naming what is missing.

    The seam the tests replace, in the shape `tests/test_x11.py` established
    for `Xlib`: a fake module installed in `sys.modules` is what
    `importlib.import_module` finds, so nothing here needs a patch target of
    its own.
    """
    try:
        quartz = importlib.import_module("Quartz")
    except ImportError as exc:
        raise BackendUnavailable(
            "input injection on macOS needs PyObjC's Quartz, which is not "
            "importable here; install the 'macos' extra "
            f"(pip install 'pyguitest[macos]'): {exc}"
        ) from exc
    absent = [name for name in _NEEDED if not hasattr(quartz, name)]
    if absent:
        raise BackendUnavailable(
            f"Quartz does not provide {', '.join(absent)}, which CGEvent "
            "injection needs; the installed PyObjC is older than this backend "
            "is written against"
        )
    return quartz


def available() -> bool:
    """Whether CGEvent injection can be attempted from this process.

    Importability only. The PostEvent *grant* is a separate question, asked by
    `_macapi.post_event_allowed`, and a factory that folded the two into one
    answer would leave a caller unable to tell "install the extra" from
    "grant the permission" -- the distinction ADR 004's preflight/prompt split
    exists to keep.
    """
    try:
        client()
    except BackendUnavailable:
        return False
    return True


def request_post_event() -> bool:
    """Ask for the PostEvent grant, and return the status **as it stands**.

    `CGRequestPostEventAccess` is documented as the prompting form and is the
    closest thing to a request this package can make, but it does not put a
    dialog on screen here. Measured on macOS 26.7 from a process started in a
    terminal: it answered False and showed nothing. So nothing may read the
    return value as "the user's answer", and -- the part that changed -- no
    reader may be told that naming this backend offers them something to
    click. The grant comes from System Settings.

    Still called, and only from a constructor a caller passed `request=True`
    to, because that is where the request belongs. Everything automatic reads
    `_macapi.post_event_allowed` instead -- the preflight -- which is what
    `capabilities` uses to keep a live grant honest.
    """
    quartz = client()
    return bool(quartz.CGRequestPostEventAccess())


# -- keycodes --------------------------------------------------------------
#
# `kVK_*` from Carbon's `Events.h`, which is the only place Apple publishes
# them: `CGEventCreateKeyboardEvent` takes the number, PyObjC exposes no
# constant for it, and `Carbon` itself is a 32-bit-only framework that no
# 64-bit process can link. So this table is a transcription, and what it is
# transcribed *from* is worth naming for whoever checks it.
#
# The names are what this backend's press_key/release_key take, and they are
# deliberately the printed legend rather than a keysym: `minus`, `leftbracket`,
# `quote`. The layout is US, which is the whole reason `type_text` does not
# use this table at all -- see its docstring.

_KEYCODES = {
    "a": 0x00,
    "s": 0x01,
    "d": 0x02,
    "f": 0x03,
    "h": 0x04,
    "g": 0x05,
    "z": 0x06,
    "x": 0x07,
    "c": 0x08,
    "v": 0x09,
    "b": 0x0B,
    "q": 0x0C,
    "w": 0x0D,
    "e": 0x0E,
    "r": 0x0F,
    "y": 0x10,
    "t": 0x11,
    "1": 0x12,
    "2": 0x13,
    "3": 0x14,
    "4": 0x15,
    "6": 0x16,
    "5": 0x17,
    "equal": 0x18,
    "9": 0x19,
    "7": 0x1A,
    "minus": 0x1B,
    "8": 0x1C,
    "0": 0x1D,
    "rightbracket": 0x1E,
    "o": 0x1F,
    "u": 0x20,
    "leftbracket": 0x21,
    "i": 0x22,
    "p": 0x23,
    "return": 0x24,
    "l": 0x25,
    "j": 0x26,
    "quote": 0x27,
    "k": 0x28,
    "semicolon": 0x29,
    "backslash": 0x2A,
    "comma": 0x2B,
    "slash": 0x2C,
    "n": 0x2D,
    "m": 0x2E,
    "period": 0x2F,
    "tab": 0x30,
    "space": 0x31,
    "grave": 0x32,
    "delete": 0x33,
    "escape": 0x35,
    "rightcommand": 0x36,
    "command": 0x37,
    "shift": 0x38,
    "capslock": 0x39,
    "option": 0x3A,
    "control": 0x3B,
    "rightshift": 0x3C,
    "rightoption": 0x3D,
    "rightcontrol": 0x3E,
    "function": 0x3F,
    "f17": 0x40,
    "f18": 0x4F,
    "f19": 0x50,
    "f20": 0x5A,
    "f5": 0x60,
    "f6": 0x61,
    "f7": 0x62,
    "f3": 0x63,
    "f8": 0x64,
    "f9": 0x65,
    "f11": 0x67,
    "f13": 0x69,
    "f16": 0x6A,
    "f14": 0x6B,
    "f10": 0x6D,
    "f12": 0x6F,
    "f15": 0x71,
    "help": 0x72,
    "home": 0x73,
    "pageup": 0x74,
    "forwarddelete": 0x75,
    "f4": 0x76,
    "end": 0x77,
    "f2": 0x78,
    "pagedown": 0x79,
    "f1": 0x7A,
    "left": 0x7B,
    "right": 0x7C,
    "down": 0x7D,
    "up": 0x7E,
    # The keypad, the Clear key and the ISO section key. Spelled the way
    # `uinput` and `win32` already spell them (`kp_enter`, `kp_add`, `kp_0`
    # ...), which is the X11 keysym name lower-cased -- so `press_key`
    # ("KP_Enter") resolves here as it already did on the other three
    # backends. It did not before: this table had no keypad at all, which
    # made the Mac the one platform where a recorded keypad press could not
    # be replayed, and where `tap_key("KP_Enter")` raised.
    #
    # Measured on macOS 15.8.1 rather than copied from `Events.h`:
    # `UCKeyTranslate` against the session's live layout reports exactly the
    # character each name claims -- '0'-'9' for the digits, '.', '*', '+',
    # '/', '-', '=' for the operators, ETX for `kp_enter`, '§' for `section`
    # -- with `return`, `escape` and `a` translated alongside them as a
    # control on the probe itself.
    "section": 0x0A,
    "kp_decimal": 0x41,
    "kp_multiply": 0x43,
    "kp_add": 0x45,
    "clear": 0x47,
    "kp_divide": 0x4B,
    "kp_enter": 0x4C,
    "kp_subtract": 0x4E,
    "kp_equal": 0x51,
    "kp_0": 0x52,
    "kp_1": 0x53,
    "kp_2": 0x54,
    "kp_3": 0x55,
    "kp_4": 0x56,
    "kp_5": 0x57,
    "kp_6": 0x58,
    "kp_7": 0x59,
    "kp_8": 0x5B,
    "kp_9": 0x5C,
}
"""US-layout virtual keycodes, keyed by the name press_key takes.

Case-insensitive at lookup, so `send_keys("{ENT}")` and `press_key("Return")`
both land on `return`; the names are lower-case here because that is how the
printed legends read.

The four JIS keys (Yen 93, Underscore 94, KeypadComma 95, and Eisu/Kana
102/104) are deliberately absent. Measured on the same machine: a non-JIS
layout translates the first three to nothing at all and the last two to a
function sentinel, so there is no reading from this keyboard that would
justify a mapping -- which is the rule that kept the keypad out until it
*was* measured. A JIS layout is what would settle them.
"""

_X11_KEYSYMS = {
    "BackSpace": "delete",
    "Delete": "forwarddelete",
    "Super_L": "command",
    "Super_R": "rightcommand",
    # Same physical key as Super, under the other name X11 gives it (and
    # the one the inherited `MODIFIER_KEYS` mapped `#` to before it moved
    # to `Super_L`) -- a caller who pressed that key by name rather than
    # through `send_keys("#(...)")` got
    # a refusal here while every other backend pressed it. Measured by
    # resolving all 45 documented names against all four backends' tables:
    # these two were the only names a backend refused while already
    # supporting the key under another spelling.
    "Meta_L": "command",
    "Meta_R": "rightcommand",
    # Page Up/Down, which a Mac does have -- `{PGU}`/`{PGD}` already reach
    # them. Only the X11 spellings were missing, so `press_key("Prior")`
    # worked on X11, uinput and Windows and refused here.
    "Prior": "pageup",
    "Next": "pagedown",
    "Shift_L": "shift",
    "Shift_R": "rightshift",
    "Alt_L": "option",
    "Alt_R": "rightoption",
    "Control_L": "control",
    "Control_R": "rightcontrol",
    "Caps_Lock": "capslock",
    "Page_Up": "pageup",
    "Page_Down": "pagedown",
    "bracketleft": "leftbracket",
    "bracketright": "rightbracket",
    "apostrophe": "quote",
    # The keypad's second layer, as the keys it stands in for: the physical
    # keypad key types a digit instead here, where there is no Num Lock.
    "KP_Home": "home",
    "KP_Left": "left",
    "KP_Up": "up",
    "KP_Right": "right",
    "KP_Down": "down",
    "KP_Prior": "pageup",
    "KP_Next": "pagedown",
    "KP_Page_Up": "pageup",
    "KP_Page_Down": "pagedown",
    "KP_End": "end",
    "KP_Delete": "forwarddelete",
    "ISO_Left_Tab": "tab",  # what Shift+Tab produces; the key is Tab
}
"""The X11 keysym spelling of a key this table names after its legend.

Keys are X11 `keysymdef.h` names, values are the `_KEYCODES` names above, and
the entries are exactly the ones the two vocabularies cannot otherwise agree
on. A recording names a key with the X11 keysym of the key printed in that
position -- pyguitest-recorder's macOS backend derives its keycode table from
`_KEYCODES` and renames each entry to its keysym -- so a recorded `Alt_L`,
`BackSpace` or `apostrophe` has to resolve here or a replay dies on a key the
recording had every right to name.

Most entries differ only in *spelling*: `Page_Up` against `pageup`,
`bracketleft` against `leftbracket`, `apostrophe` against `quote`, and the
eight modifiers against the `command`/`option`/`control`/`shift` labels a Mac
prints on them. `Delete` is the one that is not a spelling difference but a
collision, and it is why the lookup below is case-sensitive -- see `_key_name`.
"""

_X11_KEYSYMS_FOLDED = {
    name.lower(): canonical
    for name, canonical in _X11_KEYSYMS.items()
    # `Delete` is absent deliberately: lowercased it is `delete`, which is this
    # table's own name for a *different* key (backspace, 51). The case-sensitive
    # lookup is the only place it may resolve.
    if name != "Delete"
}
"""`_X11_KEYSYMS` for callers who wrote a spelling in another case.

So `{BackSpace}`, `{backspace}` and `{BACKSPACE}` are one key, the same promise
`_KEYCODES` makes for the legend names. `Delete` cannot join them: folded it
would take the backspace key away from `delete`.
"""


def _key_name(key):
    """The name `_KEYCODES` and `_MODIFIER_FLAGS` know `key` by.

    One step, called by everything that resolves a key, because the two tables
    it feeds have to agree. `press_key("Super_L")` that looked its keycode up
    through an alias while the *held* bookkeeping compared the caller's own
    spelling would post the Command key and then fail to stamp Command onto the
    `s` of the `Super_L`-s chord the recording says it is -- the chord's own
    second event, which is the half that makes it a chord.

    The X11 spelling wins, case-sensitively, because exactly one pair of names
    needs it: X11's `Delete` is the forward-delete key (117) and this backend's
    `delete` is the key a Mac keyboard prints "delete" on (51, backspace).
    Lowercased they are one string, so `Delete` resolves before the fold. A
    caller who writes `DELETE` gets `delete`, the legend -- X11's forward delete
    is spelled `forwarddelete` or `{DEL}`.
    """
    folded = key.lower() if isinstance(key, str) else key
    return _X11_KEYSYMS.get(key, _X11_KEYSYMS_FOLDED.get(folded, folded))


_MODIFIER_FLAGS = {
    "command": "kCGEventFlagMaskCommand",
    "rightcommand": "kCGEventFlagMaskCommand",
    "shift": "kCGEventFlagMaskShift",
    "rightshift": "kCGEventFlagMaskShift",
    "option": "kCGEventFlagMaskAlternate",
    "rightoption": "kCGEventFlagMaskAlternate",
    "control": "kCGEventFlagMaskControl",
    "rightcontrol": "kCGEventFlagMaskControl",
    "capslock": "kCGEventFlagMaskAlphaShift",
}
"""Which Quartz flag constant each modifier keycode stands for.

Both hands map onto one flag, because CGEvent has one bit per modifier and not
one per physical key. The dict exists so that a held modifier is reflected in
the *flags* of every event posted while it is down, which is how the receiving
application learns about it -- the keycode alone says only which key moved.
"""

_CHAR_KEYS = {
    " ": ("space", False),
    "`": ("grave", False),
    "~": ("grave", True),
    "-": ("minus", False),
    "_": ("minus", True),
    "=": ("equal", False),
    "+": ("equal", True),
    "[": ("leftbracket", False),
    "{": ("leftbracket", True),
    "]": ("rightbracket", False),
    "}": ("rightbracket", True),
    "\\": ("backslash", False),
    "|": ("backslash", True),
    ";": ("semicolon", False),
    ":": ("semicolon", True),
    "'": ("quote", False),
    '"': ("quote", True),
    ",": ("comma", False),
    "<": ("comma", True),
    ".": ("period", False),
    ">": ("period", True),
    "/": ("slash", False),
    "?": ("slash", True),
    "!": ("1", True),
    "@": ("2", True),
    "#": ("3", True),
    "$": ("4", True),
    "%": ("5", True),
    "^": ("6", True),
    "&": ("7", True),
    "*": ("8", True),
    "(": ("9", True),
    ")": ("0", True),
}
"""char -> (key name, needs_shift) for everything but letters and digits.

The macOS counterpart of `base._SENDKEYS_PLAIN`/`_SENDKEYS_SHIFTED`, and a
separate table rather than an override of them: those two hold X11 *keysym*
names, and `slash` is the same word in both while `bracketleft` and
`apostrophe` are not. Letters and digits stay out of it -- each is its own
keycode except that a capital needs shift -- and `resolve_char_key` handles
both tables.
"""


def pointer_position(quartz):
    """The pointer's position in global display space, ungated.

    Module-level and free of any capability check on purpose: a button press
    has to place itself, and asking through the backend would refuse on the
    one machine whose grant a click does not need. `POINTER_QUERY` is
    `macos`'s capability, not this backend's.
    """
    point = quartz.CGEventGetLocation(quartz.CGEventCreate(None))
    return int(point.x), int(point.y)


_BUTTONS = {1: "Left", 2: "Other", 3: "Right"}
"""X11 button number -> the CGEvent event-type stem for it.

X11 numbers buttons and so does this interface: 1 is primary, 2 middle, 3
secondary -- the opposite of *Windows'* ordering, where 3 is the primary.
CGEvent calls the middle one `Other` in its event types and `Center` in its
button constant, which is why these are two tables rather than one.
"""

_CG_BUTTONS = {
    1: "kCGMouseButtonLeft",
    2: "kCGMouseButtonCenter",
    3: "kCGMouseButtonRight",
}


_POINTER_ARRIVAL_SECONDS = 0.25
"""The longest `move_mouse` waits for the pointer to arrive. A posted move is
applied by the window server afterwards, never before the call returns: 0.2 ms
later as a rule and 44 ms at worst, over 200 moves each on macOS 15 and 26."""

_POINTER_SETTLE_SECONDS = 0.05
"""How long an unmoving pointer means the move has done all it will.

A target the window server clamps or adjusts -- past a display's edge, or in
the dead zone of an uneven multi-display layout -- never equals what was
asked, and waiting for the exact point burned the whole arrival bound on
every such move, N times over in a glide replayed from a larger screen. A
pointer that has not moved in 50 ms is done: the measurement above puts the
slowest apply ever seen at 44 ms, so this clears it with margin while giving
back four fifths of the worst-case stall."""


_DOUBLE_CLICK_SECONDS = 0.5
"""How close two presses have to be to count as one multi-click, where the
user's preference is unset or unreadable. macOS's own default, and what
`NSEvent.doubleClickInterval()` answers on a machine where the setting has not
been moved -- measured, 0.5 on the live machine."""

_DOUBLE_CLICK_SLOP = 4
"""How far apart, in points, two presses may land and still be one multi-click.
A person's second click is never on exactly the first one's pixel."""


def _double_click_seconds(quartz) -> float:
    """The user's double-click interval, or the macOS default where unset.

    Read from the global preference AppKit's `NSEvent.doubleClickInterval`
    reports, through the Quartz module this backend already holds rather than
    by importing AppKit: that import loaded PyObjC's core outside the module
    the tests fake, and on a Mac the live tests later in the same run then
    failed with "Reload of objc._objc detected". Unset -- the ordinary case --
    reads None, which is the default.
    """
    try:
        value = quartz.CFPreferencesCopyAppValue(
            "com.apple.mouse.doubleClickThreshold", quartz.kCFPreferencesAnyApplication
        )
        return float(value) if value else _DOUBLE_CLICK_SECONDS
    except Exception:  # noqa: BLE001 - no answer is the default
        return _DOUBLE_CLICK_SECONDS


def _button_events(button: int) -> tuple[str, str, str]:
    """(down name, up name, CG button name) for an X11 button number.

    Raises outside 1-3 rather than passing the number through: CGEvent has no
    number for a button, only the three named constants, and a
    `press_button(4)` that no application ever sees is a worse answer than a
    refusal -- the call `ToolInputBackend._check_button` makes for ydotool.
    """
    side = _BUTTONS.get(button)
    if side is None:
        raise CapabilityUnsupported(
            Capability.POINTER_BUTTON,
            "macquartz",
            f"button {button!r} has no macOS mapping; 1, 2 and 3 are the "
            "primary, middle and secondary buttons",
        )
    return f"kCGEvent{side}MouseDown", f"kCGEvent{side}MouseUp", _CG_BUTTONS[button]


def _utf16_units(text: str) -> int:
    """How many UTF-16 code units `text` occupies.

    The length `CGEventKeyboardSetUnicodeString` wants, which is not `len()`:
    PyObjC declares that parameter as `UniChar *` and UniChar is 16 bits, so a
    character outside the BMP -- an emoji, most obviously -- is one Python
    character and *two* units. Passing `len()` there tells CGEvent to read half
    of a surrogate pair, which arrives as a wrong character rather than as a
    dropped one, and nothing about it raises. Byte order makes no difference
    to a count; the encoding is used because it is the one that counts units
    rather than characters.
    """
    return len(text.encode("utf-16-le")) // 2


class MacquartzBackend(GUIBackend):
    """Pointer, buttons, scroll, keys and text, over `CGEventPost`.

    Registered at 70, beside `win32` and the Linux tool-backed input backends,
    and -- like both of those -- composed automatically rather than named.
    Constructing it asks for nothing: the PostEvent *request* is behind
    `request=True` (see `__init__`), and `capabilities` reads the
    non-prompting preflight. Nothing here reads an AX attribute, which is what
    keeps it off the Accessibility grant.
    """

    name = "macquartz"

    MODIFIER_KEYS: ClassVar = {
        "^": "control",
        "%": "option",
        "+": "shift",
        "#": "command",
    }
    """send_keys()'s modifier characters, mapped to this backend's key names.

    Four where the inherited table has five. `&` (AltGr) is dropped rather
    than aliased to Option: Option is a real key on a Mac and level 3 is not,
    so aliasing would make `{&x}` post Option-x while reading as something
    else. A refusal a caller can see beats a silent change of meaning -- the
    rule ADR 004 §7 applies to four other spellings here.
    """

    KEY_ALIASES: ClassVar = {
        "BAC": "delete",
        "BS": "delete",
        "BKS": "delete",
        "DEL": "forwarddelete",
        "DOWN": "down",
        "UP": "up",
        "LEF": "left",
        "RIG": "right",
        "END": "end",
        "ENT": "return",
        "ESC": "escape",
        "HOM": "home",
        "PGD": "pagedown",
        "PGU": "pageup",
        "TAB": "tab",
        "F1": "f1",
        "F2": "f2",
        "F3": "f3",
        "F4": "f4",
        "F5": "f5",
        "F6": "f6",
        "F7": "f7",
        "F8": "f8",
        "F9": "f9",
        "F10": "f10",
        "F11": "f11",
        "F12": "f12",
        "SPC": "space",
        "SPA": "space",
        "LSH": "shift",
        "RSH": "rightshift",
        "LCT": "control",
        "RCT": "rightcontrol",
        "LAL": "option",
        "RAL": "rightoption",
        "LSK": "command",
        "RSK": "rightcommand",
        "LMA": "command",
        "RMA": "rightcommand",
        # Both name keys this backend's own `_KEYCODES` already has, so both
        # were reachable as `press_key("Caps_Lock")`/`press_key("Help")` while
        # `send_keys("{CAP}")` raised -- two spellings of one key disagreeing
        # on one platform, which is the divergence the alias table exists to
        # remove. The docstring below used to count them among the keys "a Mac
        # does not have", which was not true of either.
        "CAP": "capslock",
        "HEL": "help",
    }
    """send_keys()'s `{BAC}`-style abbreviations, in this backend's vocabulary.

    The same abbreviations X11::GUITest used, mapped onto macOS key names
    rather than X11 keysyms. Seven are deliberately absent -- BRE, CAN, INS,
    MNU, NUM, PRT and SCR name keys a Mac does not have, and none of them has
    a `_KEYCODES` entry either -- so `{INS}` raises naming the key instead of
    quietly pressing a different one.

    `tests/test_key_vocabulary.py` holds this to that claim in both
    directions: every portable alias either resolves here or is one of those
    seven, and each of those seven really has no keycode.
    """

    def __init__(self, environment=None, request=False):
        """Open Quartz, and ask for the PostEvent grant only if asked to.

        `request` is ADR 004 §4's preflight/prompt split spelled as an option,
        which is exactly what `macos.py` does with the Accessibility grant --
        and this constructor used to be the one place on this platform that
        did it with a registry flag instead. Constructing preflights nothing
        and asks nothing; `capabilities` reads
        `CGPreflightPostEventAccess` live, which is the non-prompting form
        §4 reserves for anything automatic. So a plain `connect()` can compose
        this backend without asking anyone for anything, and a caller who
        wants the request makes it:

            connect(backend="macquartz", backend_options={"request": True})

        That is what lets the backend leave `opt_in` behind -- see the
        factory -- and it matters because `macquartz` is the *only* input
        backend on this platform. While it was opt-in, a plain `connect()` on
        a Mac had no `KEY_EVENT`, `POINTER_BUTTON` or `TEXT_ENTRY` at all,
        where `win32` and the Linux input backends are composed
        automatically at this same priority. Measured: every script
        pyguitest-recorder generates opens `pyguitest.connect()` and then
        `gui.require(...)`, so every one of them failed on its first
        statement on macOS and drove nothing.

        No dialog is expected even when `request` is true --
        `request_post_event` records what the call actually did on the one
        machine it has been measured on -- so this is not a way to grant
        anything, and no message should send a reader looking for a prompt it
        will not find. `capabilities` is where the answer shows up, and
        System Settings is where the grant is made.
        """
        self._q = client()
        self.environment = environment
        self._source = self._q.CGEventSourceCreate(
            self._q.kCGEventSourceStateHIDSystemState
        )
        self._held: set[str] = set()
        # Buttons this backend has pressed and not released, in press order:
        # what makes a move a drag. See `move_mouse`.
        self._buttons: list[int] = []
        # (button, when, x, y, count) of the last press, for the click count a
        # Cocoa application reads a double-click from. See `_click_count`.
        self._last_press: tuple[int, float, int, int, int] | None = None
        # The click count each held button was pressed with, so its release
        # carries that one. Separate from `_last_press`, which is the
        # multi-click *history* and so can only remember one button: with two
        # buttons held, the history's is not the right answer for both. See
        # `release_button`.
        self._press_counts: dict[int, int] = {}
        if request:
            request_post_event()

    @property
    def capabilities(self):
        """Every input capability, unless PostEvent has not been granted.

        Read live rather than cached, so a grant made while this session is
        alive is picked up: TCC stores the answer where the next preflight
        sees it, and a set frozen at construction would keep saying no to a
        machine that had just said yes. Withdrawn rather than raised from each
        method, because `capabilities` is what a suite reads to decide whether
        to skip.
        """
        if not _macapi.post_event_allowed():
            return CapabilitySet()
        return CapabilitySet(
            {
                Capability.POINTER_MOVE,
                Capability.POINTER_BUTTON,
                Capability.POINTER_SCROLL,
                Capability.KEY_EVENT,
                Capability.TEXT_ENTRY,
            }
        )

    def _flags(self) -> int:
        """The flags to stamp on an event posted right now.

        The modifiers this backend believes are held, or-ed together. CGEvent
        carries modifier state per event rather than tracking it, so an event
        that does not say Shift is not a shifted event however the key
        physically stands -- which is why `press_key` on a modifier records it
        and every later event reads this.
        """
        flags = 0
        for name in self._held:
            flags |= getattr(self._q, _MODIFIER_FLAGS[name])
        return flags

    def _stamped(self, event):
        """`event` with the modifiers held right now stamped onto it.

        One helper for the three non-keyboard event families, because the
        invariant is the module's rather than the keyboard's: `_MODIFIER_FLAGS`
        exists so that a held modifier is reflected in the flags of *every*
        event posted while it is down, and CGEvent carries that state per
        event rather than tracking it. A mouse, drag or scroll event posted
        with no flags is therefore an *unmodified* gesture however the key
        physically stands -- which is what a shift-click, a command-drag and a
        modifier-scroll each arrived as while only `_key_event` stamped.

        **Measured, and it fixes nothing observable.** On macOS 26.7 a
        shift-click range-select and a cmd-click multi-select in Finder's
        list view select exactly the same rows with the stamp and without
        it, read back through `AXSelectedRows`; a listening `CGEventTap`
        sees byte-identical flags either way; and stamping the flag with no
        modifier key posted at all range-selects on its own. The window
        server merges the held state regardless, so either mechanism
        suffices and the gesture arrived correctly before this existed.
        docs/validation.md has the numbers.

        Kept anyway, because the per-event model is what CGEvent documents
        and what `_key_event` already relies on -- a module that stamps its
        key events and not its mouse events is relying on two different
        models at once -- not because anything was broken.

        What the stamp cannot do is claim a modifier this backend is not
        holding: it writes exactly `_flags()`, which is `_held`, which only
        `press_key`/`release_key` maintain. It can say *less* than the
        hardware -- a modifier a person is physically holding is not in
        `_held`, and the stamp then writes 0 over state the window server
        would otherwise have merged. That is the deterministic answer for a
        driven session rather than a defect, and it is the only direction
        this can differ in.
        """
        self._q.CGEventSetFlags(event, self._flags())
        return event

    def _post(self, event) -> None:
        """Post `event` at the HID tap.

        The HID tap rather than the session or annotated-session taps: those
        two are where an application's *own* event taps see events, so posting
        there would put these where the desktop's normal processing has
        already passed. Requires PostEvent; never Accessibility.
        """
        self._q.CGEventPost(self._q.kCGHIDEventTap, event)

    # -- pointer -----------------------------------------------------------

    def move_mouse(self, x, y, screen=0):
        """Move the pointer to an absolute position in global display space.

        `screen` is accepted because the interface has it, and refused when it
        is non-zero. Coordinates here already span every display -- CGEvent's
        space has one origin for the whole desktop -- so there is nothing for
        a screen index to select, and ignoring one would let a caller believe
        they had addressed a second display.

        **With a button held, the move is a drag event, not a move.** macOS
        has a separate event type for motion under a pressed button
        (`kCGEventLeftMouseDragged` and its right and other siblings), and a
        `kCGEventMouseMoved` posted in its place is not delivered as a drag at
        all: measured on macOS 26.7, `Session.drag` across a Tk canvas posted
        its whole glide as moves, the canvas saw a press and a release and not
        one motion event between them, and the release landed where the press
        had -- nothing was dragged. The button the drag event names is the
        first one still held, which is the one a drag is conventionally about.

        Either way the event carries whatever modifiers are held -- see
        `_stamped`, which is where that invariant lives.
        """
        self.require(Capability.POINTER_MOVE)
        if screen:
            raise CapabilityUnsupported(
                Capability.POINTER_MOVE,
                self.name,
                "coordinates on macOS are already desktop-global, so there is "
                "no screen to address; pass screen=0 or leave it out",
            )
        if self._buttons:
            held = self._buttons[0]
            kind = f"kCGEvent{_BUTTONS[held]}MouseDragged"
            button = _CG_BUTTONS[held]
        else:
            kind, button = "kCGEventMouseMoved", "kCGMouseButtonLeft"
        self._post(
            self._stamped(
                self._q.CGEventCreateMouseEvent(
                    self._source,
                    getattr(self._q, kind),
                    (x, y),
                    getattr(self._q, button),
                )
            )
        )
        # Waited for, because a button event carries the position it reads and
        # not the one just sent: a press read too soon went out at the old
        # position and clicked whatever was there. Arrival is *within a
        # pixel*, not exact -- the server rounds -- and a position that has
        # stopped changing for `_POINTER_SETTLE_SECONDS` is where a clamped
        # move ended, target or not. Bounded regardless, for a pointer
        # somebody is also moving by hand.
        deadline = time.monotonic() + _POINTER_ARRIVAL_SECONDS
        target = (int(x), int(y))
        resting = pointer_position(self._q)
        settled = time.monotonic() + _POINTER_SETTLE_SECONDS
        while abs(resting[0] - target[0]) > 1 or abs(resting[1] - target[1]) > 1:
            now = time.monotonic()
            if now >= deadline or now >= settled:
                break
            time.sleep(0.0005)
            position = pointer_position(self._q)
            if position != resting:
                resting = position
                settled = time.monotonic() + _POINTER_SETTLE_SECONDS

    def press_button(self, button):
        """Press a mouse button, wherever the pointer already is.

        The position is read rather than assumed (0, 0): a button event
        carries coordinates, and a press sent with the wrong ones moves the
        pointer there before clicking -- which is a click on something else,
        silently.
        """
        self.require(Capability.POINTER_BUTTON)
        down, _up, cg_button = _button_events(button)
        x, y = pointer_position(self._q)
        count = self._click_count(button, x, y)
        self._press_counts[button] = count
        self._post(self._button_event(down, (x, y), cg_button, count))
        if button not in self._buttons:
            self._buttons.append(button)

    def release_button(self, button):
        """Release a mouse button, wherever the pointer already is.

        The release carries the click count of the press it ends, as a
        hardware release does -- read from `_press_counts`, which holds one
        per held button, and not from `_last_press`, which holds only the
        most recent. Those differ the moment two buttons overlap: press 1,
        release 1, press 1, press 3, release 1 gave the second left press a
        count of 2 and its release a count of 1, because button 3's press
        had overwritten the history in between. An application that acts on
        release -- which is where a double-click is usually handled -- then
        read the wrong gesture entirely.
        """
        self.require(Capability.POINTER_BUTTON)
        _down, up, cg_button = _button_events(button)
        x, y = pointer_position(self._q)
        count = self._press_counts.pop(button, 1)
        if button in self._buttons:
            self._buttons.remove(button)
        self._post(self._button_event(up, (x, y), cg_button, count))

    def _button_event(self, kind, point, cg_button, count):
        """One button event, stamped with its click count and held modifiers."""
        event = self._q.CGEventCreateMouseEvent(
            self._source, getattr(self._q, kind), point, getattr(self._q, cg_button)
        )
        self._q.CGEventSetIntegerValueField(
            event, self._q.kCGMouseEventClickState, count
        )
        return self._stamped(event)

    def _click_count(self, button, x, y):
        """1 for a lone press, 2 for the second of a double-click, and so on.

        A Cocoa application does not time presses itself: it reads
        `NSEvent.clickCount`, which comes from the event's
        `kCGMouseEventClickState` field, and CGEventCreateMouseEvent leaves that
        at 1. So two presses posted inside the double-click interval were still
        two single clicks to AppKit -- measured on macOS 26.7, where
        `Session.double_click` on a word in TextEdit selected nothing. The
        count is kept here the way the window server keeps it for hardware:
        the same button again, within the user's double-click interval and a
        few points of the last press, counts up; anything else starts over.
        """
        now = time.monotonic()
        last = self._last_press
        count = 1
        if (
            last is not None
            and last[0] == button
            and now - last[1] <= _double_click_seconds(self._q)
            and abs(x - last[2]) <= _DOUBLE_CLICK_SLOP
            and abs(y - last[3]) <= _DOUBLE_CLICK_SLOP
        ):
            count = last[4] + 1
        self._last_press = (button, now, x, y, count)
        return count

    def scroll(self, dx=0, dy=0):
        """Scroll by wheel steps, on whichever axes are non-zero.

        The sign convention is the package's rather than Apple's: positive
        `dy` is up and positive `dx` is right, matching `x11.py`'s buttons 4
        and 7 and evdev's `REL_WHEEL`.

        A wheel event's *vertical* delta already runs that way, so `dy` is
        passed through. Measured on macOS 26.7 with the PostEvent grant in
        place: `scroll(dy=5)` moves a TextEdit document toward its start
        and `scroll(dy=-5)` toward its end, read off the window's vertical
        scrollbar and its visible-character range rather than off a
        screenshot, and a hand-built `CGEventCreateScrollWheelEvent`
        carrying the same wheel value moves it the same way.

        Its *horizontal* delta runs the other way -- a positive second
        wheel value scrolls left -- so `dx` is negated. That axis was
        passed through for as long as only the vertical one had been
        measured, on the reasoning that the two would agree. They do not:
        against a native `NSScrollView` whose clip origin the application
        itself reported, `scroll(dx=3)` took x from 1000 to 970, and on
        every other backend the same call scrolls right.
        docs/validation.md has both sets of numbers.

        The event carries whatever modifiers are held -- see `_stamped`,
        which also records that the window server merges that state anyway,
        so the stamp is the module's own invariant rather than what makes a
        modifier-scroll work.
        """
        self.require(Capability.POINTER_SCROLL)
        if not dx and not dy:
            return
        self._post(
            self._stamped(
                self._q.CGEventCreateScrollWheelEvent(
                    self._source, self._q.kCGScrollEventUnitLine, 2, int(dy), -int(dx)
                )
            )
        )
        return

    # -- keyboard ----------------------------------------------------------

    def _keycode(self, key) -> int:
        """`key`'s virtual keycode, or raise naming what is known.

        Resolved through `_key_name`, so this backend takes both spellings of
        every key it names after its legend: the legend itself and the X11
        keysym a recording writes (`Super_L`, `BackSpace`, `apostrophe`). Case
        is otherwise ignored, because X11::GUITest's own abbreviations were: a
        caller porting a send_keys string should not have to re-case it, and
        `{bac}` and `{BAC}` are the same key.
        """
        name = _key_name(key)
        code = _KEYCODES.get(name)
        if code is None:
            # Both halves of the split `Session.send_keys` documents, which
            # one type cannot carry: "a `ValueError` means the string itself
            # is wrong ... or a `{}` name that is not a key at all", against
            # "a `CapabilityUnsupported` means the string is fine and this
            # *desktop* cannot serve it".
            #
            # `Insert` and `Scroll_Lock` are the second kind: real keys, in
            # this package's own portable vocabulary, that a Mac keyboard
            # simply does not have -- so a caller catching
            # CapabilityUnsupported to fall back is right to, and turning
            # them into ValueError took that away. `Nonexistent_Key` is the
            # first kind, and used to raise CapabilityUnsupported, which the
            # documented `except ValueError` could not catch. Both were
            # wrong; the vocabulary is what tells them apart.
            # Through `GUIBackend.KEY_ALIASES` first, because `send_keys`
            # hands the *abbreviation* straight through for an alias this
            # backend omits: `KeySender.brace` resolves `{INS}` against
            # macquartz's own table, finds nothing, and passes "INS". That is
            # the same key as `Insert` and has to be refused the same way, but
            # "ins" is not in the portable set -- only the full name "insert"
            # is -- so the seven aliases a Mac lacks (INS, PRT, SCR among
            # them) raised ValueError while their spelled-out forms raised
            # CapabilityUnsupported. The abbreviation is the spelling a ported
            # X11::GUITest script actually uses.
            portable = GUIBackend.KEY_ALIASES.get(key.upper(), key)
            names = {_key_name(key), key.lower(), portable.lower()}
            if names & _PORTABLE_KEY_NAMES or media_key(key) is not None:
                raise CapabilityUnsupported(
                    Capability.KEY_EVENT,
                    self.name,
                    f"{key!r} is a key macOS has no key code for; the "
                    "names in backends.macquartz._KEYCODES and _X11_KEYSYMS "
                    "are the whole vocabulary it does",
                )
            raise ValueError(
                f"unknown key name {key!r}; the names in "
                "backends.macquartz._KEYCODES and _X11_KEYSYMS are the whole "
                "vocabulary a Mac keyboard has"
            )
        return code

    def resolve_char_key(self, char: str) -> tuple[str, bool]:
        """The (key name, needs_shift) that presses `char`'s own key.

        Overridden because the inherited table is a set of X11 keysym names --
        `bracketleft`, `apostrophe`, `grave` -- while this backend names keys
        after the legend printed on them. The lookup is otherwise the same
        one: US-layout ASCII only, and a ValueError outside it, which is what
        sends a caller to `type_text`.
        """
        if len(char) == 1 and char.isascii() and char.isalpha():
            return char.lower(), char.isupper()
        if len(char) == 1 and char.isascii() and char.isdigit():
            return char, False
        if char in _CHAR_KEYS:
            return _CHAR_KEYS[char]
        raise ValueError(
            f"{char!r} has no static key mapping on {self.name}; "
            "use type_text for arbitrary text"
        )

    def _key_event(self, key, down: bool):
        """A key event with the modifiers held right now stamped onto it."""
        event = self._q.CGEventCreateKeyboardEvent(
            self._source, self._keycode(key), down
        )
        self._q.CGEventSetFlags(event, self._flags())
        return event

    def press_key(self, key):
        """Press a key by name, interpreted on the US layout.

        A modifier is recorded as held *before* its own event is built, so that event
        carries its own flag. That is not a detail of the bookkeeping: measured live,
        posting `Super_L` makes the window server hand every listener a
        `kCGEventFlagsChanged` carrying whatever `CGEventSetFlags` said on the event
        that was posted -- and a flags-changed event says press or release through its
        flag set and nothing else. Posted with no flag, a capturing event tap (and
        pyguitest-recorder's macOS backend is one) reads a Command press as a Command
        *release*, so a replayed `Command+S` captures as "release Command, press s":
        a chord with no press left in it. Hardware arrives with the bit set.
        """
        self.require(Capability.KEY_EVENT)
        name = _key_name(key)
        if name in _MODIFIER_FLAGS:
            self._held.add(name)
        self._post(self._key_event(key, True))

    def release_key(self, key):
        """Release a key by name, resolved the same way `press_key` resolves it."""
        self.require(Capability.KEY_EVENT)
        name = _key_name(key)
        # Dropped first: the release event is the one that must *not* claim
        # the modifier is still down, and a caller who never presses it again
        # (a `press_key("command")` around a click) would otherwise leave
        # every later event shifted.
        self._held.discard(name)
        self._post(self._key_event(key, False))

    def type_text(self, text, delay=0.0, allow_keymap_unsafe=True):
        """Type `text` through `CGEventKeyboardSetUnicodeString`.

        Layout-independent, which is why this does not walk `_KEYCODES` at
        all: every character is posted as a Unicode string on a synthetic
        keycode-0 event, so an accented letter or a `€` arrives as itself
        whatever the machine's keyboard layout is. That is also why
        `allow_keymap_unsafe` is accepted and ignored -- the parameter exists
        for tools that inject scancodes below the compositor, and nothing here
        is interpreted through the live layout in the first place. Warning
        about a risk this backend does not have would be worse than saying
        nothing.

        `delay` is a real sleep between characters rather than a flag on a
        tool's command line, because there is no command line. An application
        that drops events posted in a tight loop is why the argument exists,
        and sleeping is the only way to slow them down from here.

        One character per event pair rather than the whole string in one: a
        single event carrying the text is honored by some toolkits and
        ignored by others, and per character it is at worst slow. Whether the
        target honors it at all is unmeasured -- see docs/validation.md. The
        length handed to CGEvent is a UTF-16 code-unit count rather than
        `len()`, so an astral character goes out as the pair it is -- see
        `_utf16_units`.
        """
        self.require(Capability.TEXT_ENTRY)
        for index, char in enumerate(text):
            if index and delay:
                time.sleep(delay)
            down = self._q.CGEventCreateKeyboardEvent(self._source, 0, True)
            # Code units rather than characters, which differ outside the
            # BMP -- see _utf16_units.
            self._q.CGEventKeyboardSetUnicodeString(down, _utf16_units(char), char)
            self._q.CGEventSetFlags(down, self._flags())
            self._post(down)
            self._post(self._q.CGEventCreateKeyboardEvent(self._source, 0, False))
