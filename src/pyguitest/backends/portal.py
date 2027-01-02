"""Input injection via the RemoteDesktop XDG desktop portal.

The audit's other named gap, alongside libei: `org.freedesktop.portal.RemoteDesktop`
is the cross-desktop, unprivileged, consent-based input path -- no /dev/uinput,
no CLI tool, works the same on GNOME and KDE. `NotifyKeyboardKeysym` in
particular sends an X11 keysym value directly rather than a keycode, so the
*compositor* resolves it against whatever layout is actually active -- the
same keymap-safety property libei promises, over an interface every major
desktop already ships a portal backend for.

Scope actually implemented: keyboard (press_key/release_key/type_text),
pointer buttons, and scroll. Deliberately NOT move_mouse: absolute pointer
positioning over this portal needs a PipeWire stream id
(NotifyPointerMotionAbsolute's `stream` argument), which only exists after
negotiating a *second*, separate consent dialog with the ScreenCast portal --
materially bigger scope than this pass. Relative motion
(NotifyPointerMotion) needs no stream, but this package's move_mouse
contract is absolute, and there is no query to establish a starting point to
compute a relative delta from either.

Every method signature below is transcribed from the actual RemoteDesktop
portal XML (org.freedesktop.portal.RemoteDesktop.xml in the
xdg-desktop-portal source), not assumed. The CreateSession/SelectDevices/
Start negotiation has now been run against a real xdg-desktop-portal
(1.22.1, Fedora 44/GNOME) and completes; the keyboard/pointer/scroll
methods past that point still haven't been -- Start() needs a user
physically present to click Allow, which this got, but exercising what
comes after is still an open gap.

`CreateSession` passes a `session_handle_token` for a real, load-bearing
reason, not tidiness: omitting it crashes xdg-desktop-portal 1.22.1
outright (SIGABRT, `assertion failed: (session->token != NULL)` in
xdp-session.c) rather than returning an error, taking the portal down for
every app using it system-wide until systemd restarts it. Confirmed live
by reproducing the crash with a bare `gdbus call` (nothing pyguitest-side
involved) and then fixing it the same way here. Do not remove this option.
"""

from __future__ import annotations

import contextlib
import os
import select
import threading
import time
import uuid

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    PermissionRequired,
    PyGUITestError,
)
from . import portalrequest as _portalrequest
from .base import MEDIA_KEYS, GUIBackend, media_key

__all__ = ["PortalBackend", "available"]

_BUS_NAME = "org.freedesktop.portal.Desktop"
_OBJECT_PATH = "/org/freedesktop/portal/desktop"
_INTERFACE = "org.freedesktop.portal.RemoteDesktop"
_CLIPBOARD_INTERFACE = "org.freedesktop.portal.Clipboard"

_CLIPBOARD_MIME = "text/plain;charset=utf-8"
"""The MIME type this backend offers when it owns the selection.

`Session.get_clipboard`/`set_clipboard` are text-only by signature, so
advertising more would promise something the API above cannot express."""

_CLIPBOARD_READ_TIMEOUT = 5.0
"""Seconds to spend draining one SelectionRead pipe.

The writer is the selection's owner, reached through the portal, and it
may be an application that is busy or wedged. A clipboard read that hangs
forever inside a test run is worse than one that gives up and says so."""

_CLIPBOARD_WRITE_TIMEOUT = 5.0
"""Seconds to spend filling one SelectionWrite pipe.

The same bound as the read, for the same reason pointed the other way: the
reader is whichever application is pasting, reached through the portal, and
a pipe it never drains would otherwise hold the clipboard service thread
for the rest of the session."""

_CLIPBOARD_READ_MIMES = (
    "text/plain;charset=utf-8",
    "text/plain",
    "UTF8_STRING",
    "STRING",
)
"""What to ask for when *reading*, in order of preference.

Defensive, and known to be unnecessary on GNOME. The owner decides what
it advertises and is under no obligation to spell text the way this
package does, so a single spelling would read an empty clipboard against
an owner that picked another -- but Mutter maps X11 target atoms onto
MIME types on the way across, and `text/plain;charset=utf-8` reads an
`xclip`-owned selection correctly even though `xclip` itself advertises
only `TARGETS` and `UTF8_STRING` (measured 2026-09-04, both halves).

The names below the first are therefore untested guesses at what some
*other* portal implementation might want, kept because they cost nothing
when the first works and because the alternative -- reading the offered
types out of the `SelectionOwnerChanged` signal -- is real work that
nothing has yet shown to be needed. Do not read this list as evidence
that any of them is ever required."""

# AvailableDeviceTypes / SelectDevices bitmask, per the portal's own spec.
_DEVICE_KEYBOARD = 1
_DEVICE_POINTER = 2

_PRESSED = 1
_RELEASED = 0

# SelectDevices `persist_mode`, per the RemoteDesktop XML.
PERSIST_NONE = 0
"""Do not persist permissions; every session prompts. The default."""
PERSIST_WHILE_RUNNING = 1
"""Permissions persist as long as the application is running."""
PERSIST_UNTIL_REVOKED = 2
"""Permissions persist until the user explicitly revokes them."""

# Evdev button codes -- NotifyPointerButton is documented as taking these,
# the same numbering ToolInputBackend's ydotool adapter and UinputBackend
# both already use for the same reason.
_BUTTONS = {1: 0x110, 2: 0x112, 3: 0x111}  # BTN_LEFT, BTN_MIDDLE, BTN_RIGHT

