"""Input injection, adapting external tools.

No binding, no device handling: each supported tool already speaks the right
mechanism, so this builds an argv and runs it. The tool is chosen by
tools.INPUT_TOOLS preference order, which ranks keymap-safe tools first.

`runner` is injectable so argv construction can be tested without a compositor
-- getting ydotool's syntax subtly wrong is the likely bug here, not the
subprocess call.
"""

from __future__ import annotations

import math
import re
import shlex
import string
import subprocess
import warnings
from collections.abc import Callable
from dataclasses import dataclass

from ..capabilities import Capability, CapabilitySet
from ..errors import BackendUnavailable, CapabilityUnsupported, PyGUITestError
from .base import KEYS_NOT_EVERYWHERE, GUIBackend, media_key

__all__ = ["ToolInputBackend", "KeymapWarning"]

CommandTable = dict[str, Callable[..., list[str]]]
"""One tool's command builders, keyed by operation name."""


_SUBPROCESS_TIMEOUT = 10
"""Default seconds before a hung input tool is given up on and reported.

Override per backend via ToolInputBackend(tool, timeout=...) for a call
expected to run longer than this, such as a long type_text with a large
per-key delay.
"""

# ydotool's `key` subcommand takes numeric Linux input-event codes
# ("29:1"), not names -- the one tool here whose key vocabulary is not the
# X11 keysym names GUIBackend's own MODIFIER_KEYS/KEY_ALIASES/
# resolve_char_key default to (which xdotool, wdotool and wtype all share).
# Values verified against include/uapi/linux/input-event-codes.h, a stable
# kernel ABI that has not renumbered these in decades.
_YDOTOOL_MODIFIER_KEYS = {
    "^": "29",  # KEY_LEFTCTRL
    "%": "56",  # KEY_LEFTALT
    "+": "42",  # KEY_LEFTSHIFT
    "#": "125",  # KEY_LEFTMETA
    "&": "100",  # KEY_RIGHTALT
}

_WTYPE_MODIFIER_NAMES = {
    "Control_L": "ctrl", "Control_R": "ctrl",
    "Shift_L": "shift", "Shift_R": "shift",
    "Alt_L": "alt", "Alt_R": "alt",
    "Meta_L": "logo", "Meta_R": "logo",
    "Super_L": "logo", "Super_R": "logo",
    "ISO_Level3_Shift": "altgr",
    "Caps_Lock": "capslock",
}  # fmt: skip
"""GUIBackend.MODIFIER_KEYS' X11 keysym names, in wtype's own `-M`/`-m`
vocabulary ("ctrl", "shift", "alt", "logo", "altgr", "capslock").

Live-confirmed on COSMIC this matters, not just a spelling preference:
`-P Control_L`/`-p Control_L` presses and releases the physical key but
does not register as a held modifier the way `-M ctrl`/`-m ctrl` does --
`send_keys("^(a)")` sent that way typed a plain "a" and left Ctrl+A's
select-all (and the Ctrl+C that followed) unrecognized by the app, even
batched into one process (see `press_key`/`release_key` below). `-M`/`-m`
on the same modifier, everything else unchanged, is what actually works."""

_WTYPE_SHIFTED = {
    "1": "exclam", "2": "at", "3": "numbersign", "4": "dollar",
    "5": "percent", "6": "asciicircum", "7": "ampersand", "8": "asterisk",
    "9": "parenleft", "0": "parenright", "minus": "underscore",
    "equal": "plus", "bracketleft": "braceleft",
    "bracketright": "braceright", "backslash": "bar", "semicolon": "colon",
    "apostrophe": "quotedbl", "comma": "less", "period": "greater",
    "slash": "question", "grave": "asciitilde", "Tab": "ISO_Left_Tab",
    **{letter: f"U{ord(letter.upper()):04X}" for letter in string.ascii_lowercase},
}  # fmt: skip
"""What a key types with Shift held, for a tool whose keymap does not say.

wtype uploads a keymap of its own with one symbol on each key, so holding
Shift changes nothing about what the key produces: `+(x)` typed `x` and
`+(1)` typed `1`, measured on Hyprland. Capitals are named by code point
because wtype reads a name without regard to case, and takes `X` for `x`. The
positions are the US ones `resolve_char_key` already assumes, which names `1`
for `!`."""