# Printable-Latin-1 keysyms, written as the character each one names rather
# than as a number. Across that range an X11 keysym value *is* the codepoint
# -- the identity `_keysym_for_name`'s single-character fallback already runs
# on -- so `ord` derives every value below and no hex constant is typed by
# hand for any of them. What cannot be derived is the pairing: there is no
# rule taking `=` to the name `equal`, so that much is keysymdef.h's and is
# listed.
#
# These were the gap. A caller passing `=` resolved through the fallback while
# the *name* `equal` raised ValueError, so this backend accepted a quarter of
# the vocabulary `Session.press_key` documents and `docs/input.md` teaches --
# on the transport a generated Wayland script is told to use. Worse than
# `press_key` alone: `sendkeys.py` asks `resolve_char_key` for a character's
# key *name* and presses that, so every `send_keys` chord or brace set holding
# punctuation -- `^(-)`, `{.}`, `%(=)` -- raised here while working on x11,
# win32 and macquartz.
_CHARACTER_KEYSYMS = {
    "space": " ",
    "exclam": "!",
    "quotedbl": '"',
    "numbersign": "#",
    "dollar": "$",
    "percent": "%",
    "ampersand": "&",
    "apostrophe": "'",
    "parenleft": "(",
    "parenright": ")",
    "asterisk": "*",
    "plus": "+",
    "comma": ",",
    "minus": "-",
    "period": ".",
    "slash": "/",
    "colon": ":",
    "semicolon": ";",
    "less": "<",
    "equal": "=",
    "greater": ">",
    "question": "?",
    "at": "@",
    "bracketleft": "[",
    "backslash": "\\",
    "bracketright": "]",
    "asciicircum": "^",
    "underscore": "_",
    "grave": "`",
    "braceleft": "{",
    "bar": "|",
    "braceright": "}",
    "asciitilde": "~",
}
"""X11 keysym name -> the character it names, for printable Latin-1.

Includes the shifted-character names (`plus`, `exclam`, `at`, `asciitilde`)
that `uinput` deliberately refuses, and the asymmetry is not an oversight in
either place: a scancode backend has no single key for a character that needs
Shift held, while this one hands the compositor a keysym and lets its keymap
decide how to produce it. A keysym transport is exactly the backend that can
honor these.
"""

_LATIN1_NAMES = [
    "nobreakspace",
    "exclamdown",
    "cent",
    "sterling",
    "currency",
    "yen",
    "brokenbar",
    "section",
    "diaeresis",
    "copyright",
    "ordfeminine",
    "guillemotleft",
    "notsign",
    "hyphen",
    "registered",
    "macron",
    "degree",
    "plusminus",
    "twosuperior",
    "threesuperior",
    "acute",
    "mu",
    "paragraph",
    "periodcentered",
    "cedilla",
    "onesuperior",
    "masculine",
    "guillemotright",
    "onequarter",
    "onehalf",
    "threequarters",
    "questiondown",
    "Agrave",
    "Aacute",
    "Acircumflex",
    "Atilde",
    "Adiaeresis",
    "Aring",
    "AE",
    "Ccedilla",
    "Egrave",
    "Eacute",
    "Ecircumflex",
    "Ediaeresis",
    "Igrave",
    "Iacute",
    "Icircumflex",
    "Idiaeresis",
    "Eth",
    "Ntilde",
    "Ograve",
    "Oacute",
    "Ocircumflex",
    "Otilde",
    "Odiaeresis",
    "multiply",
    "Ooblique",
    "Ugrave",
    "Uacute",
    "Ucircumflex",
    "Udiaeresis",
    "Yacute",
    "Thorn",
    "ssharp",
    "agrave",
    "aacute",
    "acircumflex",
    "atilde",
    "adiaeresis",
    "aring",
    "ae",
    "ccedilla",
    "egrave",
    "eacute",
    "ecircumflex",
    "ediaeresis",
    "igrave",
    "iacute",
    "icircumflex",
    "idiaeresis",
    "eth",
    "ntilde",
    "ograve",
    "oacute",
    "ocircumflex",
    "otilde",
    "odiaeresis",
    "division",
    "oslash",
    "ugrave",
    "uacute",
    "ucircumflex",
    "udiaeresis",
    "yacute",
    "thorn",
    "ydiaeresis",
]
"""X11's names for the characters from 0xA0 to 0xFF, in order: a keysym there is
its codepoint."""

_F1_KEYSYM = 0xFFBE
_LAST_FUNCTION_KEY = 35
"""X11 names F1-F35 contiguously from `_F1_KEYSYM`, and stops there.

0xFFE0 is F35 and 0xFFE1 is `Shift_L`, so the derivation below is bounded at
35 rather than left open: one past the end is a modifier, and answering for
`F36` would be inventing a keysym -- the thing this module's tables were
hand-verified to avoid. The old hand-listing stopped at F12 for no reason but
where the typing stopped, which left `F13`-`F24` refused on a backend that can
press them perfectly well.
"""

_KP_0_KEYSYM = 0xFFB0
"""`KP_0`-`KP_9` run contiguously from here. The digits derive; the rest do not."""