_YDOTOOL_KEY_ALIASES = {
    "BAC": "14",  # KEY_BACKSPACE
    "BS": "14",
    "BKS": "14",
    "CAP": "58",  # KEY_CAPSLOCK
    "DEL": "111",  # KEY_DELETE
    "DOWN": "108",  # KEY_DOWN
    "UP": "103",  # KEY_UP
    "LEF": "105",  # KEY_LEFT
    "RIG": "106",  # KEY_RIGHT
    "END": "107",  # KEY_END
    "HOM": "102",  # KEY_HOME
    "ENT": "28",  # KEY_ENTER
    "ESC": "01",  # KEY_ESC
    "INS": "110",  # KEY_INSERT
    "NUM": "69",  # KEY_NUMLOCK
    "PAU": "119",  # KEY_PAUSE
    "PGD": "109",  # KEY_PAGEDOWN
    "PGU": "104",  # KEY_PAGEUP
    "SCR": "70",  # KEY_SCROLLLOCK
    "TAB": "15",  # KEY_TAB
    "F1": "59",
    "F2": "60",
    "F3": "61",
    "F4": "62",
    "F5": "63",
    "F6": "64",
    "F7": "65",
    "F8": "66",
    "F9": "67",
    "F10": "68",
    "F11": "87",
    "F12": "88",
    "SPC": "57",  # KEY_SPACE
    "SPA": "57",
    "MNU": "127",  # KEY_COMPOSE
    "LSH": "42",  # KEY_LEFTSHIFT
    "RSH": "54",  # KEY_RIGHTSHIFT
    "LCT": "29",  # KEY_LEFTCTRL
    "RCT": "97",  # KEY_RIGHTCTRL
    "LAL": "56",  # KEY_LEFTALT
    "RAL": "100",  # KEY_RIGHTALT
    "LMA": "125",  # KEY_LEFTMETA
    "RMA": "126",  # KEY_RIGHTMETA
    "LSK": "125",  # same as LMA: evdev has no separate Super_L/R keycode
    "RSK": "126",  # same as RMA: ditto
}
"""ydotool's version of GUIBackend.KEY_ALIASES: send_keys()'s `{BAC}`-style
abbreviations, but as numeric codes. BRE(ak), CAN(cel), HEL(p) and PRT are
left out, same as UinputBackend -- no settled evdev key for them either.

Codes below 10 are written with two digits in every table here, because
`press_key` reads a lone digit as the digit key -- see `_ydotool_key_code`."""

_YDOTOOL_KEYSYM_NAMES = {
    "return": "28",  # KEY_ENTER
    "escape": "01",  # KEY_ESC
    "backspace": "14",  # KEY_BACKSPACE
    "tab": "15",  # KEY_TAB
    "space": "57",  # KEY_SPACE
    "prior": "104",  # KEY_PAGEUP
    "next": "109",  # KEY_PAGEDOWN
    "page_up": "104",
    "page_down": "109",
    "home": "102",  # KEY_HOME
    "end": "107",  # KEY_END
    "insert": "110",  # KEY_INSERT
    "delete": "111",  # KEY_DELETE
    "up": "103",  # KEY_UP
    "down": "108",  # KEY_DOWN
    "left": "105",  # KEY_LEFT
    "right": "106",  # KEY_RIGHT
    "print": "99",  # KEY_SYSRQ -- Print Screen, not the printer key
    "sys_req": "99",
    "pause": "119",  # KEY_PAUSE
    "caps_lock": "58",  # KEY_CAPSLOCK
    "num_lock": "69",  # KEY_NUMLOCK
    "scroll_lock": "70",  # KEY_SCROLLLOCK
    "menu": "127",  # KEY_COMPOSE -- the context-menu key, not KEY_MENU
    "control_l": "29",  # KEY_LEFTCTRL
    "control_r": "97",  # KEY_RIGHTCTRL
    "alt_l": "56",  # KEY_LEFTALT
    "alt_r": "100",  # KEY_RIGHTALT
    "shift_l": "42",  # KEY_LEFTSHIFT
    "shift_r": "54",  # KEY_RIGHTSHIFT
    "meta_l": "125",  # KEY_LEFTMETA
    "meta_r": "126",  # KEY_RIGHTMETA
    "super_l": "125",  # evdev has no separate Super keycode; same as Meta
    "super_r": "126",
    "iso_level3_shift": "100",  # KEY_RIGHTALT
    "hangul": "122",  # KEY_HANGEUL
    "hangul_hanja": "123",  # KEY_HANJA
    "henkan": "92",  # KEY_HENKAN
    "henkan_mode": "92",
    "muhenkan": "94",  # KEY_MUHENKAN
    "hiragana_katakana": "93",  # KEY_KATAKANAHIRAGANA
    "zenkaku_hankaku": "85",  # KEY_ZENKAKUHANKAKU
    "minus": "12",
    "equal": "13",
    "bracketleft": "26",  # KEY_LEFTBRACE
    "bracketright": "27",  # KEY_RIGHTBRACE
    "semicolon": "39",
    "apostrophe": "40",
    "grave": "41",
    "backslash": "43",
    "comma": "51",
    "period": "52",  # KEY_DOT
    "slash": "53",
    "f1": "59",
    "f2": "60",
    "f3": "61",
    "f4": "62",
    "f5": "63",
    "f6": "64",
    "f7": "65",
    "f8": "66",
    "f9": "67",
    "f10": "68",
    "f11": "87",
    "f12": "88",
    "kp_add": "78",  # KEY_KPPLUS
    "kp_subtract": "74",  # KEY_KPMINUS
    "kp_multiply": "55",  # KEY_KPASTERISK
    "kp_divide": "98",  # KEY_KPSLASH
    "kp_enter": "96",  # KEY_KPENTER
    "kp_decimal": "83",  # KEY_KPDOT
    "kp_separator": "121",  # KEY_KPCOMMA
    "kp_0": "82",
    "kp_1": "79",
    "kp_2": "80",
    "kp_3": "81",
    "kp_4": "75",
    "kp_5": "76",
    "kp_6": "77",
    "kp_7": "71",
    "kp_8": "72",
    "kp_9": "73",
    "kp_equal": "117",  # KEY_KPEQUAL
    # The keypad's second layer, as the keys it stands in for: the physical
    # keypad key types a digit instead whenever Num Lock is on.
    "kp_home": "102",
    "kp_left": "105",
    "kp_up": "103",
    "kp_right": "106",
    "kp_down": "108",
    "kp_prior": "104",
    "kp_next": "109",
    "kp_page_up": "104",
    "kp_page_down": "109",
    "kp_end": "107",
    "kp_insert": "110",
    "kp_delete": "111",
    "xf86audiomute": "113",
    "xf86audiolowervolume": "114",
    "xf86audioraisevolume": "115",
    "xf86mail": "155",
    "xf86favorites": "156",
    "xf86back": "158",
    "xf86forward": "159",
    "xf86audionext": "163",
    "xf86audioplay": "164",
    "xf86audioprev": "165",
    "xf86audiostop": "166",
    "xf86homepage": "172",
    "xf86search": "217",
    "iso_left_tab": "15",  # what Shift+Tab produces; the key is Tab
}
"""X11 keysym names as numeric input-event codes, lowercased for lookup.

UinputBackend's `_KEYSYM_NAMES` for this tool. The key vocabulary this
package documents is the X11 keysym, and ydotool speaks only numeric codes:
`ydotool key Return:1` presses nothing and exits 0 (1.0.4), so an
untranslated name would be a key silently lost.

The name set is uinput's `_KEYSYM_NAMES` plus the spellings uinput reaches
through its `KEY_<NAME>` fallback, spelled out because there is no evdev
module here to ask. Values follow include/uapi/linux/input-event-codes.h.
`test_key_vocabulary` checks that no name uinput translates is missing."""