# X11 keysym values for the names GUIBackend.MODIFIER_KEYS/KEY_ALIASES use by
# default -- verified against X11/keysymdef.h, not assumed, and now checked
# against python-xlib's own table for every entry at once by
# `test_every_portal_keysym_matches_the_real_x11_table`. NotifyKeyboardKeysym
# takes a keysym directly, so this backend needs no override of those tables
# or of resolve_char_key: the base class's X11-style names and single-character
# ASCII/Latin-1/Unicode fallback already name exactly what this needs.
_NAMED_KEYSYMS = {
    "BackSpace": 0xFF08,
    "Tab": 0xFF09,
    "ISO_Left_Tab": 0xFE20,
    "Return": 0xFF0D,
    "Pause": 0xFF13,
    "Sys_Req": 0xFF15,
    "Scroll_Lock": 0xFF14,
    "Escape": 0xFF1B,
    "Delete": 0xFFFF,
    "Home": 0xFF50,
    "Left": 0xFF51,
    "Up": 0xFF52,
    "Right": 0xFF53,
    "Down": 0xFF54,
    "Prior": 0xFF55,
    "Next": 0xFF56,
    # keysymdef.h's own second names for the two above, and the spelling
    # docs/input.md teaches. Left out, `press_key("Page_Up")` worked on X11,
    # uinput and macOS and was a ValueError here.
    "Page_Up": 0xFF55,
    "Page_Down": 0xFF56,
    "End": 0xFF57,
    "Print": 0xFF61,
    "Insert": 0xFF63,
    "Menu": 0xFF67,
    "Cancel": 0xFF69,
    "Help": 0xFF6A,
    "Break": 0xFF6B,
    "Num_Lock": 0xFF7F,
    "Shift_L": 0xFFE1,
    "Shift_R": 0xFFE2,
    "Control_L": 0xFFE3,
    "Control_R": 0xFFE4,
    "Caps_Lock": 0xFFE5,
    "Meta_L": 0xFFE7,
    "Meta_R": 0xFFE8,
    "Alt_L": 0xFFE9,
    "Alt_R": 0xFFEA,
    "Super_L": 0xFFEB,
    "Super_R": 0xFFEC,
    "ISO_Level3_Shift": 0xFE03,
    # The keypad's named keys, which no rule derives -- `KP_Home` is 0xFF95
    # and `KP_Multiply` 0xFFAA, with the block in between ordered by nothing
    # a reader could predict. Its digits and the three families above it do
    # derive, and are merged in below rather than listed twice.
    "KP_Space": 0xFF80,
    "KP_Tab": 0xFF89,
    "KP_Enter": 0xFF8D,
    "KP_F1": 0xFF91,
    "KP_F2": 0xFF92,
    "KP_F3": 0xFF93,
    "KP_F4": 0xFF94,
    "KP_Home": 0xFF95,
    "KP_Left": 0xFF96,
    "KP_Up": 0xFF97,
    "KP_Right": 0xFF98,
    "KP_Down": 0xFF99,
    "KP_Prior": 0xFF9A,
    "KP_Next": 0xFF9B,
    "KP_End": 0xFF9C,
    "KP_Begin": 0xFF9D,
    "KP_Insert": 0xFF9E,
    "KP_Delete": 0xFF9F,
    "KP_Multiply": 0xFFAA,
    "KP_Add": 0xFFAB,
    "KP_Separator": 0xFFAC,
    "KP_Subtract": 0xFFAD,
    "KP_Decimal": 0xFFAE,
    "KP_Divide": 0xFFAF,
    "KP_Equal": 0xFFBD,
    "KP_Page_Up": 0xFF9A,
    "KP_Page_Down": 0xFF9B,
    "Linefeed": 0xFF0A,
    "Clear": 0xFF0B,
    "Multi_key": 0xFF20,
    "Begin": 0xFF58,
    "Select": 0xFF60,
    "Execute": 0xFF62,
    "Undo": 0xFF65,
    "Redo": 0xFF66,
    "Find": 0xFF68,
    "Mode_switch": 0xFF7E,
    "Hyper_L": 0xFFED,
    "Kanji": 0xFF21,
    "Muhenkan": 0xFF22,
    "Henkan": 0xFF23,
    "Henkan_Mode": 0xFF23,
    "Hiragana_Katakana": 0xFF27,
    "Zenkaku_Hankaku": 0xFF2A,
    "Kana_Lock": 0xFF2D,
    "Eisu_toggle": 0xFF30,
    "Hangul": 0xFF31,
    "Hangul_Hanja": 0xFF34,
    "Hyper_R": 0xFFEE,
    **{name: ord(char) for name, char in _CHARACTER_KEYSYMS.items()},
    **{name: 0xA0 + offset for offset, name in enumerate(_LATIN1_NAMES)},
    # Second names keysymdef.h gives some of the characters above.
    "quoteright": 0x27,
    "quoteleft": 0x60,
    "ETH": 0xD0,
    "THORN": 0xDE,
    **{
        f"F{number}": _F1_KEYSYM + number - 1
        for number in range(1, _LAST_FUNCTION_KEY + 1)
    },
    **{f"KP_{digit}": _KP_0_KEYSYM + digit for digit in range(10)},
}

_CONTROL_KEYSYMS = {
    "\n": "Return",
    "\r": "Return",
    "\t": "Tab",
    "\b": "BackSpace",
    "\x1b": "Escape",
}
"""Control characters, mapped to the key they mean. The same table
X11Backend keeps, and for the same reason.

A control character has no keysym of its own in the Latin-1 range the
fallback below covers, so without this `type_text("hello\n")` sent
`0x01000000 | 10` -- the Unicode keysym form of U+000A, which names no
key on any keymap -- instead of Return, and the newline every caller
means as "press Enter" did nothing. uinput maps `"\n"` to ENTER and
X11Backend maps it to Return already; this is the third backend agreeing
with them rather than a new convention."""


def _keysym_for_name(name: str) -> int:
    """An X11 keysym value for a key name or single character.

    Named keys come from the table above, then the control characters
    beside it. A single character otherwise falls back to its own
    codepoint for Latin-1 (X11 keysym values equal the codepoint by
    definition in that range, the same rule X11Backend's _char_keysym
    uses), or the Unicode keysym form for anything past it.

    "Latin-1" here is the printable halves only -- 0x20-0x7E and
    0xA0-0xFF. The identity does not hold across the 0x7F-0x9F hole
    between them: that is DEL and the C1 control block, which keysymdef.h
    names nothing in, so the value returned for them was not the keysym
    for anything. Nothing was typed and nothing was raised either -- the
    portal took a number that means no key and did whatever it liked with
    it. They take the refusal below instead, which `type_text` turns into
    a message naming the character.
    """
    if name in _NAMED_KEYSYMS:
        return _NAMED_KEYSYMS[name]
    if name in _CONTROL_KEYSYMS:
        return _NAMED_KEYSYMS[_CONTROL_KEYSYMS[name]]
    media = media_key(name)
    if media is not None:
        return MEDIA_KEYS[media][0]
    if len(name) == 1:
        codepoint = ord(name)
        if 0x20 <= codepoint <= 0x7E or 0xA0 <= codepoint <= 0xFF:
            return codepoint
        if codepoint > 0xFF:
            return 0x01000000 | codepoint
    raise ValueError(f"unknown key name {name!r}")


def available():
    """Whether the library this backend needs is importable."""
    return _portalrequest.available()