def _ydotool_key_code(key: str) -> str:
    """Resolve a key name to the numeric input-event code ydotool takes.

    One digit is the digit key, as on every other backend. Two or more are a
    raw input-event code, ydotool's own vocabulary and what this adapter's
    send_keys tables hand back to press_key; a code below 10 is therefore
    written `"01"`, and the padding is dropped before the tool sees it.
    Anything else is an X11 keysym name or a single unshifted character.

    A name that is no key at all is a ValueError. A documented key with no
    code on an ordinary keyboard is CapabilityUnsupported, whether it arrives
    spelled out or as the brace alias `_YDOTOOL_KEY_ALIASES` leaves out.
    """
    if key not in _YDOTOOL_KEY_ALIASES:
        key = GUIBackend.KEY_ALIASES.get(key, key)
    lowered = (media_key(key) or key).lower()
    if lowered in KEYS_NOT_EVERYWHERE and lowered not in _YDOTOOL_KEYSYM_NAMES:
        raise CapabilityUnsupported(
            Capability.KEY_EVENT,
            "ydotool",
            f"{key!r} is not a key an ordinary keyboard sends, so nothing is "
            "obliged to act on it",
        )
    if len(key) > 1 and key.isascii() and key.isdigit():
        code: str | None = key
    elif lowered in _YDOTOOL_KEYSYM_NAMES:
        code = _YDOTOOL_KEYSYM_NAMES[lowered]
    else:
        code = (
            _YDOTOOL_LETTERS.get(lowered)
            or _YDOTOOL_DIGITS.get(key)
            or _YDOTOOL_PLAIN.get(key)
        )
    if code is None:
        raise ValueError(
            f"unknown key name {key!r} on ydotool; names are X11 keysyms "
            "(`Return`, `F5`, `space`), one unshifted printable ASCII "
            "character, or a Linux input-event code of two or more digits "
            "(`28`, or `01` for a code below 10)"
        )
    return str(int(code))


_YDOTOOL_LETTERS = {
    "a": "30",
    "b": "48",
    "c": "46",
    "d": "32",
    "e": "18",
    "f": "33",
    "g": "34",
    "h": "35",
    "i": "23",
    "j": "36",
    "k": "37",
    "l": "38",
    "m": "50",
    "n": "49",
    "o": "24",
    "p": "25",
    "q": "16",
    "r": "19",
    "s": "31",
    "t": "20",
    "u": "22",
    "v": "47",
    "w": "17",
    "x": "45",
    "y": "21",
    "z": "44",
}
_YDOTOOL_DIGITS = {
    "0": "11",
    "1": "02",
    "2": "03",
    "3": "04",
    "4": "05",
    "5": "06",
    "6": "07",
    "7": "08",
    "8": "09",
    "9": "10",
}
_YDOTOOL_PLAIN = {
    "-": "12",
    "=": "13",
    "[": "26",
    "]": "27",
    "\\": "43",
    ";": "39",
    "'": "40",
    ",": "51",
    ".": "52",
    "/": "53",
    "`": "41",
    " ": "57",
    "\n": "28",  # \n and \r both send Enter -- the same contract the
    "\r": "28",  # sibling tables in base.py, x11.py and uinput.py state,
    "\t": "15",  # fixed there first: without \r, send_keys on CRLF text
    #             raised ValueError mid-string on this backend alone.
}
_YDOTOOL_SHIFTED = {
    "!": "02",
    "@": "03",
    "#": "04",
    "$": "05",
    "%": "06",
    "^": "07",
    "&": "08",
    "*": "09",
    "(": "10",
    ")": "11",
    "_": "12",
    "+": "13",
    "{": "26",
    "}": "27",
    "|": "43",
    ":": "39",
    '"': "40",
    "<": "51",
    ">": "52",
    "?": "53",
    "~": "41",
}
"""ydotool's version of the _SENDKEYS_PLAIN/_SENDKEYS_SHIFTED split in
backends/base.py, and structurally identical to UinputBackend's own
_PLAIN/_SHIFTED -- same categorisation, numeric codes instead of names."""