def _drain(fd, timeout=_CLIPBOARD_READ_TIMEOUT):
    """Read a pipe to EOF and return the bytes. Always closes `fd`.

    Not `os.fdopen(fd).read()`, which is what this replaced and what a
    live run caught: the descriptor the portal hands back can be
    **non-blocking**, and `BufferedReader.read()` answers None rather than
    bytes when a non-blocking read has nothing ready yet. The caller then
    got `AttributeError: 'NoneType' object has no attribute 'decode'` --
    seen on GNOME 2026-09-04, reading a selection whose owner had not put
    its bytes in the pipe by the time we looked.

    So this waits on the descriptor instead of assuming, and bounds the
    wait: the writer is another application, reached through the portal,
    and a clipboard read that blocks forever inside a test run is the
    worst of the available failures.
    """
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PyGUITestError(
                    f"the clipboard owner did not finish writing within {timeout}s"
                )
            if not select.select([fd], [], [], remaining)[0]:
                continue  # nothing ready; the deadline above ends this
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                continue  # readable, then not: try again until the deadline
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
    finally:
        os.close(fd)


def _fill(fd, data, timeout=_CLIPBOARD_WRITE_TIMEOUT):
    """Write `data` into a pipe to the last byte. Always closes `fd`.

    The write-direction twin of `_drain`, and it exists for the fact
    `_drain` measured: the descriptor the portal hands over can be
    **non-blocking**. `os.fdopen(fd, "wb").write(content)` -- what this
    replaced -- is fine while the content fits the pipe buffer, and
    raises `BlockingIOError` the moment it does not. Linux's default
    buffer is 64KiB, so a clipboard set to anything larger failed
    mid-serve, every time, while every small payload worked: the
    transfer was answered `SelectionWriteDone(success=False)` and the
    clipboard read as empty for exactly the content a caller had gone
    out of their way to put there.

    So this waits on the descriptor the way `_drain` does, retries a
    refused write rather than treating it as an error, and keeps writing
    until nothing is left -- `os.write` is free to take less than it was
    offered, which it does on a pipe that is nearly full, and a short
    write believed is a truncated clipboard.

    Bounded for `_drain`'s reason, pointed the other way: the reader is
    another application reached through the portal, and this runs on the
    clipboard service thread, where blocking forever would stop every
    later paste as well as this one.

    And the bound is *made* to hold rather than assumed to, which is the
    one place this is not simply `_drain` mirrored. `O_NONBLOCK` is a
    property of the open file description, so what arrives over the bus is
    whatever the portal implementation passed to `g_unix_open_pipe` --
    Mutter's, KDE's and wlroots' each decide that for themselves, and the
    interface promises nothing either way. `_drain` survives both answers
    by construction: a `read` after `select` says readable returns what is
    there. A `write` does not. Measured: on a *blocking* descriptor
    `select` reports writable, and the `os.write` that follows copies what
    fits and then sleeps inside that single syscall until a reader drains
    the rest -- 1MB offered, 64KiB taken, returning only when the read end
    closed. No deadline tested between iterations can interrupt one
    syscall, so every bound below described nothing for exactly the large
    payload it was added for. Setting the flag here costs one `fcntl` and
    is a no-op on the descriptor GNOME was measured handing over; the
    retry loop below is already written for what it makes `os.write` do.
    """
    view = memoryview(data)
    deadline = time.monotonic() + timeout
    try:
        # Inside the try, so the descriptor is still closed on the way out
        # if the flag cannot be set at all.
        with contextlib.suppress(OSError):
            # Nothing to do about a descriptor that will not take the flag,
            # and it is not a reason to refuse a transfer that may well fit
            # the pipe buffer: the write below is what it always was.
            os.set_blocking(fd, False)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PyGUITestError(
                    f"the clipboard reader did not finish reading within {timeout}s"
                )
            if not select.select([], [fd], [], remaining)[1]:
                continue  # not writable yet; the deadline above ends this
            try:
                written = os.write(fd, view)
            except BlockingIOError:
                continue  # writable, then not: try again until the deadline
            view = view[written:]
    finally:
        os.close(fd)


class PortalBackend(GUIBackend):
    """Keyboard and pointer button/scroll injection via the portal."""

    name = "portal"

    def __init__(
        self,
        connection=None,
        session_handle=None,
        restore_token=None,
        persist_mode=PERSIST_NONE,
        clipboard=False,
    ):
        """Connect to the session bus and negotiate a RemoteDesktop session.

        Accepts an injected `connection` and/or `session_handle` for tests --
        passing `session_handle` skips negotiation (and so the consent
        dialog) entirely, which is the only way to unit test anything past
        construction without a live portal and a user to click Allow.

        `persist_mode` and `restore_token` are how a caller avoids being
        prompted on every launch. Ask for persistence with
        `persist_mode=PERSIST_UNTIL_REVOKED`, then read `self.restore_token`
        after construction and hand it back as `restore_token=` next time;
        the portal recognizes the prior grant and skips straight past the
        dialog. Each successful restore mints a *new* token, so always save
        the one from the latest session rather than reusing the old one.

        This deliberately never writes the token anywhere. A restore_token
        is a standing grant of keyboard and pointer injection to whoever
        presents it -- a credential, not a convenience flag -- so where it
        is stored is the caller's decision to make, not this library's.
        Nothing persists unless a caller opts in by asking for a
        persist_mode and saving what comes back.

        Passing a `restore_token` while leaving `persist_mode` at
        PERSIST_NONE raises ValueError rather than quietly spending the
        token. The portal consumes a presented token and only mints a
        replacement when persistence was requested, so that pairing ends
        the grant it was meant to renew: `self.restore_token` comes back
        None, and a caller following the save-the-latest rule above writes
        that None over the token it just burned. python-libei refuses the
        same combination in `RemoteDesktopSession.negotiate`, and
        `eiinput.py` documents the contract -- this is the third copy of it
        agreeing rather than the one path that spends the token.
        """
        if restore_token is not None and persist_mode == PERSIST_NONE:
            raise ValueError(
                "restore_token was given with persist_mode=PERSIST_NONE: the "
                "portal consumes a restore token on use and only issues a "
                "new one when persistence is requested, so this would spend "
                "the saved token and hand back None. Pass a persist_mode too."
            )
        modules = _portalrequest.gio()
        if modules is None:
            raise BackendUnavailable(
                "PyGObject is not installed; pip install 'pyguitest[atspi]' "
                "pulls in the same dependency this needs (see README)"
            )
        self._Gio, self._GLib = modules
        if connection is not None:
            self._connection = connection
        else:
            try:
                self._connection = self._Gio.bus_get_sync(
                    self._Gio.BusType.SESSION, None
                )
            except Exception as exc:
                raise BackendUnavailable(
                    f"cannot reach the session bus: {exc}"
                ) from exc
        self._persist_mode = persist_mode
        self._restore_token = restore_token
        self._clipboard = clipboard
        self._content = b""
        """What set_clipboard last put up, served on every paste."""
        self._serving = False
        self._loop = None
        self._thread = None
        self._transfer_subscription = None
        """Whether this session asked the portal for clipboard access.

        Off by default: it widens what the one consent dialog grants, and
        a caller injecting input has no use for it. On GNOME it is the
        only clipboard path this package has at all -- Mutter implements
        no wlr-data-control, so wl-clipboard cannot serve it (see
        backends/clipboard.py)."""
        self.restore_token = None
        """The token to reuse next time, or None if the portal issued none.

        Populated from Start()'s reply. Only ever non-None when a
        persist_mode was requested and the portal honored it."""
        self._granted_devices = None
        """The device-type bitmask Start() said this session holds.

        None means "the portal did not say", which is both the
        pre-negotiation state and what an implementation too old to return
        `devices` leaves behind -- and, for an injected `session_handle`,
        the honest answer, since this backend never saw that session's
        consent. `capabilities` reads None as the requested set."""
        # An injected handle belongs to whoever injected it: `close()` ends
        # only a session this backend negotiated itself, so a caller (or a
        # test) sharing one session across backends does not have it closed
        # out from under them by the first of them to be torn down.
        self._owns_session = session_handle is None
        self._session_handle = session_handle or self._negotiate_session()

    # -- portal request/response plumbing ----------------------------------

    def _call(self, method, signature, args, interface=_INTERFACE):
        """Call one portal method, returning its raw GVariant reply.

        `interface` defaults to RemoteDesktop, which is all this backend
        spoke originally. The clipboard half addresses
        org.freedesktop.portal.Clipboard instead -- a different interface
        on the same object path, bound to the same session.
        """
        if self._session_handle is None:
            raise PyGUITestError(
                "the portal session is closed; construct another "
                "PortalBackend to inject input again"
            )
        return _portalrequest.call(
            (self._Gio, self._GLib),
            self._connection,
            interface,
            method,
            signature,
            args,
        )

    def _call_for_fd(self, method, signature, args):
        """Call a Clipboard method that answers with a fd, and return it.

        The `h` in a portal signature is an *index* into a UnixFDList
        delivered on a side channel, not a descriptor -- so this needs
        `call_with_unix_fd_list_sync` (which answers `(reply, fd_list)`)
        and an explicit reply type, exactly as ConnectToEIS does. Reading
        the int and treating it as a fd would address whatever this
        process happens to have open at that number.

        The fd that comes back is owned -- `g_unix_fd_list_get()` dups it
        -- so the caller closes it.
        """
        if self._session_handle is None:
            raise PyGUITestError(
                "the portal session is closed; construct another "
                "PortalBackend to use the clipboard again"
            )
        try:
            reply, fd_list = self._connection.call_with_unix_fd_list_sync(
                _BUS_NAME,
                _OBJECT_PATH,
                _CLIPBOARD_INTERFACE,
                method,
                self._GLib.Variant(signature, args),
                self._GLib.VariantType.new("(h)"),
                self._Gio.DBusCallFlags.NONE,
                -1,
                None,
                None,
            )
        except Exception as exc:
            raise BackendUnavailable(
                f"the portal call {_CLIPBOARD_INTERFACE}.{method} failed: {exc}"
            ) from exc
        (index,) = reply.unpack()
        # A reply can arrive with no descriptors attached at all -- seen on
        # GNOME for a `SelectionRead` the owner had nothing to answer with,
        # where `(h)` unpacked to a perfectly ordinary 0 and the side
        # channel was empty. Without this the next line reads `.get` off
        # None and the caller gets an AttributeError from inside a D-Bus
        # helper, which says nothing about clipboards.
        fd = -1 if fd_list is None else fd_list.get(index)
        if fd < 0:
            raise PyGUITestError(
                f"the portal answered {method} with no file descriptor; "
                "the selection's owner offered nothing for this request. "
                "Often transient -- a selection changing hands answers "
                "this way while the hand-over is in flight, and the same "
                "call succeeds a moment later, so retry through "
                "Session.wait_until rather than treating it as final"
            )
        return fd

    def _request(self, method, signature, args):
        """Call a method that returns a Request handle, and await its reply.

        Every RemoteDesktop method that can show UI (CreateSession,
        SelectDevices, Start) works this way, and so does every method on
        every other portal interface -- so the plumbing, including the
        subscribe-before-calling race fix its docstring explains, lives in
        portalrequest.py and is shared with the Screenshot portal backend
        rather than written twice.
        """
        return _portalrequest.request(
            (self._Gio, self._GLib),
            self._connection,
            _INTERFACE,
            method,
            signature,
            args,
        )

    def _negotiate_session(self):
        """CreateSession, SelectDevices, Start -- the one-time consent flow.

        Start is what actually raises the dialog; nothing here can complete
        without a user present to answer it.
        """
        session_token = self._GLib.Variant("s", uuid.uuid4().hex)
        code, results = self._request(
            "CreateSession",
            "(a{sv})",
            ({"session_handle_token": session_token},),
        )
        if code != 0:
            raise PermissionRequired(
                Capability.KEY_EVENT, self.name, "CreateSession was not approved"
            )
        session_handle = results["session_handle"]
        try:
            return self._select_and_start(session_handle)
        except BaseException:
            # CreateSession has already created a session inside the portal,
            # and from here nothing else can close it: __init__ raises rather
            # than returning the object whose close() would, and the session
            # outlives the failure on the shared session-bus connection.
            # BaseException, not Exception: Start blocks on a user answering
            # the dialog, so Ctrl-C during that wait is a routine way out --
            # and it strands an approved session exactly as a decline does.
            _portalrequest.close_session(
                (self._Gio, self._GLib), self._connection, session_handle
            )
            raise

    def _select_and_start(self, session_handle):
        """Ask for devices and start the session, returning its handle.

        Split out of `_negotiate_session` only so the caller can wrap the
        whole of it in one `try`: every step here can fail, and each of
        those failures leaves the same session behind to be closed.
        """
        options = {"types": self._GLib.Variant("u", _DEVICE_KEYBOARD | _DEVICE_POINTER)}
        if self._persist_mode != PERSIST_NONE:
            options["persist_mode"] = self._GLib.Variant("u", self._persist_mode)
        if self._restore_token is not None:
            options["restore_token"] = self._GLib.Variant("s", self._restore_token)
        code, _results = self._request(
            "SelectDevices",
            "(oa{sv})",
            (session_handle, options),
        )
        if code != 0:
            raise PermissionRequired(
                Capability.KEY_EVENT, self.name, "SelectDevices was not approved"
            )

        # Before Start, and the ordering is the whole constraint: the
        # portal binds clipboard access to the session at Start time, so
        # requesting it afterwards is ignored -- the session comes up
        # without access and every Selection* call then fails against a
        # session that was never granted any. Not a Request/Response
        # method either (no out-arguments, answers immediately), so this
        # is a plain call. It goes through _portalrequest directly rather
        # than self._call, whose closed-session guard reads
        # self._session_handle -- not assigned until this method returns.
        if self._clipboard:
            _portalrequest.call(
                (self._Gio, self._GLib),
                self._connection,
                _CLIPBOARD_INTERFACE,
                "RequestClipboard",
                "(oa{sv})",
                (session_handle, {}),
            )

        code, results = self._request("Start", "(osa{sv})", (session_handle, "", {}))
        if code != 0:
            raise PermissionRequired(
                Capability.KEY_EVENT,
                self.name,
                "the user declined the remote-control consent dialog",
            )
        # Save this in place of the token that was presented: the portal may
        # answer with a different one, and a caller that keeps reusing the
        # original would eventually present a stale token and be prompted
        # again. (On GNOME the same token comes back each restore -- one
        # portal's behavior, not a guarantee.) Absent whenever no
        # persist_mode was asked for.
        self.restore_token = results.get("restore_token")
        # What the portal actually *granted*, which need not be what was
        # asked for. `SelectDevices` requests KEYBOARD|POINTER and the
        # answer may be a subset -- the RemoteDesktop spec has Start return
        # the device types the session really holds -- so until this was
        # read, a session granted only a keyboard still declared
        # POINTER_BUTTON and POINTER_SCROLL, and a pointer call against it
        # would fail at the portal with the capability saying it should
        # work. That is the shape `scripts/capability-audit.py` exists to
        # find, and the one X11's silently-no-op window operations were.
        #
        # None rather than zero when the field is absent: an implementation
        # that predates it has said nothing, and reading silence as
        # "granted nothing" would withhold input from a session that works.
        # `capabilities` keeps the requested set in that case and says so.
        # The field is not hypothetical: measured on xdg-desktop-portal
        # 1.21.1 under GNOME (Ubuntu 26.10), Start answered
        # `{'devices': 3}` -- keyboard and pointer both granted -- so this
        # branch is the one a current desktop takes, and the fallback is
        # for the older ones. See docs/validation.md.
        granted = results.get("devices")
        self._granted_devices = None if granted is None else int(granted)
        return session_handle

    @property
    def capabilities(self):
        """Keyboard and pointer button/scroll; no POINTER_MOVE (see above).

        Each half is declared only if the portal's Start response said it
        was *granted*: `SelectDevices` asks for keyboard and pointer
        together, and a user may approve one of them, so the keyboard
        capabilities come from the KEYBOARD bit and the pointer ones from
        the POINTER bit rather than from the request. A portal that returns
        no `devices` field at all has told us nothing, and that case keeps
        the full requested set -- the alternative, withholding input from a
        session that works, is the worse error.

        CLIPBOARD only when `clipboard=True` was asked for at
        construction: the portal grants it at Start, so a session that
        did not request it cannot acquire it later, and declaring the
        capability regardless would promise what this session was never
        granted.
        """
        granted = self._granted_devices
        provided = set()
        if granted is None or granted & _DEVICE_KEYBOARD:
            provided |= {Capability.KEY_EVENT, Capability.TEXT_ENTRY}
        if granted is None or granted & _DEVICE_POINTER:
            provided |= {Capability.POINTER_BUTTON, Capability.POINTER_SCROLL}
        if self._clipboard:
            provided.add(Capability.CLIPBOARD)
        return CapabilitySet(provided)

    def close(self):
        """End the portal session this backend negotiated.

        The session lives in xdg-desktop-portal, not here, and outlives
        this object: without `Session.Close()` it stays a standing input
        grant until the D-Bus connection that created it drops -- and that
        connection is GLib's shared session-bus singleton, which does not
        drop when a backend is discarded. A process that builds backends
        repeatedly (a test suite, a long-running driver) would otherwise
        leave one live session behind per backend.

        Idempotent, and a no-op for a session that was injected rather than
        negotiated here: that one belongs to whoever passed it in. After
        this, injection raises rather than being sent to a dead session.
        """
        # Before the session: the service thread answers pastes *on* it,
        # and a transfer racing the Close would address a dead session.
        # Unconditional, unlike the session teardown below -- the thread
        # is this object's own either way, injected session or not.
        self._stop_serving()
        if self._session_handle is None or not self._owns_session:
            return
        handle, self._session_handle = self._session_handle, None
        _portalrequest.close_session((self._Gio, self._GLib), self._connection, handle)

    # -- pointer -----------------------------------------------------------

    def _notify_button(self, button, state):
        """Notify the portal of a pointer button press or release."""
        try:
            code = _BUTTONS[button]
        except KeyError:
            raise ValueError(f"unsupported button {button!r}") from None
        self._call(
            "NotifyPointerButton",
            "(oa{sv}iu)",
            (self._session_handle, {}, code, state),
        )

    def press_button(self, button):
        """Press a mouse button. 1 is left, 2 middle, 3 right."""
        self.require(Capability.POINTER_BUTTON)
        self._notify_button(button, _PRESSED)

    def release_button(self, button):
        """Release a mouse button."""
        self.require(Capability.POINTER_BUTTON)
        self._notify_button(button, _RELEASED)

    def scroll(self, dx=0, dy=0):
        """Scroll by whole detents; `dy` positive is up. See GUIBackend.

        The vertical negation is the portal following wl_pointer, where a
        positive axis value scrolls *down*. This package settled on X11's
        reading instead, so it is flipped here rather than left for every
        caller to remember per backend. Horizontal agrees already:
        positive is right in both.
        """
        self.require(Capability.POINTER_SCROLL)
        if dy:
            self._call(
                "NotifyPointerAxisDiscrete",
                "(oa{sv}ui)",
                (self._session_handle, {}, 0, -int(dy)),
            )
        if dx:
            self._call(
                "NotifyPointerAxisDiscrete",
                "(oa{sv}ui)",
                (self._session_handle, {}, 1, int(dx)),
            )

    # -- clipboard ---------------------------------------------------------

    def _no_primary(self, primary):
        """Refuse PRIMARY, which this interface does not have.

        The portal's Clipboard interface addresses one selection -- the
        clipboard proper. There is no PRIMARY in it at all, so a
        `primary=True` served quietly from the clipboard would answer a
        different question than the one asked, and the two selections are
        independent by design. Every other clipboard backend here really
        does offer both (see backends/clipboard.py), so the honest answer
        is a typed refusal rather than a silent substitution.
        """
        if primary:
            raise CapabilityUnsupported(
                Capability.CLIPBOARD,
                self.name,
                "the Clipboard portal has no PRIMARY selection; it "
                "addresses the clipboard proper only",
            )

    def get_clipboard(self, primary=False):
        """The clipboard's current text, read through the portal.

        `SelectionRead` hands back a pipe the portal writes the current
        owner's content into; `_drain` reads it to EOF and this decodes
        it.

        Several types are tried in turn (see _CLIPBOARD_READ_MIMES),
        though on GNOME the first one answers; the rest are defensive.

        Raises rather than returning "" when nothing can be read, matching
        `ToolClipboardBackend`, where the underlying tool exits non-zero
        for the same situation. Note that a selection *changing hands* can
        produce that failure transiently -- see `_call_for_fd` -- so a
        caller reading straight after another process wrote should retry
        rather than conclude the clipboard is empty.

        `BackendUnavailable` is re-raised rather than counted as a refusal.
        It is a `PyGUITestError`, so the per-type handler below used to
        absorb it: a Clipboard interface that is not there, or a D-Bus call
        that failed outright, was recorded as "this MIME type was refused",
        every remaining type was tried against the same dead interface, and
        the caller got a generic "could not be read as text" naming four
        types. That is the one failure here that is not about the clipboard's
        *content*, and the typed error exists so a caller can tell the two
        apart -- `can_capture`'s portal fallback makes the same distinction
        for the same reason.
        """
        self.require(Capability.CLIPBOARD)
        self._no_primary(primary)
        refusals = []
        for mime in _CLIPBOARD_READ_MIMES:
            try:
                fd = self._call_for_fd(
                    "SelectionRead", "(os)", (self._session_handle, mime)
                )
            except BackendUnavailable:
                raise
            except PyGUITestError as exc:
                refusals.append(f"{mime} ({exc})")
                continue
            except Exception as exc:  # noqa: BLE001 -- see below
                # A GLib.GError for an unoffered type is one plausible
                # answer among several, and which one a given portal
                # implementation gives is not specified anywhere. Trying
                # the next type is right for all of them; the reasons are
                # kept and reported together if every type fails.
                refusals.append(f"{mime} ({type(exc).__name__}: {exc})")
                continue
            return _drain(fd).decode("utf-8", errors="replace")
        raise PyGUITestError(
            "the clipboard could not be read as text. Tried " + "; ".join(refusals)
        )

    def set_clipboard(self, text, primary=False):
        """Put `text` on the clipboard, and keep serving it.

        This is the half with a lifetime. `SetSelection` only declares
        *ownership*: no content travels with it, and the portal comes back
        later -- once per paste -- with a `SelectionTransfer` signal naming
        a MIME type and a serial. Answering means `SelectionWrite` for a
        pipe, the bytes, then `SelectionWriteDone`. Miss those and the
        clipboard reads as empty to everything on the desktop.

        So something has to be listening for as long as this process owns
        the selection, which is exactly the problem `wl-copy` and `xclip`
        solve by forking a daemon on write (see backends/clipboard.py's
        module docstring, which found that the hard way). This backend
        cannot fork -- the session belongs to this process -- so it runs a
        GLib main loop on a daemon thread instead, started on the first
        `set_clipboard` and living until `close()`.

        The practical consequence, stated as precisely as the measurement
        supports: what dies with the session is the ability to serve *new*
        transfers. Once `close()` has run, nothing here can answer another
        paste. Whether a given application still shows the old value
        depends on whether something between us and it kept a copy, and on
        GNOME something does -- measured 2026-09-04, `xclip` still pasted
        the content after `close()`, with no `SelectionTransfer` firing to
        produce it, so Mutter's XWayland selection bridge had cached the
        bytes on their way across. Nothing was asked of this process.

        So do not rely on either behavior. Treat a clipboard set through
        this backend as lasting no longer than the session, and treat what
        an XWayland client sees afterwards as an accident of caching. The
        CLI backends are different in kind, not degree: they fork a daemon
        that genuinely keeps serving after the process exits.
        """
        self.require(Capability.CLIPBOARD)
        self._no_primary(primary)
        self._content = text.encode("utf-8")
        self._start_serving()
        self._call(
            "SetSelection",
            "(oa{sv})",
            (
                self._session_handle,
                {"mime_types": self._GLib.Variant("as", [_CLIPBOARD_MIME])},
            ),
            interface=_CLIPBOARD_INTERFACE,
        )

    def _start_serving(self):
        """Subscribe to SelectionTransfer and pump a loop for it, once.

        The thread is a daemon and the loop is its own MainContext rather
        than the default one: a caller may be running a main loop of their
        own on the main thread (a GTK application driving this in-process
        is not far-fetched), and stealing the default context would
        deliver their signals here instead.
        """
        if self._serving:
            return
        self._serving = True
        context = self._GLib.MainContext.new()
        context.push_thread_default()
        try:
            self._transfer_subscription = self._connection.signal_subscribe(
                _BUS_NAME,
                _CLIPBOARD_INTERFACE,
                "SelectionTransfer",
                _OBJECT_PATH,
                None,
                self._Gio.DBusSignalFlags.NONE,
                self._on_transfer,
                None,
            )
        finally:
            context.pop_thread_default()
        self._loop = self._GLib.MainLoop.new(context, False)
        self._thread = threading.Thread(
            target=self._serve,
            args=(self._loop,),
            name="pyguitest-clipboard",
            daemon=True,
        )
        self._thread.start()

    def _serve(self, loop):
        """Run the clipboard loop on its own context, on its own thread.

        Takes the loop as an argument rather than reading `self._loop`:
        `_stop_serving` clears that attribute, and a thread still winding
        down would otherwise read None off it and raise on the way out.
        """
        context = loop.get_context()
        context.push_thread_default()
        try:
            loop.run()
        finally:
            context.pop_thread_default()

    def _on_transfer(self, _conn, _sender, _path, _iface, _signal, params, *_args):
        """Answer one paste request with the content we last were given.

        Deliberately total: this runs on the service thread, where an
        exception would kill the loop and silently stop the clipboard
        working for the rest of the session, with nothing to report it to.
        A failed transfer is reported to the portal instead --
        `SelectionWriteDone(success=False)` is what the interface documents
        for a request that cannot be handled.
        """
        try:
            session_handle, _mime_type, serial = params.unpack()
        except Exception:  # noqa: BLE001 -- see above
            return
        if session_handle != self._session_handle:
            return  # another session's paste, on a shared connection
        success = False
        try:
            fd = self._call_for_fd(
                "SelectionWrite", "(ou)", (self._session_handle, serial)
            )
            # Not a plain write: the descriptor can be non-blocking, which
            # made every payload past the pipe buffer fail here. See _fill.
            _fill(fd, self._content)
            success = True
        except Exception:  # noqa: BLE001 -- see above
            success = False
        with contextlib.suppress(Exception):  # see above
            self._call(
                "SelectionWriteDone",
                "(oub)",
                (self._session_handle, serial, success),
                interface=_CLIPBOARD_INTERFACE,
            )

    def _quit_in_context(self, loop):
        """Ask `loop` to stop from inside the context it runs on.

        Not a bare `loop.quit()` from this thread, which is what this
        replaced and what leaks: `g_main_loop_run` sets the loop's
        `is_running` flag itself, so a quit that lands in the window
        between the service thread being started and that flag being set
        is cleared and then set again under it -- the quit is simply gone.
        `close()` runs on whichever thread the caller is on, and the
        window is exactly as long as it takes a fresh thread to get from
        `start()` to `run()`, so the two race on every teardown that
        follows a `set_clipboard` closely enough. When the quit is lost
        the join below expires and the daemon thread and its MainContext
        stay for the life of the process -- one pair per backend built.

        Invoking the quit *into* the loop's own context queues it
        instead. GLib dispatches it on that context as soon as something
        is running one, so an early quit waits for the loop rather than
        arriving before it can be heard, and a loop already running gets
        woken for it.
        """
        context = loop.get_context()

        def quit_once():
            loop.quit()
            return False  # one-shot; GLib drops the source when this is False

        context.invoke_full(self._GLib.PRIORITY_DEFAULT, quit_once)

    def _stop_serving(self):
        """Tear the clipboard service down. Idempotent, and never raises."""
        if self._transfer_subscription is not None:
            with contextlib.suppress(Exception):
                self._connection.signal_unsubscribe(self._transfer_subscription)
            self._transfer_subscription = None
        if self._loop is not None:
            with contextlib.suppress(Exception):
                self._quit_in_context(self._loop)
            self._loop = None
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        self._serving = False

    # -- keyboard ----------------------------------------------------------

    def _notify_keysym(self, keysym, state):
        """Notify the portal of a keysym press or release."""
        self._call(
            "NotifyKeyboardKeysym",
            "(oa{sv}iu)",
            (self._session_handle, {}, keysym, state),
        )

    def press_key(self, key):
        """Press a key by name."""
        self.require(Capability.KEY_EVENT)
        self._notify_keysym(_keysym_for_name(key), _PRESSED)

    def release_key(self, key):
        """Release a key by name."""
        self.require(Capability.KEY_EVENT)
        self._notify_keysym(_keysym_for_name(key), _RELEASED)

    def type_text(self, text, delay=0.0, allow_keymap_unsafe=True):
        """Type `text`, pausing `delay` seconds between characters.

        Sends each character's own keysym directly -- unlike every other
        keyboard-capable backend, no explicit shift press is needed here:
        resolving an abstract keysym into whatever physical key and modifier
        state produces it is the compositor's job for a keysym-based
        virtual device, which is the entire reason this is the one backend
        that does not need `resolve_char_key`'s (name, needs_shift) split.
        `allow_keymap_unsafe` is accepted for signature compatibility with
        every other backend's type_text, but this path is keymap-*safe* by
        construction, so there is nothing for it to refuse.
        """
        self.require(Capability.TEXT_ENTRY)
        for char in text:
            try:
                keysym = _keysym_for_name(char)
            except ValueError as exc:
                raise PyGUITestError(f"cannot type character {char!r}: {exc}") from exc
            self._notify_keysym(keysym, _PRESSED)
            self._notify_keysym(keysym, _RELEASED)
            if delay:
                time.sleep(delay)