def _ydotool_resolve_char_key(char: str) -> tuple[str, bool]:
    """resolve_char_key for ydotool: numeric code instead of a keysym name."""
    if len(char) == 1 and char.isascii() and char.isalpha():
        return _YDOTOOL_LETTERS[char.lower()], char.isupper()
    if char in _YDOTOOL_DIGITS:
        return _YDOTOOL_DIGITS[char], False
    if char in _YDOTOOL_PLAIN:
        return _YDOTOOL_PLAIN[char], False
    if char in _YDOTOOL_SHIFTED:
        return _YDOTOOL_SHIFTED[char], True
    raise ValueError(f"{char!r} has no static key mapping on ydotool")


def _delay_ms(delay: float) -> int:
    """Convert a delay in seconds to whole milliseconds, rounding up.

    `int()` truncation floors any sub-millisecond delay to 0 -- full speed,
    which is not what a caller asking for *some* pause meant. 0 stays 0:
    the command tables pass it through as an explicit full-speed flag, so
    the tool's own nonzero default cannot stand in for the documented 0.
    """
    return math.ceil(delay * 1000) if delay else 0


class KeymapWarning(UserWarning):
    """Typed text may not match the requested characters.

    Warned when text is typed through a tool that injects scancodes below the
    compositor: the session's active xkb layout is applied, so "Hello" on an
    AZERTY session arrives as something else.
    """


# Buttons use X11 numbering (1 left, 2 middle, 3 right), the convention this
# API inherits from X11::GUITest's M_BTN1..M_BTN5. ydotool wants evdev codes
# -- 0x00 LEFT, 0x01 RIGHT, 0x02 MIDDLE, note the swap against X11 numbering
# -- with 0x40 meaning press and 0x80 meaning release.
_YDOTOOL_BUTTONS = {1: 0x00, 2: 0x02, 3: 0x01}


def _scroll_argv(name: str, dx: int, dy: int) -> list[str]:
    """Build an xdotool-style scroll: buttons 4/5 vertical, 6/7 horizontal.

    Each axis is its own `click --repeat N button` clause, chained in one
    invocation -- xdotool reads multiple actions from a single argv -- so
    magnitude is honored on both axes instead of collapsing to one click,
    and a horizontal-only request never touches the vertical buttons.
    """
    argv = [name]
    if dy:
        argv += ["click", "--repeat", str(abs(dy)), "4" if dy > 0 else "5"]
    if dx:
        argv += ["click", "--repeat", str(abs(dx)), "7" if dx > 0 else "6"]
    return argv


def _xdotool_like(name: str) -> CommandTable:
    """Wdotool deliberately mirrors xdotool's command surface.

    The delay flag is always passed, never gated on truthiness: with no
    `--delay`, xdotool applies its *own* default of 12ms per key, so the
    documented 0-pause default (`Session.type_text`) typed a 500-character
    string in ~6 seconds on this backend while uinput and x11 honored the
    0 -- and `type_text_naturally`, which sends each character as its own
    `type_text(char, delay=0.0)`, silently carried the tool default per
    keystroke. An explicit `--delay 0` is what the documented 0 means.
    """
    return {
        "move": lambda x, y: [name, "mousemove", "--", str(x), str(y)],
        "button_down": lambda b: [name, "mousedown", str(b)],
        "button_up": lambda b: [name, "mouseup", str(b)],
        "scroll": lambda dx, dy: _scroll_argv(name, dx, dy),
        "key_down": lambda k: [name, "keydown", k],
        "key_up": lambda k: [name, "keyup", k],
        "type": lambda t, ms=0: [name, "type", "--delay", str(ms), "--", t],
    }


_WTYPE_LAST_KEY = ("-p", "VoidSymbol")
"""Ends a wtype invocation with a key nobody needs, so GTK3 honors the rest.

wtype uploads a keymap holding only the keys it was asked for, in the order it
met them, and GTK3 never looks at a keymap's last keycode when it resolves a
key binding. A lone Return, arrow or Ctrl+C was therefore always the one it
could not see: the application received the key and did nothing. Measured on
Hyprland and COSMIC with wtype directly; GTK4 and Qt resolve the last keycode
like any other. This is a release of a key that was never pressed, which no
application measured does anything with.
"""

_WTYPE_BOUND_CHARS = frozenset("\n\t\x1b")
"""Characters wtype sends as Return, Tab and Escape: keys a toolkit acts on
through a binding, where every other character is inserted as text."""


def _wtype_type(text: str, ms: int = 0) -> list[str]:
    """The wtype invocation that types `text`.

    `-d` only for a nonzero delay, unlike _xdotool_like: wtype REFUSES an
    explicit zero -- measured live on COSMIC (2026-12-22), `wtype -d 0 -- hi`
    exits 1 with "Invalid sleep time", which broke every default-delay
    type_text there -- and its own default is no inter-key sleep at all, so
    omitting the flag IS the documented 0 for this one tool.

    `_WTYPE_LAST_KEY` is an option, and nothing after `--` is read as one. So
    text that needs it goes without the `--`, any leading dashes as the keys
    they are.
    """
    argv = ["wtype", *(["-d", str(ms)] if ms else [])]
    if _WTYPE_BOUND_CHARS.isdisjoint(text):
        return [*argv, "--", text]
    rest = text.lstrip("-")
    dashes = ["-k", "minus"] * (len(text) - len(rest))
    return [*argv, *dashes, rest, *_WTYPE_LAST_KEY]


_UNKNOWN_KEY = re.compile(r"no such key name|unknown key\b", re.IGNORECASE)
"""What xdotool and wtype say of a name that is not a key: the caller's
mistake, which every other backend raises as `ValueError`."""

_COMMANDS: dict[str, CommandTable] = {
    "wdotool": _xdotool_like("wdotool"),
    "xdotool": _xdotool_like("xdotool"),
    "wtype": {
        "key_down": lambda k: ["wtype", "-P", k],
        "key_up": lambda k: ["wtype", "-p", k],
        "type": _wtype_type,
    },
    "ydotool": {
        "move": lambda x, y: [
            "ydotool",
            "mousemove",
            "--absolute",
            "-x",
            str(x),
            "-y",
            str(y),
        ],
        "button_down": lambda b: [
            "ydotool",
            "click",
            f"0x{0x40 | _YDOTOOL_BUTTONS[b]:02x}",
        ],
        "button_up": lambda b: [
            "ydotool",
            "click",
            f"0x{0x80 | _YDOTOOL_BUTTONS[b]:02x}",
        ],
        "scroll": lambda dx, dy: [
            "ydotool",
            "mousemove",
            "--wheel",
            "-x",
            str(dx),
            "-y",
            str(dy),
        ],
        "key_down": lambda k: ["ydotool", "key", f"{k}:1"],
        "key_up": lambda k: ["ydotool", "key", f"{k}:0"],
        # `--key-delay` always, for _xdotool_like's reason -- ydotool's own
        # default is 12ms per key too. An explicit 0 is accepted: measured
        # live (2026-12-22), `ydotool type --key-delay 0 -- y` exits 0.
        "type": lambda t, ms=0: ["ydotool", "type", "--key-delay", str(ms), "--", t],
    },
}


def _require_modern_ydotool(timeout: float) -> None:
    """Reject a ydotool this adapter's command table cannot drive.

    The commands in _COMMANDS speak ydotool 1.0's syntax (`mousemove
    --absolute -x`, hex click codes, `key CODE:1`), but Ubuntu 24.04
    ships 0.1.8, whose CLI shares none of it -- every call exits with
    a usage error. Probed at construction, the way grim and
    spectacle are gated at discovery, so the capability is withheld
    here rather than advertised and broken on first use. `mousemove
    --help` naming `--absolute` is the discriminator: 0.1.8 rejects the
    option and its help does not mention it.
    """
    import os

    try:
        result = subprocess.run(
            ["ydotool", "mousemove", "--help"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackendUnavailable(f"ydotool could not be probed: {exc}") from exc
    if "--absolute" not in (result.stdout or "") + (result.stderr or ""):
        raise BackendUnavailable(
            "this ydotool predates 1.0 and takes none of the commands "
            "this adapter emits; install ydotool 1.0+"
        )
    # 1.0 only ever talks to ydotoold over this socket -- confirmed
    # against the client's own source (Client/ydotool.c): a failed
    # connection exits 2 with "Please check if ydotoold is running",
    # never falling back to /dev/uinput itself (that fallback belongs to
    # the *daemon*, a separate process, and to this package's own
    # unrelated UinputBackend). A writable /dev/uinput says nothing
    # about whether ydotoold is actually listening, so it is not
    # consulted here.
    socket_path = os.environ.get("YDOTOOL_SOCKET") or (
        f"{os.environ['XDG_RUNTIME_DIR']}/.ydotool_socket"
        if os.environ.get("XDG_RUNTIME_DIR")
        else "/tmp/.ydotool_socket"
    )
    if not os.path.exists(socket_path):
        raise BackendUnavailable(
            f"ydotoold is not running (no socket at {socket_path}); "
            "start it, or set $YDOTOOL_SOCKET if it listens elsewhere"
        )


@dataclass(frozen=True)
class _ToolProfile:
    """Everything tool-specific this adapter reads outside its command table.

    One record per tool, beside `_COMMANDS`, so a tool's semantics live in
    one place the way `clipboard.py`'s adapter is fully table-driven --
    rather than as `tool.name` string checks scattered through the methods,
    where the next tool added (dotool speaks evdev codes like ydotool;
    another short-lived-process Wayland typer would share wtype's held-key
    batching) silently inherits the defaults for semantics it does not
    have: X11-keysym tables handed to an evdev-vocabulary tool is the exact
    cross-vocabulary failure composite.py's key-table note records
    measuring live on KDE/KWin.

    Every field's default is the common case -- the X11 keysym vocabulary
    xdotool, wdotool and wtype share, no button map needed, no batching, no
    construction probe -- so a new tool with ordinary semantics needs no
    entry at all.
    """

    modifier_keys: dict[str, str] | None = None
    """send_keys()'s modifier sigils, or None for GUIBackend's keysym table."""

    key_aliases: dict[str, str] | None = None
    """send_keys()'s `{BAC}`-style abbreviations, or None for GUIBackend's."""

    resolve_char_key: Callable[[str], tuple[str, bool]] | None = None
    """Per-character key resolution, or None for GUIBackend's."""

    key_code: Callable[[str], str] | None = None
    """press_key/release_key's name resolution, for a tool whose key
    vocabulary is not the X11 keysym names the public API documents
    (ydotool's numeric codes); None passes the name through as written."""

    buttons: dict[int, int] | None = None
    """X11 button number -> the tool's own code, for a tool whose command
    table indexes one; None for a tool that takes X11 numbers directly."""

    batches_held_keys: bool = False
    """True for a tool that is a short-lived client whose held keys die with
    its process (wtype), so chords must be queued into one invocation."""

    modifier_names: dict[str, str] | None = None
    """X11 keysym -> the tool's held-modifier vocabulary, for a batching
    tool whose modifiers need a dedicated flag (wtype's `-M`/`-m`)."""

    shifted: dict[str, str] | None = None
    """key name -> what it is with Shift held, for a tool whose own keymap
    has no shifted symbols (wtype)."""

    batch_tail: tuple[str, ...] = ()
    """Arguments ending every batched invocation (wtype's `_WTYPE_LAST_KEY`)."""

    probe: Callable[[float], None] | None = None
    """Construction-time gate, handed the subprocess timeout; raises
    BackendUnavailable for an installation the command table cannot drive."""


_PROFILES: dict[str, _ToolProfile] = {
    "ydotool": _ToolProfile(
        modifier_keys=_YDOTOOL_MODIFIER_KEYS,
        key_aliases=_YDOTOOL_KEY_ALIASES,
        resolve_char_key=_ydotool_resolve_char_key,
        key_code=_ydotool_key_code,
        buttons=_YDOTOOL_BUTTONS,
        # A lambda, deliberately: it late-binds the module global, so the
        # suite can patch `_require_modern_ydotool` without reaching into
        # this frozen table.
        probe=lambda timeout: _require_modern_ydotool(timeout),
    ),
    "wtype": _ToolProfile(
        batches_held_keys=True,
        modifier_names=_WTYPE_MODIFIER_NAMES,
        shifted=_WTYPE_SHIFTED,
        batch_tail=_WTYPE_LAST_KEY,
    ),
}

_DEFAULT_PROFILE = _ToolProfile()


class ToolInputBackend(GUIBackend):
    """Injection through whichever input tool is installed."""

    def __init__(self, tool, runner=None, timeout=_SUBPROCESS_TIMEOUT):
        """Drive `tool`, optionally through an injected `runner`.

        `timeout` bounds every command this backend runs, `type_text`
        included -- raise it for a long string typed with a large per-key
        delay, where the default would otherwise cut a legitimate call short.
        """
        if tool.name not in _COMMANDS:
            raise BackendUnavailable(f"no command mapping for {tool.name!r}")
        self.tool = tool
        self._commands = _COMMANDS[tool.name]
        self._profile = _PROFILES.get(tool.name, _DEFAULT_PROFILE)
        self._timeout = timeout
        if runner is None and self._profile.probe is not None:
            self._profile.probe(timeout)
        self._runner = runner or self._run
        self._held_queue: list[str] = []
        self._held: set[str] = set()
        self._sent_as: dict[str, str] = {}

    # GUIBackend.name/MODIFIER_KEYS/KEY_ALIASES are plain, writable class
    # attributes so a subclass can just set e.g. `name = "atspi"`; overriding
    # them with a read-only @property here is what lets this backend derive
    # them from `self.tool` instead. Nothing assigns to them externally, so
    # the narrowing is safe -- mypy checks it against the general case, not
    # this codebase.
    @property
    def name(self) -> str:  # type: ignore[override]
        """Identifier for this backend, e.g. 'input:wdotool'."""
        return f"input:{self.tool.name}"

    @property
    def capabilities(self):
        # Intersect what the tool claims with what this adapter can actually
        # build a command for: wtype has no pointer commands, so it must not
        # advertise pointer capabilities however it is registered.
        """What the tool claims, narrowed to what this adapter can build."""
        buildable = set()
        if "move" in self._commands:
            buildable.add(Capability.POINTER_MOVE)
        if "button_down" in self._commands:
            buildable.add(Capability.POINTER_BUTTON)
        if "scroll" in self._commands:
            buildable.add(Capability.POINTER_SCROLL)
        if "key_down" in self._commands:
            buildable.add(Capability.KEY_EVENT)
        if "type" in self._commands:
            buildable.add(Capability.TEXT_ENTRY)
        return CapabilitySet(buildable & set(self.tool.capabilities))

    @property
    def keymap_safe(self):  # type: ignore[override]
        """Whether typed text is guaranteed to match the requested characters.

        Read off the tool, which is why this is a property over GUIBackend's
        plain attribute -- the same override the key-name tables below make.
        """
        return self.tool.keymap_safe

    # -- send_keys() key-name tables ---------------------------------------
    #
    # xdotool, wdotool and wtype all take X11 keysym names, so GUIBackend's
    # own defaults already work for them unmodified. ydotool alone needs
    # numeric evdev codes instead -- these three cannot be plain class
    # attributes like every other backend's because the right table depends
    # on which tool this instance wraps, decided only at __init__ time,
    # which is what `_ToolProfile` carries.

    @property
    def MODIFIER_KEYS(self):  # type: ignore[override]
        """send_keys()'s modifiers, in whichever vocabulary self.tool speaks."""
        return self._profile.modifier_keys or GUIBackend.MODIFIER_KEYS

    @property
    def KEY_ALIASES(self):  # type: ignore[override]
        """send_keys()'s `{BAC}`-style abbreviations, ditto."""
        return self._profile.key_aliases or GUIBackend.KEY_ALIASES

    def resolve_char_key(self, char):
        """The (key name, needs_shift) send_keys() uses to press one char."""
        if self._profile.resolve_char_key is not None:
            return self._profile.resolve_char_key(char)
        return super().resolve_char_key(char)

    def _run(self, argv):
        """Run `argv`, raising if the tool reports failure or hangs."""
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self._timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise PyGUITestError(f"{shlex.join(argv)} timed out") from exc
        if result.returncode != 0:
            # Prefer stderr, the conventional stream for error text, but some
            # tools (ydotool included, on some builds) print theirs to stdout
            # instead -- falling back silently to "no output" when stdout
            # actually held the reason was a real, live source of confusion.
            output = result.stderr.strip() or result.stdout.strip() or "no output"
            message = f"{shlex.join(argv)} failed ({result.returncode}): {output}"
            if _UNKNOWN_KEY.search(output):
                raise ValueError(message)
            raise PyGUITestError(message)
        if _UNKNOWN_KEY.search(result.stderr):
            # xdotool says "No such key name ... Ignoring it" and exits 0.
            raise ValueError(f"{shlex.join(argv)}: {result.stderr.strip()}")
        return result

    # -- pointer -----------------------------------------------------------

    def move_mouse(self, x, y, screen=0):
        """Move the pointer to an absolute position."""
        self.require(Capability.POINTER_MOVE)
        return self._runner(self._commands["move"](x, y))

    def _check_button(self, button):
        """Raise a typed error for a button this tool has no mapping for.

        A code-mapped tool's command table is a plain dict keyed by X11
        button number (ydotool's `_YDOTOOL_BUTTONS`); an unmapped one would
        otherwise surface as a bare KeyError from deep inside the lambda,
        indistinguishable from a bug in this package.
        """
        buttons = self._profile.buttons
        if buttons is not None and button not in buttons:
            raise CapabilityUnsupported(
                Capability.POINTER_BUTTON,
                self.name,
                f"button {button!r} has no {self.tool.name} mapping",
            )

    def press_button(self, button):
        """Press a mouse button."""
        self.require(Capability.POINTER_BUTTON)
        self._check_button(button)
        return self._runner(self._commands["button_down"](button))

    def release_button(self, button):
        """Release a mouse button."""
        self.require(Capability.POINTER_BUTTON)
        self._check_button(button)
        return self._runner(self._commands["button_up"](button))

    def scroll(self, dx=0, dy=0):
        """Scroll by axis steps."""
        self.require(Capability.POINTER_SCROLL)
        if not dx and not dy:
            return None
        return self._runner(self._commands["scroll"](dx, dy))

    # -- keyboard ----------------------------------------------------------

    @property
    def undelivered_held_keys(self):  # type: ignore[override]
        """Keys press_key accepted but has not yet handed to the desktop.

        Non-empty only for a `batches_held_keys` tool (wtype), whose press
        is queued until the matching release runs the whole chord as one
        invocation -- see release_key. CompositeBackend reads this before
        routing an injection to any *other* member: a click dispatched to
        the pointer member while this one still holds a queued Ctrl would
        land before the modifier ever reaches the compositor, the same
        silent unmodified-input failure type_text's own guard below refuses
        for the in-member case.
        """
        return tuple(sorted(self._held))

    def press_key(self, key):
        """Press a key by name.

        A `batches_held_keys` tool (wtype) is queued rather than run
        immediately, and a recognized modifier is sent via `-M` rather than
        `-P` -- see release_key, which actually runs the batch, for why
        both matter.
        """
        self.require(Capability.KEY_EVENT)
        if self._profile.batches_held_keys:
            names = self._profile.modifier_names or {}
            flag = "-M" if key in names else "-P"
            self._sent_as[key] = names.get(key) or self._as_shifted(key)
            self._held_queue += [flag, self._sent_as[key]]
            self._held.add(key)
            return None
        if self._profile.key_code is not None:
            key = self._profile.key_code(key)
        return self._runner(self._commands["key_down"](key))

    def _as_shifted(self, key):
        """`key`, or the symbol it types where Shift is the modifier held.

        Only Shift on its own, which is how a character is typed. With Ctrl,
        Alt or Super held too the chord is a command, and an application
        matches one of those by the key's plain name.
        """
        names = self._profile.modifier_names or {}
        holding = {names[held] for held in self._held if held in names}
        if self._profile.shifted is None or holding - {"capslock"} != {"shift"}:
            return key
        return self._profile.shifted.get(key, key)

    def release_key(self, key):
        """Release a key by name.

        A `batches_held_keys` tool -- wtype today -- needs two departures
        from the obvious one-call-per-event shape, both found live on
        COSMIC chasing a single symptom: send_keys("^(a)") selected nothing
        and send_keys("^(c)") then copied nothing.

        First, batching. wtype's own man page warns "the modifiers get
        released automatically once the program terminates" -- each
        invocation is a short-lived Wayland client, so a separate process
        per press and release (fine for every other tool here, whose
        held-key state lives in the X server or a uinput device instead)
        released Ctrl before the "a" press's own process even existed.
        Queuing every press and release and running them as one invocation
        once nothing is left held keeps the whole chord inside a single
        process's lifetime.

        Second, and still needed even batched into one process: `-P
        Control_L`/`-p Control_L` presses and releases the physical key but
        does not register as a held *modifier* the way `-M ctrl`/`-m ctrl`
        does -- confirmed by testing both directly against a live COSMIC
        app, one call apart. The profile's `modifier_names` is what routes
        a recognized modifier through `-M`/`-m` instead.
        """
        self.require(Capability.KEY_EVENT)
        if self._profile.batches_held_keys:
            names = self._profile.modifier_names or {}
            flag = "-m" if key in names else "-p"
            sent = self._sent_as.pop(key, None) or names.get(key, key)
            self._held_queue += [flag, sent]
            self._held.discard(key)
            if self._held:
                return None
            argv = [self.tool.name, *self._held_queue, *self._profile.batch_tail]
            self._held_queue = []
            return self._runner(argv)
        if self._profile.key_code is not None:
            key = self._profile.key_code(key)
        return self._runner(self._commands["key_up"](key))

    def type_text(self, text, delay=0.0, allow_keymap_unsafe=True):
        """Type `text`, pausing `delay` seconds between characters.

        The delay becomes the tool's own inter-key flag rather than a Python
        sleep, so the whole string is still one invocation.

        Warns when the active tool cannot guarantee the characters arrive as
        written; pass allow_keymap_unsafe=False to refuse instead, which is the
        right setting for a suite that asserts on typed content.

        Raises for a `batches_held_keys` tool (wtype) specifically if a
        modifier `press_key` opened is still held: this call would run in a
        process of its own, started *after* the held key's process has
        already exited and released it (see release_key's docstring on why
        that release happens the moment the process ends), so the text
        would arrive unmodified and the caller would have no way to tell.
        `send_keys()`'s own chords never hit this -- everything inside one
        stays on press_key/tap_key/release_key, never type_text -- so it is
        only a direct, interleaved call to the public API that can.
        """
        self.require(Capability.TEXT_ENTRY)
        if self._profile.batches_held_keys and self._held:
            raise PyGUITestError(
                f"{self.tool.name} cannot type text while "
                f"{sorted(self._held)} is "
                "held -- it only holds a key for the lifetime of one process, "
                "and this call would run in a separate one, after that "
                "process (and the hold with it) has already ended; release "
                "the key first, or use send_keys() for the whole combination"
            )
        if not self.tool.keymap_safe:
            message = (
                f"{self.tool.name} injects scancodes below the compositor; typed "
                "text depends on the session's keyboard layout"
            )
            if not allow_keymap_unsafe:
                raise PyGUITestError(message)
            warnings.warn(message, KeymapWarning, stacklevel=2)
        if self.tool.name == "ydotool":
            # It skips a character it has no key for and still exits 0.
            for char in text:
                if char not in "\n\t":
                    _ydotool_resolve_char_key(char)
        return self._runner(self._commands["type"](text, _delay_ms(delay)))
