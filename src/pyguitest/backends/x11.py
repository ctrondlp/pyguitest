"""The X11 backend, over python-xlib.

Not a legacy path. It is the surest route to the FreeBSD and Solaris support
X11::GUITest has today -- python-xlib speaks the wire protocol in pure Python,
so it assumes no kernel -- and it is the only backend that can serve the
tier-6 capabilities at all.

It is not the *sole* route off Linux, though, and the README no longer claims
it is: /dev/uinput and libei are kernel interfaces, but compositor IPC is a
unix socket and JSON, and sway, grim and wtype are all in FreeBSD ports. A
wlroots session there would get window IPC, capture and keymap-safe typing
without this backend. Nothing in the package gates on the platform -- every
mechanism is probed -- and nothing off Linux is tested either, so treat all
of it as reasoned rather than demonstrated.

The tier-6 point is the reason the tier scale is documented as a *Wayland*
ceiling rather than an absolute one. Reading the global pointer position or the
keyboard state is impossible for an ordinary Wayland client on any compositor,
but under X11 it is a single round trip. Same API, larger capability set --
which is exactly what the negotiation surface exists to express.

This backend serves all five tier-6 capabilities, including
WINDOW_CURSOR_QUERY: python-xlib does bind XTestCompareCursorWithWindow, as
`window.xtest_compare_cursor`. Every one of the 50 X11::GUITest exports
therefore has a path here.

It is also the only backend that captures a *window* rather than a
rectangle of the screen. GetImage takes any drawable, so pointing it at the
window itself asks the server for that window's own pixels instead of
whatever happens to be stacked on top of them at those coordinates -- which
is what cropping a full-screen shot down to a window's geometry actually
gets you everywhere else.
"""

import contextlib
import struct
import time
from typing import ClassVar, Literal

from .. import png as _png
from ..capabilities import Capability, CapabilitySet
from ..errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PyGUITestError,
    WindowNotFound,
)
from .base import (
    GUIBackend,
    Screen,
    Window,
    capture_path,
    check_region,
    fit_region,
    rect_contains,
)

__all__ = ["X11Backend", "available"]

# Control characters with no printable keysym name that string_to_keysym can
# find on its own; typed here as their proper X11 keysym name.
_CONTROL_KEYSYMS = {
    "\n": "Return",
    "\r": "Return",
    "\t": "Tab",
    "\b": "BackSpace",
    "\x1b": "Escape",
}


_KEYSYM_GROUPS = (
    "xkb",
    "xf86",
    "latin2",
    "latin3",
    "latin4",
    "cyrillic",
    "greek",
    "hebrew",
    "arabic",
    "thai",
    "katakana",
    "korean",
    "technical",
    "publishing",
    "special",
    "apl",
)
"""Keysym groups to load, beyond the two python-xlib loads for itself.

`load_keysym_group` is what puts a family's names where `string_to_keysym`
can find them, and python-xlib auto-loads only 'miscellany' and 'latin1'.
So every name outside those answered NoSymbol -- which is a refusal
`press_key` reports honestly, but a refusal for a key the server has.

Measured on a live X11 session switched to `ru`: the recorder names that
layout's keys correctly now (`Cyrillic_ef` rather than the hex `0x6c6` it
used to fall back to), and a chord over one generates
`gui.send_keys('^({Cyrillic_ef})')` -- which this side then could not
resolve, so the fix only moved the failure until this list grew to match.
The two halves have to agree, which is why the group list here mirrors
`pyguitest_recorder.backends.x11._keysym_names`. `xf86` is in it for the
same reason and was the longest-standing case: that recorder names a media
key `XF86_AudioMute` and its docstring says `press_key` can resolve it,
which was never true on this side -- `string_to_keysym("XF86_AudioMute")`
answered NoSymbol here until this list existed.

Only the name lookup is affected. Typing text never needed this: a
character goes through `resolve_char_key`/`type_text`, and a layout's
*characters* were always reachable.
"""


def _xlib():
    """Import python-xlib, or return None.

    Also loads extra keysym groups into `Xlib.XK`, which the module does
    not do on its own: it auto-loads only 'miscellany' and 'latin1' at
    import time, and ISO_Level3_Shift -- the AltGr key most layouts use for
    keyboard group 2 -- lives in 'xkb'. Confirmed live, on python-xlib
    0.33: without this, `XK.string_to_keysym("ISO_Level3_Shift")` returns
    NoSymbol, which silently broke two things at once -- `MODIFIER_KEYS
    ["&"]` for `send_keys()`'s explicit AltGr syntax, and this backend's own
    `_group_switch_keycode()` -- neither of which had ever actually reached
    a real server. A load failure is swallowed rather than raised: both of
    those callers already treat an unresolvable keysym name as "this
    server or library has no such key", not as a hard error, and calling
    it again costs nothing worth guarding against -- it only re-copies
    names into a module dict.
    """
    try:
        from Xlib import XK, X, display
        from Xlib.ext import xtest
        from Xlib.protocol import event
    except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
        return None
    for group in _KEYSYM_GROUPS:
        with contextlib.suppress(Exception):
            XK.load_keysym_group(group)
    return X, XK, display, xtest, event


def _randr():
    """Import python-xlib's RandR extension, or return None.

    Loaded apart from `_xlib()` so that a python-xlib without it costs this
    backend its monitor enumeration and nothing else: every other thing the
    library does here is unaffected, and `screens()` has an answer either
    way. `get_monitors` is RandR 1.5 and arrived in python-xlib 0.28.
    """
    try:
        from Xlib.ext import randr
    except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
        return None
    return randr


def available():
    """Whether the library this backend needs is importable."""
    return _xlib() is not None


_GROUP_PIN_SECONDS = 0.05
"""How long one keyboard-group reading may be reused within a call.

The pin exists because reading the group per character doubled the
cost of typing -- measured on FreeBSD 15.1, 220 characters in 50.6 ms
with no read against 100.3 ms with one each, since the group read is a
server round trip (186 us when it was an `XkbGetState`; a core
`XQueryPointer` now, see `_read_active_group`) where a whole character
costs about 230 us. Pinning for the *whole* call is the other extreme: a
zero-delay string still spans many round trips, so a layout switched
in the middle of a long one left the rest resolved under the group
that was active when the call began -- the silently wrong character
the group read exists to prevent, in a narrower window.

So the reading is reused for a bounded *time* rather than for a
whole call. At the measured per-character cost this covers about two
hundred characters per read, which is under one percent of overhead,
and it bounds how stale the group can be to this many seconds rather
than to the length of the string. 50 ms is also below the floor of a
person switching layout and resuming typing.

What it cannot do is make the read and the injection atomic -- two
separate requests to the server, with no way to bracket them -- so a
switch landing between those two is a residual, not a bug this
constant fixes. It narrows the exposure; nothing available closes it.
"""

_GROUP_STATE_SHIFT = 13
_GROUP_STATE_MASK = 0b11
"""Where the active keyboard group lives in a core keyboard/button state.

XKB reuses bits 13-14 of the 16-bit core state for the group index
(`XkbGroupForCoreState(s)` is `(s >> 13) & 3`), and `XQueryPointer` reports
that state in its `mask` field. So the active group is readable with a core
request and no XKB one -- which is the whole point: see `_read_active_group`
for why issuing `XkbUseExtension` here would break the keymap refresh."""

_XKB_USE_CORE_KBD = 0x0100
"""XkbUseCoreKbd: the device spec meaning "the core keyboard"."""

_MAPPING_POINTER = 2
"""`MappingNotify.request` for a pointer-button remap (vs 0 modifier, 1
keyboard). The protocol integer rather than `X.MappingPointer` so the keymap
drain does not depend on that attribute existing; see `_refresh_keymap`."""


def _xkb_map_requests():
    """`XkbUseExtension` and `XkbGetMap`, declared against `Xlib.protocol.rq`.

    python-xlib 0.33 ships no XKB extension module, so the two requests the
    per-key group widths need are declared here, the same way the shipped
    extensions are written. Field layouts are byte-for-byte from
    `XKBproto.h`'s `xkbGetMapReq` (28 bytes) and `xkbGetMapReply` (40-byte
    header); the variable sections after the header come back raw through
    `rq.Binary` and are taken apart by `_parse_xkb_map_widths`, because their
    shape depends on per-entry counts no `rq.Struct` can express.

    Built lazily and cached by the caller rather than at import, because
    `rq.Struct` construction needs Xlib imported and this module is
    importable on a machine with no python-xlib at all.
    """
    xlib = _xlib()
    if xlib is None:
        return None
    try:
        from Xlib.protocol import rq
    except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
        return None

    class UseExtension(rq.ReplyRequest):
        _request = rq.Struct(
            rq.Card8("opcode"),
            rq.Opcode(0),
            rq.RequestLength(),
            rq.Card16("wanted_major"),
            rq.Card16("wanted_minor"),
        )
        _reply = rq.Struct(
            rq.ReplyCode(),
            rq.Card8("supported"),
            rq.Card16("sequence_number"),
            rq.ReplyLength(),
            rq.Card16("server_major"),
            rq.Card16("server_minor"),
            rq.Pad(20),
        )

    class GetMap(rq.ReplyRequest):
        _request = rq.Struct(
            rq.Card8("opcode"),
            rq.Opcode(8),
            rq.RequestLength(),
            rq.Card16("device_spec"),
            rq.Card16("full"),
            rq.Card16("partial"),
            rq.Card8("first_type"),
            rq.Card8("n_types"),
            rq.Card8("first_key_sym"),
            rq.Card8("n_key_syms"),
            rq.Card8("first_key_act"),
            rq.Card8("n_key_acts"),
            rq.Card8("first_key_behavior"),
            rq.Card8("n_key_behaviors"),
            rq.Card16("virtual_mods"),
            rq.Card8("first_key_explicit"),
            rq.Card8("n_key_explicit"),
            rq.Card8("first_mod_map_key"),
            rq.Card8("n_mod_map_keys"),
            rq.Card8("first_vmod_map_key"),
            rq.Card8("n_vmod_map_keys"),
            rq.Pad(2),
        )
        _reply = rq.Struct(
            rq.ReplyCode(),
            rq.Card8("device_id"),
            rq.Card16("sequence_number"),
            rq.ReplyLength(),
            rq.Pad(2),
            rq.Card8("min_key_code"),
            rq.Card8("max_key_code"),
            rq.Card16("present"),
            rq.Card8("first_type"),
            rq.Card8("n_types"),
            rq.Card8("total_types"),
            rq.Card8("first_key_sym"),
            rq.Card16("total_syms"),
            rq.Card8("n_key_syms"),
            rq.Card8("first_key_act"),
            rq.Card16("total_acts"),
            rq.Card8("n_key_acts"),
            rq.Card8("first_key_behavior"),
            rq.Card8("n_key_behaviors"),
            rq.Card8("total_key_behaviors"),
            rq.Card8("first_key_explicit"),
            rq.Card8("n_key_explicit"),
            rq.Card8("total_key_explicit"),
            rq.Card8("first_mod_map_key"),
            rq.Card8("n_mod_map_keys"),
            rq.Card8("total_mod_map_keys"),
            rq.Card8("first_vmod_map_key"),
            rq.Card8("n_vmod_map_keys"),
            rq.Card8("total_vmod_map_keys"),
            rq.Pad(1),
            rq.Card16("virtual_mods"),
            rq.Binary("data"),
        )

    return UseExtension, GetMap


def _parse_xkb_map_widths(data, n_types, first_key_sym, n_key_syms):
    """`{(keycode, group): levels}` out of an XkbGetMap reply's raw sections.

    `data` is the bytes after the 40-byte reply header, for a request whose
    `full` mask asked for exactly key types and key syms -- so the sections
    arrive in mask-bit order: the types, then the sym maps. Per
    `XKBproto.h`: a type is an 8-byte `xkbKeyTypeWireDesc` (its `numLevels`
    is the width this whole exercise is for) followed by `nMapEntries`
    8-byte map entries and, when `preserve` is set, `nMapEntries` 4-byte
    mods descriptors; a sym map is an 8-byte `xkbSymMapWireDesc` -- the four
    per-group key-type indices, the group count in `groupInfo`'s low nibble
    -- followed by `nSyms` 4-byte keysyms, which are skipped: the widths are
    the point, the flattened syms are already read elsewhere.

    A key's group width is the `numLevels` of the type its `ktIndex[group]`
    names. Validated against libxkbcommon's `group_level_counts` on Fedora
    45 and GhostBSD 26.1 across `us`, `us(intl)`, `us,de` and `us,ru`: every
    entry both produce agrees, the parse consumes the sections to the exact
    byte, and the one difference is a sym-less key the server defines and
    the RMLVO compile omits -- the server being *more* complete, which is
    the reason to ask it first.

    Native byte order throughout: python-xlib always connects in the
    client's own order, so the raw sections arrive in it too.
    """
    offset = 0
    type_levels = []
    for _ in range(n_types):
        (_mask, _real, _virtual, num_levels, n_map, preserve, _pad) = (
            struct.unpack_from("=BBHBBBB", data, offset)
        )
        offset += 8 + n_map * 8 + (n_map * 4 if preserve else 0)
        type_levels.append(num_levels)
    widths = {}
    for i in range(n_key_syms):
        kt0, kt1, kt2, kt3, group_info, _width, n_syms = struct.unpack_from(
            "=BBBBBBH", data, offset
        )
        offset += 8 + n_syms * 4
        keycode = first_key_sym + i
        for group, kt_index in enumerate((kt0, kt1, kt2, kt3)[: group_info & 0x0F]):
            if kt_index < len(type_levels):
                widths[(keycode, group)] = type_levels[kt_index]
    return widths


# The operations carried out by a window manager rather than by the X server,
# sent as EWMH client messages to the root: `_NET_MOVERESIZE_WINDOW` for the
# first two, `_NET_WM_STATE` for the third, `_NET_CLOSE_WINDOW` for the last.
# With no manager running, the message goes nowhere and nothing errors -- see
# `_moveresize`, which measured exactly that on a bare Xvfb -- so these are
# withheld rather than claimed and silently ignored.
#
# Deliberately NOT here: activate, lower, minimize and title-set, which this
# backend performs with direct X requests (`configure`, `set_input_focus`,
# `unmap`/`map`, `set_wm_name`) and which therefore work with no manager at
# all. Withholding those too would be the opposite error.
_NEEDS_WINDOW_MANAGER = frozenset(
    {
        Capability.WINDOW_PLACEMENT,
        Capability.WINDOW_RESIZE,
        Capability.WINDOW_MAXIMIZE,
        Capability.WINDOW_CLOSE,
    }
)

# And the message each of those four is actually carried out by, which the
# manager has to *advertise* for the claim to be true. "Is there a manager"
# and "does that manager honor this message" are different questions, and on
# a Wayland session's Xwayland they get different answers: measured live,
# COSMIC's `Smithay X WM` and niri's `xwayland-satellite` both own
# `_NET_SUPPORTING_WM_CHECK` -- so the handshake below passes -- while
# `_NET_SUPPORTED` lists neither `_NET_MOVERESIZE_WINDOW` nor
# `_NET_CLOSE_WINDOW`. A move there returned success and moved nothing, with
# the window plainly on screen; a raw `configure` was ignored too, so it is
# the session's answer rather than a message-format mistake. Mutter/Muffin on
# a real X11 session advertises all three among its 84 hints.
#
# EWMH requires a compliant manager to list every hint it supports here, so
# reading it is the spec's own answer rather than a heuristic.
_MOVERESIZE_MESSAGE = "_NET_MOVERESIZE_WINDOW"
"""What WINDOW_PLACEMENT and WINDOW_RESIZE are both carried out by."""

_MAXIMIZE_MESSAGES = (
    "_NET_WM_STATE",
    "_NET_WM_STATE_MAXIMIZED_VERT",
    "_NET_WM_STATE_MAXIMIZED_HORZ",
)
"""WINDOW_MAXIMIZE's, all three: the mechanism and the two states it sets.

`_NET_WM_STATE` alone says the manager has a state mechanism, not that
maximize is among its states -- and that is the distinction both Xwayland
shims measured here land on, each advertising the first while being asked for
the other two."""

_CLOSE_MESSAGE = "_NET_CLOSE_WINDOW"
"""WINDOW_CLOSE's."""

_ACTIVATE_MESSAGE = "_NET_ACTIVE_WINDOW"
"""What `minimize_window`'s *restore* direction is carried out by.

Not a whole capability's worth, which is why it is not in
`_NEEDS_WINDOW_MANAGER` beside the four above: the iconify direction is
ICCCM's `WM_CHANGE_STATE`, which needs no EWMH hint and works on any
manager, so withholding WINDOW_MINIMIZE outright would withdraw a working
operation. `minimize_window` checks this one itself and refuses by name,
for the restore alone. Measured advertised by both managers this was
validated against: Muffin lists it among its 84 hints and metacity among
its 76."""

_HIDDEN_STATE = "_NET_WM_STATE_HIDDEN"
"""EWMH's "this window is not visible to the user". See `_hidden`."""

_CHANGE_STATE_MESSAGE = "WM_CHANGE_STATE"
"""What `minimize_window`'s *iconify* direction is carried out by.

ICCCM 4.1.4 rather than EWMH, so `_NET_SUPPORTED` says nothing about it and
`_advertises` cannot be asked: every manager that implements ICCCM at all
implements this, which is the same assumption `windows()` makes of
`WM_STATE`. Named here next to the EWMH messages so the pair
`minimize_window` sends read alike, not because it can be gated."""


class X11Backend(GUIBackend):
    """Window control and input over the X protocol."""

    name = "x11"

    def __init__(self, environment=None, display_name=None):
        """Open the X display and confirm the XTEST extension is present."""
        modules = _xlib()
        if modules is None:
            raise BackendUnavailable(
                "python-xlib is not installed; pip install 'pyguitest[x11]'"
            )
        self._X, self._XK, self._display_mod, self._xtest, self._xevent = modules
        self.environment = environment
        self._cursor_font = None
        self._cursors = {}
        # `_advertises`' two caches. The atom numbers are fixed for the life
        # of this connection; the advertised set is re-read on a timer, and
        # a screen missing from `_advertised_at` is "never read" -- distinct
        # from an `_advertised[screen]` of None, which is that screen's
        # manager having no readable `_NET_SUPPORTED` at all.
        #
        # Keyed by screen number, because the property is a per-screen one:
        # separate X screens have separate managers advertising separately,
        # and a single slot handed screen 1's question screen 0's answer.
        self._wm_atoms: dict[str, int] | None = None
        self._advertised: dict[int, set[int] | None] = {}
        self._advertised_at: dict[int, float] = {}
        # `_has_xkb`'s cache: an extension cannot appear on an open
        # connection, so this is asked once. None is "not asked yet".
        self._xkb_present: bool | None = None
        # Set by `_pin_group` for one public call; None means "read it fresh".
        self._pinned_group: tuple[int, float] | None = None
        # `_level_counts`' cache. `_keymap_generation` is bumped by
        # `_refresh_keymap` each time it feeds the library a keyboard
        # `MappingNotify` -- the only event that changes the layout, and so
        # `_XKB_RULES_NAMES` -- and `_level_counts` re-reads that property and
        # recompiles only when the generation it last saw has moved. Between
        # layout switches it answers from `_level_counts_value` without a
        # single round trip, which is what keeps a width check off the
        # per-character path. The RMLVO key guards against a notify that did
        # not actually change the names.
        self._keymap_generation = 0
        self._level_counts_generation = -1
        self._level_counts_key: tuple | None = None
        self._level_counts_value: dict | None = None
        # `_atom`'s memo, for the names read per window inside a loop.
        self._atoms: dict[str, int] = {}
        self._held: dict[str, list[int]] = {}
        """The keycode each outstanding named press was actually sent to.

        Keyed by the name the caller used, holding a stack so a key pressed
        twice is released twice. Needed because `_keycode` answers the
        *current* keymap: once a `MappingNotify` can move a keysym to a
        different keycode mid-session, resolving the name again at release
        time can pick a keycode that was never pressed and leave the real
        one down -- a stuck Control on the user's own desktop, since
        `send_keys`' chords are press/release pairs through this backend.
        """
        try:
            self._display = self._display_mod.Display(display_name)
        except Exception as exc:
            raise BackendUnavailable(f"cannot open X display: {exc}") from exc
        if not self._display.query_extension("XTEST"):
            self._display.close()
            raise BackendUnavailable("the X server has no XTEST extension")
        # The name the primary connection actually resolved to, kept so
        # `_xkb_connection` opens its side connection to the *same server*.
        # Asked of the live connection rather than copied from the argument:
        # the argument is usually None ("use $DISPLAY"), and $DISPLAY can be
        # rewritten under a long-lived process -- a side connection resolved
        # later would then reach a different server, and widths read there
        # would authorize keys injected here. The argument stays as the
        # fallback for a display object that cannot say (a test stub).
        try:
            self._display_name = self._display.get_display_name()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            self._display_name = display_name
        # The XKB side connection: (display, major opcode, GetMap class)
        # once it has been opened and XkbUseExtension accepted, None before
        # the first use. The "tried and cannot" case is the separate flag so
        # a server without XKB is asked exactly once.
        self._xkb_connection_state: tuple | None = None
        self._xkb_connection_unavailable = False

    def close(self):
        """Close the X display connection, and the XKB side connection."""
        if self._xkb_connection_state is not None:
            side, _opcode, _get_map = self._xkb_connection_state
            with contextlib.suppress(Exception):
                side.close()
            self._xkb_connection_state = None
        self._display.close()

    @property
    def _is_xwayland(self):
        """Whether this X connection is XWayland inside a Wayland session.

        None (no environment given) is treated as a real X server, which
        is what a directly-constructed backend has historically assumed.
        """
        from ..session import SessionType

        return (
            self.environment is not None
            and self.environment.session_type is SessionType.XWAYLAND
        )

    def _screen_number_of(self, handle):
        """The X screen `handle` sits on, or the default screen's number.

        Separate X screens -- the `:0.1` of a `:0.0` -- each have their
        own root window, their own manager and their own `WM_S<n>`
        selection, and `windows()` lists across every one of them (see
        its `screen_count` loop). So "which screen" is a question about
        the window, not about the connection, and the default screen is
        only the right answer for a window that happens to be on it.

        The window's root comes from `query_tree`, which is one round
        trip and reads nothing the manager has to have set. Falls back to
        the default screen for a handle that cannot be read at all --
        destroyed, or from another backend's namespace -- rather than
        raising here: the callers below are deciding which *protocol* to
        use, and their own operation reports a window that has gone.
        """
        with contextlib.suppress(Exception):
            root = handle.query_tree().root
            for index in range(self._display.screen_count()):
                # python-xlib compares two resource objects on one display
                # by resource id (Xlib.xobject.resource.Resource.__eq__),
                # so this is an identity test on the window and not on the
                # wrapper the connection happened to hand back.
                if self._display.screen(index).root == root:
                    return index
        return self._display.get_default_screen()

    def _manages_screen(self, handle, screen=None):
        """Whether *any* window manager owns `handle`'s screen, EWMH or not.

        `_has_window_manager` answers the narrower question the four
        `_NEEDS_WINDOW_MANAGER` operations need: is there an **EWMH**
        manager, with both halves of its handshake intact. Iconifying
        needs the wider one. ICCCM's `WM_CHANGE_STATE` predates EWMH and
        a manager can implement it while publishing no
        `_NET_SUPPORTING_WM_CHECK` at all -- and for such a manager the
        bare `UnmapWindow` this used to fall back to is a *withdraw*,
        which is the very confusion `minimize_window` was rewritten to
        stop. ICCCM 2.8 has a manager acquire ownership of the
        `WM_S<screen>` selection, so that is what is asked here.

        Asked for the screen the *window* is on. `WM_S0` of the default
        screen was close enough for the one-screen desktop, and wrong for
        the arrangement this backend otherwise supports: a window on
        `:0.1` whose manager owns `WM_S1` answered "no manager" and took
        the `UnmapWindow` path -- the withdraw, on a managed window,
        which is the exact regression this check was added to prevent.

        **The EWMH shortcut is asked about the same screen**, which
        `_has_window_manager` cannot answer: that property reads the
        *default* root, so screen 0 having a manager made this answer
        "managed" for a window on screen 1 that had none. The iconify then
        went out as a `WM_CHANGE_STATE` client message to screen 1's root
        with nobody listening -- a silent no-op, the window left visible,
        and the direct `UnmapWindow` that would have minimized it skipped.
        The screen-aware half of this method was added in PR #91's second
        round and this gate kept the display-wide answer; the third round
        is this line.

        Live and uncached, like `_advertises`: a manager can be started
        or replaced under a long-lived session, and this answer decides
        which protocol a request is sent in rather than merely which
        capability is advertised.

        `screen` is the window's screen number when a caller has already
        resolved it -- `minimize_window` needs it for `_advertises` too,
        and `_screen_number_of` is a round trip.
        """
        if screen is None:
            screen = self._screen_number_of(handle)
        if self._manages_root(screen):
            return True
        with contextlib.suppress(Exception):
            selection = self._display.intern_atom(f"WM_S{screen}")
            return bool(self._display.get_selection_owner(selection))
        return False

    @property
    def _has_window_manager(self):
        """Whether an EWMH-compliant window manager runs on the default screen.

        `_NET_SUPPORTING_WM_CHECK` on the root is the spec's own answer to
        "is there a manager": a compliant one owns that property and points
        it at a window it keeps alive for exactly this question. Absent, the
        requests in `_NEEDS_WINDOW_MANAGER` have nobody to act on them.

        **Both halves of the handshake, not just the root.** EWMH has the
        manager set the same property on the window it points at, pointing at
        itself, precisely so a client can tell a live manager from a stale
        root property -- and a root property is exactly what a manager that
        died without tidying up leaves behind. Reading only the root would
        then report a manager that is gone, which puts the four operations
        back to succeeding while doing nothing: the failure this probe exists
        to prevent. So the referenced window is read too, and a reference that
        does not point back at itself -- or a window that no longer exists,
        which answers `BadWindow` -- is treated as no manager.

        Read live rather than cached at construction, for the reason
        macquartz's permission check is: a bare Xvfb that gets a manager
        started against it a second later is a different machine, and a set
        frozen at connect time would keep answering for the old one.

        A failure to read is treated as "no manager" rather than raised: this
        feeds a capability set that `supports()` is expected to answer from
        without ever throwing, and claiming the manager-dependent operations
        is the one answer that cannot be recovered from -- they fail silently.

        The default screen, because that is the scope a capability set has:
        `capabilities` is one answer for the connection and cannot be two.
        `_manages_screen` asks `_manages_root` about the screen the window
        is actually on, which is the question an individual request needs.
        """
        return self._manages_root()

    def _manages_root(self, screen=None):
        """Whether an EWMH manager owns `screen`'s root, handshake intact.

        `_has_window_manager`'s body, taken per screen. Separate X screens
        -- the `:0.1` of a `:0.0` -- each have their own root and their own
        manager, so the handshake is a question about a screen rather than
        about the connection, and reading the default root answered for the
        wrong one. `screen` of None is the default screen, which is what
        the capability set wants.
        """
        try:
            if screen is None:
                screen = self._display.get_default_screen()
            atom = self._display.intern_atom("_NET_SUPPORTING_WM_CHECK")
            root = self._display.screen(screen).root
            owner = root.get_full_property(atom, self._X.AnyPropertyType)
            if owner is None or not owner.value:
                return False
            # The window the root points at must name itself in the same
            # property. `create_resource_object` is how python-xlib turns the
            # bare id into something readable; a dead id raises here or
            # answers None, and both mean the manager is not there any more.
            handle = self._display.create_resource_object("window", owner.value[0])
            confirm = handle.get_full_property(atom, self._X.AnyPropertyType)
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return False
        if confirm is None or not confirm.value:
            return False
        return confirm.value[0] == owner.value[0]

    @property
    def capabilities(self):
        """Everything except elements, including all of tier 6.

        Minus screen capture under XWayland. That is the same trap
        `tools.py` already encodes as `x11_only`: an X connection exists
        and works, but it cannot see the Wayland session around it.
        Native Wayland surfaces are never composited into the X root
        window, so GetImage on the root cannot return the desktop --
        observed live on GNOME 50 as BadMatch, though the more dangerous
        outcome would have been success, since an empty X root is a
        perfectly valid image of entirely the wrong thing.

        WINDOW_CAPTURE stays, and this is measured rather than reasoned:
        scripts/diagnose-x11-capture.py on that same GNOME 50 session
        reads an X11 client's own drawable successfully (depth 24, 4 bytes
        for one pixel) in the very run where every root request fails. An
        XWayland-backed client has real content of its own; only the root
        is unreadable. This backend also only ever receives windows it
        issued itself -- see CompositeBackend._issuer.

        And minus `_NEEDS_WINDOW_MANAGER` where no window manager is running.
        An X server with no manager is a perfectly working X server, so every
        request this backend makes itself still stands; what does not is the
        four operations it can only ask a manager to perform. `_moveresize`
        measured the consequence on a bare Xvfb -- the message goes nowhere,
        nothing errors, and the window never moves -- and that is the failure
        a capability set exists to prevent a caller from walking into, since
        it is indistinguishable from success at the call site.
        """
        capabilities = {
            Capability.SCREEN_INFO,
            Capability.SCREEN_CAPTURE,
            Capability.WINDOW_CAPTURE,
            Capability.POINTER_MOVE,
            Capability.POINTER_BUTTON,
            Capability.POINTER_SCROLL,
            Capability.KEY_EVENT,
            Capability.TEXT_ENTRY,
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_ACTIVATE,
            Capability.WINDOW_MINIMIZE,
            Capability.WINDOW_MAXIMIZE,
            Capability.WINDOW_CLOSE,
            Capability.WINDOW_PID,
            Capability.WINDOW_AT_POINT,
            # Impossible on Wayland, ordinary here.
            Capability.POINTER_QUERY,
            Capability.INPUT_STATE_QUERY,
            Capability.WINDOW_TITLE_SET,
            Capability.WINDOW_LOWER,
            Capability.WINDOW_CURSOR_QUERY,
        }
        if self._is_xwayland:
            capabilities.discard(Capability.SCREEN_CAPTURE)
        if not self._has_window_manager:
            capabilities -= _NEEDS_WINDOW_MANAGER
        else:
            # A manager that is running still has to advertise the message
            # each of these sends -- see `_advertises`. Written as conditional
            # discards, one per message, rather than as a set subtraction a
            # helper computes: `scripts/capability-audit.py` reads a
            # conditional removal and classifies the claim as probed, where an
            # assignment from a call it cannot resolve is a shape it refuses
            # to guess at -- and says so, which is the guard working.
            if not self._advertises(_MOVERESIZE_MESSAGE):
                capabilities.discard(Capability.WINDOW_PLACEMENT)
                capabilities.discard(Capability.WINDOW_RESIZE)
            if not self._advertises(*_MAXIMIZE_MESSAGES):
                capabilities.discard(Capability.WINDOW_MAXIMIZE)
            if not self._advertises(_CLOSE_MESSAGE):
                capabilities.discard(Capability.WINDOW_CLOSE)
        return CapabilitySet(capabilities)

    # -- screens -----------------------------------------------------------

    def _randr_monitors(self, root, start):
        """Each active RandR monitor on `root`, as Screens numbered from `start`.

        Empty when RandR cannot answer -- the extension missing, a
        python-xlib without `get_monitors`, or a server that errors on the
        request -- which is the signal for `screens()` to fall back to the
        X screen itself.

        This is the question a dual-head desktop needs asked. Two monitors
        are, on all but the rarest setups, *one* X screen with two outputs
        inside it: iterating `screen_count()` answers "one screen" for them,
        with the two sizes added together, and a caller asking which screens
        exist is told something true about the protocol and useless about
        the desk. RandR 1.5's `GetMonitors` reports what the server itself
        calls a monitor -- the same list `xrandr --listmonitors` prints,
        including any a `--setmonitor` defines -- and its sizes are live
        rather than the connection-setup record warned about below.

        `is_active=True`: a disconnected output is not a screen anyone can
        click on, and reporting one would put a phantom in the list.
        """
        randr = _randr()
        if randr is None:
            return []
        try:
            monitors = randr.get_monitors(root, is_active=True).monitors
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return []
        screens = []
        for offset, monitor in enumerate(monitors):
            name = f"monitor{start + offset}"
            # The name is an atom, and resolving it is the only part of this
            # that can fail on a server that answered the request -- a name
            # is cosmetic, so a failure costs the label, not the monitor.
            with contextlib.suppress(Exception):
                name = self._display.get_atom_name(monitor.name) or name
            screens.append(
                Screen(
                    index=start + offset,
                    width=monitor.width_in_pixels,
                    height=monitor.height_in_pixels,
                    name=name,
                )
            )
        return screens

    def screens(self):
        """Every monitor RandR reports, or every X screen where it cannot.

        A dual-head desktop is one X screen with two monitors in it, so the
        per-X-screen fallback below answers "one screen" there -- see
        `_randr_monitors`, which is asked first for each root and whose
        answer replaces that root's single entry.

        The fallback's size comes from the root window rather than from
        `width_in_pixels`, for the reason spelled out in _drawable_size:
        the latter is part of the connection setup, sent once and never
        revised, so it reports whatever the screen was when the process
        started. A RandR resize -- plugging in a monitor, changing
        resolution, or a VM window being dragged -- leaves it wrong for
        the life of the connection.

        It cost a live BadMatch in capture() before it was understood, and
        the same staleness here is quieter and worse: a caller centring a
        click from these numbers gets no error at all, just a click in the
        wrong place.

        Falls back to the setup values if the root cannot be read, since a
        stale size still beats no answer for a purely informational call.
        """
        self.require(Capability.SCREEN_INFO)
        screens: list[Screen] = []
        for index in range(self._display.screen_count()):
            screen = self._display.screen(index)
            # Per root, not once for the default one: a `:0.1` second X
            # screen has a root of its own, and asking RandR about only the
            # first would drop it from the list entirely.
            monitors = self._randr_monitors(screen.root, len(screens))
            if monitors:
                screens.extend(monitors)
                continue
            width, height = screen.width_in_pixels, screen.height_in_pixels
            try:
                geometry = screen.root.get_geometry()
            except Exception:  # noqa: BLE001,S110 - best-effort; the failure is handled here, not propagated
                pass
            else:
                width, height = geometry.width, geometry.height
            screens.append(
                Screen(
                    index=len(screens),
                    width=width,
                    height=height,
                    name=f"screen{index}",
                )
            )
        return screens

    # -- input -------------------------------------------------------------

    def _sync(self):
        """Flush pending requests so injected events are delivered."""
        self._display.sync()

    def move_mouse(self, x, y, screen=0):
        """Move the pointer to an absolute position."""
        self.require(Capability.POINTER_MOVE)
        self._display.xtest_fake_input(self._X.MotionNotify, x=x, y=y)
        self._sync()

    def press_button(self, button):
        """Press a mouse button."""
        self.require(Capability.POINTER_BUTTON)
        self._display.xtest_fake_input(self._X.ButtonPress, button)
        self._sync()

    def release_button(self, button):
        """Release a mouse button."""
        self.require(Capability.POINTER_BUTTON)
        self._display.xtest_fake_input(self._X.ButtonRelease, button)
        self._sync()

    def scroll(self, dx=0, dy=0):
        """Scroll is buttons 4-7 under X11, unlike Wayland's axis events.

        4/5 are vertical (up/down), 6/7 horizontal (left/right). Each axis
        clicks its own button `abs(steps)` times, so a pure-horizontal
        request (dy=0) never touches the vertical buttons and a magnitude
        greater than one step is not silently collapsed to a single click.
        """
        self.require(Capability.POINTER_SCROLL)
        if dy:
            button = 4 if dy > 0 else 5
            for _ in range(abs(dy)):
                self.press_button(button)
                self.release_button(button)
        if dx:
            button = 7 if dx > 0 else 6
            for _ in range(abs(dx)):
                self.press_button(button)
                self.release_button(button)

    def _refresh_keymap(self):
        """Bring python-xlib's keysym cache up to date with the server's map.

        `Display.keysym_to_keycode` does not ask the server anything: the
        library builds a keysym->keycode index when the connection opens and
        answers from it forever. The server announces a keymap change --
        `setxkbmap`, a layout switched from the desktop's own indicator, a
        keyboard plugged in -- by sending every client a `MappingNotify`,
        whether or not the client selected for events, and
        `Display.refresh_keyboard_mapping` is the only thing that acts on
        one. Nothing else in this package reads this connection's events
        (XTEST needs none, and no backend here consumes an X event queue),
        so the announcement simply sat there and every keycode this backend
        resolved for the rest of the session was the old layout's.
        Measured live: connect under `us`, `setxkbmap de`, then
        `type_text("z")` pressed the keycode `us` has for z -- which on `de`
        is y. Silently the wrong character, which is the one outcome
        `type_text` exists to rule out.

        Cheap enough to do before every resolve, and measured rather than
        assumed: `pending_events()` makes one non-blocking pass over the
        socket and returns a count, so an idle queue costs no round trip
        and never waits. Against a live X server it is 0.001 ms, where
        `_resolve_char` around it costs 0.016 ms and `type_text` runs at
        33 us a character -- a twentieth of the resolve it protects, and
        invisible in the typing. Everything that is
        not a `MappingNotify` is discarded -- this drain is the only reader
        on the connection, so there is nobody else for an event to belong
        to -- and discarded rather than skipped, because stopping at one
        would leave a `MappingNotify` queued behind it unseen.

        A failure to drain is swallowed: the cached keymap is still the best
        answer there is, and refusing to type because the event queue could
        not be read would be the worse of the two.
        """
        try:
            for _ in range(self._display.pending_events()):
                event = self._display.next_event()
                if getattr(event, "type", None) == self._X.MappingNotify:
                    self._display.refresh_keyboard_mapping(event)
                    # A keymap change is the one thing that moves the layout,
                    # so the cached per-key group widths are recomputed after
                    # it and not before; see `_level_counts`. A *pointer*
                    # remap carries the same event type but leaves the keyboard
                    # map untouched -- counting it would let one stray
                    # `MappingPointer` arriving during a resolve attempt raise
                    # a keymap-churn refusal for a character whose map never
                    # moved -- so the pointer mapping is refreshed but does not
                    # bump the generation. Keyboard and modifier mappings do.
                    if getattr(event, "request", None) != _MAPPING_POINTER:
                        self._keymap_generation += 1
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return

    def _keycode(self, key):
        """Translate a key name to the server's current keycode for it.

        Current, which takes the drain in `_refresh_keymap`: the library's
        answer is a cache from connect time until a `MappingNotify` is fed
        to it.
        """
        keysym = self._XK.string_to_keysym(key)
        if keysym == 0 and key.startswith("XF86"):
            # python-xlib spells this family with an underscore, X11 without.
            keysym = self._XK.string_to_keysym(key.replace("XF86", "XF86_", 1))
        if keysym == 0:
            raise ValueError(f"unknown key name {key!r}")
        self._refresh_keymap()
        keycode = self._display.keysym_to_keycode(keysym)
        if keycode == 0:
            raise CapabilityUnsupported(
                Capability.KEY_EVENT,
                self.name,
                f"{key!r} has no keycode in the server's current keymap",
            )
        return keycode

    def _optional_keycode(self, key):
        """`_keycode`, or None where the key has no keycode on this keyboard.

        For a modifier the resolver can record-and-continue over rather than
        fail on -- a candidate that needs a `Shift_L` this keyboard does not
        bind is not fatal when another candidate needs no Shift. Mirrors
        `_group_switch_keycode`'s None; see `_resolve_char`.
        """
        try:
            return self._keycode(key)
        except CapabilityUnsupported:
            return None

    def press_key(self, key):
        """Press a key by name, remembering the keycode it went to."""
        self.require(Capability.KEY_EVENT)
        keycode = self._keycode(key)
        self._display.xtest_fake_input(self._X.KeyPress, keycode)
        self._held.setdefault(key, []).append(keycode)
        self._sync()

    def release_key(self, key):
        """Release a key by name, at the keycode its press went to.

        Resolving the name again here would be the obvious thing and is
        wrong: `_keycode` answers the keymap as it is *now*, and since the
        connection refreshes on `MappingNotify` that can differ from the
        keymap the press was resolved against. Pressing `z` under `us`,
        switching to `de`, then releasing `z` would send the release to the
        keycode `z` moved to and leave the originally pressed one down --
        and `send_keys` builds every chord out of these pairs, so the key
        left down would routinely be a modifier. The press's own keycode is
        recorded and used, which is also what makes the release correct
        across a layout switch rather than merely consistent.

        A release with no recorded press still resolves by name: a caller
        unwinding state it did not set, or clearing a key the desktop left
        down, has nothing better to go on and is better served than
        refused.
        """
        self.require(Capability.KEY_EVENT)
        held = self._held.get(key)
        keycode = held.pop() if held else self._keycode(key)
        if held is not None and not held:
            del self._held[key]
        self._display.xtest_fake_input(self._X.KeyRelease, keycode)
        self._sync()

    def _char_keysym(self, char):
        r"""Resolve one character to the keysym that types it.

        A name lookup first, so control characters resolve to their proper
        keysym name (`\n` is the Return keysym, not codepoint 10, which
        `string_to_keysym` cannot see since it is not a printable name). Then
        the printable-character form: `string_to_keysym` for anything with a
        named keysym, else the Latin-1 codepoint directly for U+0020-U+00FF
        (those keysym values equal the codepoint by definition), else
        whichever keysym libxkbcommon says the codepoint is.

        That last step is the one that matters off a Latin-1 layout, and it
        used to be the arithmetic `0x01000000 | codepoint` alone. Unicode
        does define that form for every character, but a keyboard layout's
        own symbol files predate the rule and name the *legacy* keysym:
        Polish s-acute is `sacute` (0x1b6), Russian ef is `Cyrillic_ef`
        (0x6c6), the euro sign is `EuroSign` (0x20ac). `keysym_to_keycode`
        matches exactly, so asking for the Unicode form of a character the
        server's map holds under its legacy name finds no keycode at all --
        and `type_text` then refused, by name, every character of every
        non-Latin-1 layout's own alphabet. Measured live under
        `setxkbmap pl`: the server answers keycode 39 for 0x1b6 and 0 for
        0x100015b. libxkbcommon ships the conversion table and
        `xkb.keysym_for_codepoint` is the whole of reading it.

        The arithmetic stays as the fallback, for two cases that are not
        the same: a codepoint with no legacy keysym at all, where
        libxkbcommon computes the same value this would (U+4E2D ->
        0x1004e2d, measured), and a machine with no libxkbcommon, where
        there is nothing better to offer. The library is not a dependency
        of this backend -- it is the one `eiinput` needs -- so the second
        case is real, and on it this backend is no worse than it was.
        """
        return self._char_keysyms(char)[0]

    def _char_keysyms(self, char):
        """Every keysym that could type `char`, best first.

        Usually one, and `_char_keysym` is that one. The list exists for the
        single case where a character has two keysym spellings and a keymap
        may bind *either*: a codepoint above Latin-1 with a legacy keysym.
        Polish s-acute is `sacute` (0x1b6) by most layouts' symbol files and
        the Unicode form `0x0100015b` by some, and `keysym_to_keycode`
        matches only the one the map actually binds. Preferring the legacy
        form fixed the common case -- `setxkbmap pl` binds `sacute`, measured
        -- but offering *only* it refuses the character on a map that binds
        the Unicode form instead, which the old arithmetic-only lookup could
        type. So both travel, legacy first; `_resolve_char` tries each and
        keeps the first with a reachable position, which is the one the map
        has. De-duplicated, because for a codepoint with no distinct legacy
        keysym the two forms are equal (U+4E2D -> 0x1004e2d either way).
        """
        name = _CONTROL_KEYSYMS.get(char)
        if name is not None:
            return [self._XK.string_to_keysym(name)]
        keysym = self._XK.string_to_keysym(char)
        if keysym:
            return [keysym]
        codepoint = ord(char)
        if codepoint <= 0xFF:
            return [codepoint]
        from .. import xkb

        arithmetic = 0x01000000 | codepoint
        legacy = xkb.keysym_for_codepoint(codepoint)
        # Legacy first where the library found a distinct one; the arithmetic
        # form is always a valid fallback and is all there is without the
        # library. dict.fromkeys keeps order and drops the duplicate.
        return list(dict.fromkeys(k for k in (legacy, arithmetic) if k))

    def _keysym_keycode(self, name):
        """keysym_to_keycode for a key name, or None if the server has no such key."""
        keysym = self._XK.string_to_keysym(name)
        if not keysym:
            return None
        return self._display.keysym_to_keycode(keysym) or None

    def _group_switch_keycode(self):
        """The key that reaches a keycode's extra levels, or None.

        ISO_Level3_Shift -- the AltGr key on most layouts, and what
        `MODIFIER_KEYS["&"]` already presses for `send_keys()` -- or the
        older core-protocol Mode_switch on a server with no XKB key of that
        name. Under XKB those extra levels are *shift levels 3 and 4 of the
        active group*, which is what `_CORE_GROUP1_LEVELS` maps; on a
        core-protocol server with no XKB at all the same key selects the
        legacy group 2, which is what `_CORE_LEGACY_GROUP2_LEVELS` maps.
        One key, two protocols' worth of meaning, and `_resolve_char` is
        where the difference is decided.
        """
        return self._keysym_keycode("ISO_Level3_Shift") or self._keysym_keycode(
            "Mode_switch"
        )

    @property
    def _has_xkb(self):
        """Whether this server has the XKEYBOARD extension, cached.

        It decides how the per-keycode list `get_keyboard_mapping` returns
        is to be read -- see `_resolve_char` -- and the answer cannot
        change on an open connection, so it is asked once. A protocol fact
        rather than a desktop convention, which is why it is this and not
        the presence of `_XKB_RULES_NAMES` that the reading turns on.
        """
        if self._xkb_present is None:
            try:
                self._xkb_present = bool(self._display.query_extension("XKEYBOARD"))
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                self._xkb_present = False
        return self._xkb_present

    _CORE_GROUP1_LEVELS: ClassVar = {
        0: (False, False),
        1: (True, False),
        4: (False, True),
        5: (True, True),
    }
    """Core keymap index -> (Shift, Level3) for the *active* keyboard group.

    Measured with python-xlib 0.33 against a live X server, reading back
    what it flattens three different XKB configurations to:

        us                     q Q q Q
        us(intl)               q Q q Q adiaeresis Adiaeresis adiaeresis
        us(intl),ru            q Q Cyrillic_shorti CYRILLIC adiaeresis ...
        us(intl),ru,de         q Q Cyrillic_shorti CYRILLIC adiaeresis ...
                               ... q Q at Greek_OMEGA

    So group 1's levels 1 and 2 are at index 0 and 1, group 2's are at 2
    and 3 -- a copy of group 1's where only one layout is configured, which
    is why `_resolve_char`'s scan matches index 0 or 1 before ever reaching
    them there -- and group 1's levels
    3 and 4, the AltGr pair, are at 4 and 5, *after* group 2's. Those last
    two are the entries the old reading got wrong: it took the index for a
    shift level, matched neither of its two cases, and typed the character
    at index 0 with no modifiers at all."""

    _CORE_LEGACY_GROUP2_LEVELS: ClassVar = {
        2: (False, True),
        3: (True, True),
    }
    """The same indices on a server with no XKEYBOARD extension.

    There the core keymap is not derived from anything: index 2 and 3 are
    the core protocol's own group 2, selected by Mode_switch, which is what
    this backend has always pressed for them. python-xlib speaks to such
    servers too -- it assumes no kernel and no extension -- so the legacy
    reading is kept for a server that really is legacy, rather than being
    applied to the XKB-derived map it does not describe."""

    def _rule_names(self):
        """The RMLVO `_XKB_RULES_NAMES` records, as a 5-tuple, or None.

        The property the X server keeps on the root for whatever set the
        keymap: NUL-separated rules, model, layout, variant and options, each
        a string (the layout and variant hold one comma-separated entry per
        group). This is the whole of it, decoded; `_group_layouts` takes the
        group names from it and `_level_counts` recompiles the keymap from it.
        None where the property is absent or unreadable.
        """
        try:
            atom = self._display.intern_atom("_XKB_RULES_NAMES")
            root = self._display.screen().root
            prop = root.get_full_property(atom, self._X.AnyPropertyType)
            if prop is None or not prop.value:
                return None
            fields = bytes(prop.value).split(b"\x00")
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None
        if len(fields) < 5:
            return None
        return tuple(fields[i].decode("utf-8", "replace") for i in range(5))

    def _group_layouts(self):
        """The layout each keyboard group holds, from `_XKB_RULES_NAMES`.

        Read only to name a group in a refusal, so an empty answer costs
        nothing but a less specific sentence.
        """
        names = self._rule_names()
        if names is None:
            return ()
        return tuple(name for name in names[2].split(",") if name)

    def _xkb_connection(self):
        """(display, opcode, GetMap) for XKB requests, on their own connection.

        None where the server or the machinery cannot provide it.
        A connection of its own, never `self._display`, and that is the whole
        design: `XkbUseExtension` -- which the protocol requires before any
        other XKB request -- marks the issuing connection XKB-aware, and an
        XKB-aware connection stops receiving the core `MappingNotify` that
        `_refresh_keymap` and this module's caches depend on to follow a
        layout switch (measured; see `_read_active_group`). Issued here, the
        side connection goes XKB-aware and nothing is lost: nobody drains
        events from it. Measured on GhostBSD 26.1 / Xorg that the primary
        keeps refreshing while a second, XKB-initialized connection exists.

        Opened once and kept; a failure is recorded so a server without
        XKEYBOARD is asked exactly once rather than per keymap change.
        """
        if self._xkb_connection_unavailable:
            return None
        if self._xkb_connection_state is None:
            built = _xkb_map_requests()
            if built is None:
                # No XKB request machinery in this python-xlib: a property of
                # the installed library, not of the server, so it cannot clear
                # for the life of the process -- record it and ask once.
                self._xkb_connection_unavailable = True
                return None
            use_extension, get_map = built
            try:
                side = self._display_mod.Display(self._display_name)
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                # Opening a second connection failed. That can be transient (a
                # momentary descriptor or resource limit), so it is NOT
                # recorded as permanent: a later `MappingNotify` reopens and
                # asks again rather than pinning the fallback for the whole
                # process over a hiccup. Only a *confirmed* missing or declined
                # extension (below) sets the once-only flag.
                return None
            try:
                info = side.query_extension("XKEYBOARD")
                if info is None:
                    # python-xlib returns None for an absent extension. The
                    # server has no XKEYBOARD at all -- a fact that does not
                    # change under a running server -- so the once-only flag
                    # is right here.
                    with contextlib.suppress(Exception):
                        side.close()
                    self._xkb_connection_unavailable = True
                    return None
                opcode = info.major_opcode
                accepted = use_extension(
                    display=side.display,
                    opcode=opcode,
                    wanted_major=1,
                    wanted_minor=0,
                )
                # A server can decline the version in a normal reply rather
                # than an error; a declined version is the same confirmed
                # "cannot provide it" as a missing extension, so it too is
                # recorded permanently.
                if not accepted.supported:
                    with contextlib.suppress(Exception):
                        side.close()
                    self._xkb_connection_unavailable = True
                    return None
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                # The connection opened and then setup failed for some other
                # reason -- most likely it died mid-handshake. Close it rather
                # than leak it (it was never stored, so `close()` would
                # otherwise never see it) and treat it as transient: unlike a
                # confirmed-absent extension this can clear, so the next
                # keymap change reopens and asks again.
                with contextlib.suppress(Exception):
                    side.close()
                return None
            self._xkb_connection_state = (side, opcode, get_map)
        return self._xkb_connection_state

    def _server_level_counts(self):
        """`{(keycode, group): levels}` from the server's own keymap, or None.

        `XkbGetMap` for the key types and sym maps, parsed by
        `_parse_xkb_map_widths`. This is the live map the server will resolve
        every injected keystroke against -- not a reconstruction -- so it is
        right even for a keymap loaded straight through `xkbcomp`, which
        updates no `_XKB_RULES_NAMES` for a reconstruction to read. And it
        needs nothing beyond the X connection this backend already has:
        no libxkbcommon.

        The reply is waited for with python-xlib's ordinary wait -- a
        `select` with no timeout, exactly what every request on the primary
        connection already uses, and against the *same* server the resolve
        that calls this is already asking (`get_keyboard_mapping` and the
        pointer read). A server that stopped answering would therefore
        already hang that primary path; this side request adds no wait the
        caller did not already have, so it is not separately bounded. A
        connection that drops rather than hangs raises, and the handler below
        discards the side connection and falls back.
        """
        connection = self._xkb_connection()
        if connection is None:
            return None
        side, opcode, get_map = connection
        try:
            reply = get_map(
                display=side.display,
                opcode=opcode,
                device_spec=_XKB_USE_CORE_KBD,
                full=0x0003,  # XkbKeyTypesMask | XkbKeySymsMask
                partial=0,
                first_type=0,
                n_types=0,
                first_key_sym=0,
                n_key_syms=0,
                first_key_act=0,
                n_key_acts=0,
                first_key_behavior=0,
                n_key_behaviors=0,
                virtual_mods=0,
                first_key_explicit=0,
                n_key_explicit=0,
                first_mod_map_key=0,
                n_mod_map_keys=0,
                first_vmod_map_key=0,
                n_vmod_map_keys=0,
            )
            return _parse_xkb_map_widths(
                bytes(reply.data),
                reply.n_types,
                reply.first_key_sym,
                reply.n_key_syms,
            )
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            # A request that failed on an established connection most likely
            # means the connection died. Drop it so the next keymap change
            # reopens a fresh one and asks again, instead of pinning the
            # fallback path until the process restarts; the once-only flag
            # stays reserved for a server that has no XKB at all.
            self._xkb_connection_state = None
            with contextlib.suppress(Exception):
                side.close()
            return None

    def _level_counts(self):
        """`{(keycode, group): levels}` for the current keymap, or None.

        The authoritative per-key group widths the flattened core map cannot
        supply -- see `_parse_xkb_map_widths`, and `_level_modifiers` for why
        a width decides whether a core index belongs to the active group.

        **The server itself is asked first** (`_server_level_counts`): its
        answer is the live map every injected keystroke is resolved against,
        and it needs no library beyond the X connection -- which is the
        point, after a round where correctness quietly rested on libxkbcommon
        being installed. libxkbcommon stays as the fallback, compiling the
        RMLVO in `_XKB_RULES_NAMES`, for a server whose XKB map cannot be
        fetched; and where both fail the caller keeps the core map's own
        layout, correct wherever the active group is four levels wide.

        Cached until the keymap changes: `_refresh_keymap` bumps
        `_keymap_generation` on a keyboard `MappingNotify`, and only a move
        there re-fetches. So the common path -- character after character
        under one layout -- spends no round trip here at all. The one change
        that invalidation cannot see is an `XkbSetMap` limited to the key
        *types* alone, which alters widths without a core `MappingNotify`;
        no setxkbmap, xkbcomp or desktop layout switch issues one -- they
        replace the map whole -- so it is stated here rather than paid for
        with an XKB event pump of its own.
        """
        if self._level_counts_generation != self._keymap_generation:
            counts = self._server_level_counts()
            # A server read returning None is a *transient* drop (the side
            # connection died mid-request and was closed) unless the extension
            # is confirmed absent -- `_server_level_counts` only ever returns
            # None for one of those two, and the once-only flag tells them
            # apart.
            server_transient = counts is None and not self._xkb_connection_unavailable
            if counts is not None:
                # A sentinel no RMLVO tuple (and no absent-RMLVO None) can
                # equal, so a later fall back to the compile path can never
                # mistake this server-derived cache for its own and keep it.
                self._level_counts_key = ("<server map>",)
                self._level_counts_value = counts
            else:
                names = self._rule_names()
                if names != self._level_counts_key:
                    from .. import xkb

                    self._level_counts_key = names
                    try:
                        self._level_counts_value = (
                            None if names is None else xkb.group_level_counts(names)
                        )
                    except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                        self._level_counts_value = None
            # Commit the answer for this generation -- UNLESS the only reason
            # there are no widths is a transient server drop and the
            # libxkbcommon fallback produced nothing either. Leaving the marker
            # un-advanced makes the next character reopen and retry, so a
            # momentary blip recovers on the very next keystroke instead of
            # caching "no widths" for the whole generation and typing
            # width-blind -- which on a two-group map could press AltGr for a
            # character the inactive group cannot produce. The last known
            # widths stand until it recovers; a side connection that never
            # recovers costs a reopen per character, acceptable because a
            # server that has stopped answering a second connection while the
            # primary still works is not a state `type_text` survives on the
            # primary either.
            if not (server_transient and self._level_counts_value is None):
                self._level_counts_generation = self._keymap_generation
        return self._level_counts_value

    def altgr_width_source(self):
        """Which source supplies per-key AltGr group widths here, for `debug`.

        The resolver asks three sources in order -- the X server's own XKB map
        (`_server_level_counts`), then libxkbcommon, then the flattened core
        map -- and only the last can silently mistype an AltGr character on an
        asymmetric multi-layout keyboard (the *reduced guarantee*; see
        `_active_group_owns`). `pyguitest debug` calls this to name which is
        live, and `doctor` to advise installing libxkbcommon when the reduced
        path is the only one left. A live probe, not a cached read: it issues
        the real `XkbGetMap` (reusing the side connection) and checks
        libxkbcommon, so the answer reflects this machine. Never raises -- a
        diagnostic that failed its own report would be the worse outcome.
        """
        from .. import xkb

        try:
            server = self._server_level_counts() is not None
        except Exception:  # noqa: BLE001 - a diagnostic must not raise
            server = False
        try:
            libxkbcommon = xkb.available()
        except Exception:  # noqa: BLE001 - a diagnostic must not raise
            libxkbcommon = False
        if server:
            source = "server XkbGetMap"
        elif libxkbcommon:
            source = "libxkbcommon (fallback)"
        else:
            source = "flattened core map (reduced guarantee)"
        return {
            "source": source,
            "server_xkbgetmap": server,
            "libxkbcommon": libxkbcommon,
            "reduced_guarantee": not server and not libxkbcommon,
        }

    def _unreachable_level(self, char, index):
        """Why `char`, found at core keymap `index`, cannot be typed.

        Two different refusals, because they have different causes and a
        caller can act on one of them. Index 2 or 3 on an XKB server is
        keyboard *group 2* -- the second layout configured on the desktop
        -- and switching group means engaging a group toggle, which is a
        modifier combination chosen in the keyboard settings
        (`grp:alt_shift_toggle` and a dozen others) rather than a key with
        a keysym to press; the fix is to make that layout active, and the
        message says so and names it. Anything from index 6 up is a third
        or fourth group on one map and group 2's own AltGr levels on
        another -- measured both ways -- and the core list alone does not
        say which, so the honest answer is that it cannot be addressed.
        """
        # Which group an index below 6 belongs to, from the interleaving
        # `_group_levels` encodes: 0/1 and 4/5 are group 1's two pairs, 2/3
        # are group 2's base pair. 6 and up stay unnamed deliberately -- the
        # measurement in `_CORE_GROUP1_LEVELS` found them to be group 2's
        # AltGr pair on one map and a third group on another, and the core
        # list does not say which, so naming a group there would be a guess.
        named_group = {0: 0, 1: 0, 2: 1, 3: 1, 4: 0, 5: 0}.get(index)
        if named_group is not None:
            group = named_group
            layouts = self._group_layouts()
            named = f" ({layouts[group]})" if len(layouts) > group else ""
            return (
                f"{char!r} is in keyboard group {group + 1}{named}, which is "
                "not the active group; switching group needs the group toggle "
                "the desktop's keyboard settings define, which has no keysym "
                "this backend can press. Make that layout active first"
            )
        return (
            f"{char!r} sits at core keymap index {index} for its keycode, "
            "which is a keyboard group or shift level this backend cannot "
            "address: beyond index 5 the flattened map does not say which "
            "of the two it is"
        )

    def _active_group(self):
        """The active group for this call: the pinned value, or a fresh read.

        Pinned for the duration of one public typing call by `_pin_group`,
        because reading it per character **doubled the cost of typing** --
        measured on FreeBSD 15.1, 220 characters: 50.6 ms with no read and
        100.3 ms with one per character, since the group read is a server
        round trip -- an `XkbGetState` when measured at 186 us, a core
        `XQueryPointer` now -- against the ~230 us a whole character
        otherwise takes. An earlier version of this docstring asserted the read was
        "far below" the cost of the XTEST events around it; that was wrong,
        and measuring it is what caught it. Once per call is both fast and
        correct: the group that matters is the one in force when the caller
        asked, and nothing resolved a layout switch *mid-string* before this
        existed either.
        """
        pinned = self._pinned_group
        if pinned is not None:
            group, read_at = pinned
            if time.monotonic() - read_at <= _GROUP_PIN_SECONDS:
                return group
            # The pin has aged out: refresh it rather than dropping it, so a
            # long string re-reads a few times instead of per character.
            group = self._read_active_group()
            self._pinned_group = (group, time.monotonic())
            return group
        return self._read_active_group()

    @contextlib.contextmanager
    def _pin_group(self):
        """Hold one group reading for a whole public call.

        Re-entrant by the outermost caller winning: a nested use keeps the
        group the outer one pinned, so `send_keys` calling into a per-
        character path does not re-read per character either.
        """
        if self._pinned_group is not None:
            yield
            return
        self._pinned_group = (self._read_active_group(), time.monotonic())
        try:
            yield
        finally:
            self._pinned_group = None

    def _read_active_group(self):
        """The active 0-based keyboard group, from the core pointer state.

        **This is the field a layout switch moves and `MappingNotify` does
        not mention**, which is what made the bug it closes silent: a group
        switch leaves the keymap unchanged, so a backend that only refreshes
        on a mapping change goes on reading group 1's levels while the server
        resolves in group 2. Measured on GhostBSD 26.1 / Xorg with `us,ru,de`
        and `grp:menu_toggle`: the group read here tracks 0 -> 1 -> 2, and
        before this existed `type_text("q")` put a Cyrillic **й** in a text
        field -- a silently wrong character, the one thing the typing path
        promises not to do.

        Read from `XQueryPointer`'s `mask`, whose bits 13-14 are the active
        group (`XkbGroupForCoreState`), **not** from `XkbGetState`. The
        distinction is the fix for a second, worse bug: `XkbGetState`
        requires `XkbUseExtension`, which marks the connection XKB-aware, and
        an XKB-aware connection stops receiving the core `MappingNotify`
        that `_refresh_keymap` and `_level_counts` depend on to follow a
        layout switch. Measured on the same box: once the extension was
        initialized, `setxkbmap` delivered no core event at all and both the
        keysym cache and the width cache silently froze. A core pointer query
        reads the same group and leaves this connection core-only.
        `XQueryPointer` and `XkbGetState` were checked to agree at groups 0,
        1 and 2 before the switch was made.

        Read fresh on every resolution rather than cached (modulo
        `_pin_group`): the whole point is that it changes under us with no
        event this backend subscribes to, and one round trip is far below the
        cost of the XTEST events that follow it. 0 for every way the question
        can fail -- a server with no XKB groups answers 0 in these bits
        anyway, which is the group-1-only behavior this backend had before.
        """
        try:
            mask = self._display.screen().root.query_pointer().mask
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return 0
        return (mask >> _GROUP_STATE_SHIFT) & _GROUP_STATE_MASK

    def _group_levels(self, group):
        """Core keymap index -> (Shift, Level3) for one keyboard group.

        Only what the flattened map actually pins down, which is less than
        an earlier version of this method claimed. It read the measurement
        in `_CORE_GROUP1_LEVELS` as an interleaving that continued -- group
        `g` owning `2g`, `2g + 1`, `4 + 2g` and `5 + 2g` -- and the
        measurement recorded right there refutes it: on `us(intl),ru,de`
        index 4 is **group 1's AltGr** `adiaeresis`, not group 3's
        unmodified level, and group 3's own levels begin at 6. CodeRabbit
        caught the contradiction on PR #91; `_unreachable_level` had the
        layout right all along, which is how one file came to answer two
        different ways.

        `XkbGetCoreMap` in the X server (`xkb/xkbUtils.c`, the code that
        answers `GetKeyboardMapping`) is where the real rule lives, and it
        is not an interleaving. Group 1's levels 1-2 go to index 0 and 1
        and its levels 3+ to index 4 upward; group 2's levels 1-2 go to 2
        and 3, and **its** levels 3+ to `width(group 1) + 2` upward; every
        later group is then appended whole, base levels and all, after
        that. So where anything past index 3 lands depends on how wide the
        *earlier* groups are -- which the flattened list does not carry,
        because a trailing `NoSymbol` and an absent level look the same.

        Hence: group 1 keeps all four of its measured positions, group 2
        keeps the base pair that is fixed at 2 and 3, and a third or
        fourth group gets nothing, because nothing about where it starts
        can be established from this list. An index that cannot be placed
        is refused by name through `_unreachable_level`, which is the
        answer this backend already gave for index 6 and up and the one
        its doctrine demands: typing the wrong character silently is the
        single outcome the resolver exists to prevent.

        One assumption this map still makes is checked rather than trusted:
        that group 1 *has* the AltGr levels it would own at index 4 and 5.
        When the active group is two levels wide, `XkbGetCoreMap` fills 4
        and 5 with the next group's AltGr instead, and `_active_group_owns`
        -- libxkbcommon's per-key width -- is what refuses those rather than
        pressing AltGr for a character the active group cannot produce.
        """
        if group == 0:
            return dict(self._CORE_GROUP1_LEVELS)
        if group == 1:
            # The base pair only. Group 2's AltGr levels sit at
            # `width(group 1) + 2`, which is 6 on the measured
            # `us(intl),ru` map and 4 where group 1 has no AltGr levels of
            # its own -- the same two indices a third group's base levels
            # can occupy. Claiming either way is the guess that typed a
            # German `q` for an `adiaeresis`.
            return {0 + 2: (False, False), 1 + 2: (True, False)}
        return {}

    def _level_modifiers(self, index, group=None):
        """(Shift, Level3) for a core keymap index, or None if unaddressable.

        The *active* group's four levels -- read from the server rather than
        assumed to be group 1, see `_active_group` -- and the legacy group 2
        only on a server with no XKEYBOARD to have derived the map in the
        first place; see `_CORE_LEGACY_GROUP2_LEVELS`. `group` is the active
        group when the caller has already read it, so one resolve reads it
        once; None reads it here.
        """
        if group is None:
            group = self._active_group()
        needed = self._group_levels(group).get(index)
        if needed is None and not self._has_xkb:
            needed = self._CORE_LEGACY_GROUP2_LEVELS.get(index)
        return needed

    def _active_group_owns(self, keycode, needs_shift, needs_level3, group=None):
        """Whether the active group truly has the level a core index claims.

        `_group_levels` maps a core index to (Shift, Level3) *on the
        assumption the index belongs to the active group*, and for the active
        group's AltGr pair (core index 4 and 5) that assumption fails when the
        active group is only two levels wide. `XkbGetCoreMap` then fills 4 and
        5 with the *next* group's AltGr levels, not this one's: on `us,de`
        with `us` active, de's `€` flattens to index 4, which `_group_levels`
        would read as us's own AltGr and press ISO_Level3_Shift for -- typing
        a different character than `€`, the one thing `_resolve_char` promises
        never to do. Confirmed live on GhostBSD 26.1 / Xorg.

        The per-key width is the authority the flattened map is not: the
        level number is `2*level3 + shift`, and the active group owns it only
        if the group has that many levels. The widths come from the X
        server's own keymap (`_server_level_counts`, an `XkbGetMap` on a
        side connection -- nothing beyond the X connection this backend
        already requires), or from libxkbcommon as the fallback; see
        `_level_counts` for the order and the caching.

        True where the width is unknown -- no fetchable XKB map *and* no
        libxkbcommon -- which leaves the core map's own layout in force. That
        fallback is correct wherever the active group is four levels wide (a
        `us(intl)` desktop, any `us(intl)`-first pairing), because then index
        4 and 5 really are its own AltGr -- the common case for AltGr
        characters, whose primary layout almost always has a third level.
        The limit, stated rather than refused away: on a *two-level* active
        group, index 4 and 5 can carry something that is not its AltGr at
        all -- a wider sibling's AltGr (plain `us` beside `de`), or, with
        three two-level groups, the third group's own base pair, which
        `XkbGetCoreMap` appends right after the first two groups' base
        pairs. Without a width this returns True and the resolver presses
        AltGr for it -- so those narrow cases can mistype when every width
        source is gone. It is not refused instead,
        because refusing an unknown AltGr would deny the far more common
        four-level-primary multi-layout desktop its own AltGr characters,
        which the flattened map cannot tell apart from the narrow case. With
        the server itself now the first source, reaching that fallback takes
        an X server whose XKB map cannot be fetched *and* no libxkbcommon --
        essentially never, where it used to take only the missing library.

        A second limit the width cannot close, stated for the same reason:
        the width confirms the active group *has* the level a core index
        claims, but not which modifiers reach it. The level is read as
        `2*level3 + shift` and pressed as Shift and ISO_Level3_Shift
        (`_press_modifiers`) -- the standard two- and four-level key types
        every stock layout uses. A hand-written XKB key type that reached,
        say, level 3 with Control instead would pass this width check and
        then be mistyped, because the chord is assumed, not read from the
        type's own modifier map. No `setxkbmap`-shipped layout does this; the
        close is to parse each type's map entries (`_parse_xkb_map_widths`
        already reads the per-group type indices and skips those entries) and
        derive the real chord, left for when a real map needs it rather than
        carried speculatively.
        """
        counts = self._level_counts()
        if counts is None:
            return True
        if group is None:
            group = self._active_group()
        width = counts.get((keycode, group))
        if width is None:
            return True
        level = (2 if needs_level3 else 0) + (1 if needs_shift else 0)
        return level < width

    def _keysym_keycodes(self, keysym):
        """Every keycode the library's cache binds `keysym` to, best first.

        python-xlib keeps `_keymap_syms[keysym]` as a sorted list of
        `(index, keycode)` and `keysym_to_keycodes` hands it back as
        `(keycode, index)` pairs -- "sorted primarily on the lowest index
        and secondarily on the lowest keycode", which is its own docstring.
        That order is why asking for one keycode was not enough: see
        `_resolve_char`. Deduplicated, because a keysym at two levels of
        one keycode appears once per level and the live read below finds
        both anyway.

        Falls back to the single answer `keysym_to_keycode` gives where the
        plural call is missing, which is what this did before and keeps a
        display stub that implements only the simple one working.
        """
        try:
            pairs = list(self._display.keysym_to_keycodes(keysym))
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            pairs = []
        keycodes = []
        for keycode, _index in pairs:
            if keycode and keycode not in keycodes:
                keycodes.append(keycode)
        if not keycodes:
            keycode = self._display.keysym_to_keycode(keysym)
            if keycode:
                keycodes.append(keycode)
        return keycodes

    def _resolve_char(self, char):
        """Return (keycode, modifier keycodes) for `char`.

        The modifiers come from *where in the keycode's flattened keysym
        list* the server put the keysym, and the whole difficulty is that
        the list is not four shift levels. The X server derives it from the
        XKB keymap by interleaving the first two keyboard groups and then
        appending the extra shift levels, so an index means a (group,
        level) pair -- see `_CORE_GROUP1_LEVELS` for the measurements.
        Reading index 2 and 3 as "level 2 and 3 of this layout" was wrong
        on any desktop with two layouts configured, and reading 4 and 5 as
        "past the end, so level 0" was wrong on every layout with an AltGr
        character at all: on `us(intl),ru`, `type_text("ä")` typed "q".

        **Every position the keysym occupies is considered, not the first
        one offered.** A character is often on the map more than once, and
        the order the library offers them in is actively unhelpful here:
        `keysym_to_keycode` answers `_keymap_syms[keysym][0][1]`, the
        *lowest index*, and group 2's indices (2 and 3) sort below the
        active group's AltGr pair (4 and 5). So on `us(intl),de` the one
        keycode offered for adiaeresis was de's AC11, where it is group 2
        and unreachable, while us-intl types it with AltGr+q -- and reading
        that one keycode alone refused a character the active layout has.
        Both loops exist for that: over `_keysym_keycodes`' candidates, and
        over all positions within each, taking the first whose meaning is
        known. One live read per candidate, and the first candidate is
        addressable in the ordinary case, so this is the same single round
        trip it always was unless something was about to be refused.

        The invariant is that this never silently types a different
        character than the one asked for. So only the indices whose meaning
        is known are typed -- the active group's four levels, plus the
        legacy group 2 on a server with no XKB to derive anything -- and a
        character with no reachable position anywhere raises
        CapabilityUnsupported naming the best diagnosis of the positions it
        does have: a missing modifier key first, since that one means the
        active layout really does carry the character, then the wrong
        keyboard group, then an index the flattened map does not explain.
        So does a character with no keycode at all, and one whose keysym
        left every candidate keycode between the cache read and the live
        one.

        A successful resolution is checked for staleness before it is
        trusted: the core rows and the group widths are two separate server
        reads, so a keymap replaced *between* them -- an `xkbcomp` racing a
        single character -- could pair an old row with new widths and
        authorize an index the new map gives to another group. After
        resolving, the event queue is drained once more; if a keyboard
        `MappingNotify` arrived during the attempt, the result is discarded
        and the resolution reruns against the new map, which also refetches
        the widths. Three attempts, then a refusal: a keymap churning faster
        than a character can be resolved has no safe answer. The recheck is
        one non-blocking `pending_events` pass on the common path -- the
        same 0.001 ms `_refresh_keymap` always costs.
        """
        # The group pin (`_pin_group`, entered by the public call before this
        # runs) already read the active group. If this first drain observes a
        # keymap replacement, that replacement can have reset the active group
        # out from under the pin -- so re-read it before the attempts begin.
        # This is the repin the loop does on a mid-attempt change, applied to
        # the change that lands *before* the loop's first generation baseline.
        generation = self._keymap_generation
        self._refresh_keymap()
        if self._keymap_generation != generation:
            self._repin_group_after_map_change()
        for _attempt in range(3):
            generation = self._keymap_generation
            try:
                resolved = self._resolve_char_once(char)
            except CapabilityUnsupported:
                # A refusal is only trustworthy if the map held still while it
                # was reached. A keymap replaced mid-resolution -- an xkbcomp
                # racing a single character -- can drop the keysym from the
                # row the attempt read before the new map's row is seen,
                # refusing against a map that is already gone: on a `us`->`de`
                # replacement the old keycode can lose `z` between the cache
                # read and the live one. Re-read the generation; if it moved,
                # the refusal was stale, so resolve afresh against the new map
                # (re-reading the pinned group, which a replacement can also
                # have moved). Only a refusal reached under an unchanged map
                # is the real answer.
                self._refresh_keymap()
                if self._keymap_generation == generation:
                    raise
                self._repin_group_after_map_change()
                continue
            self._refresh_keymap()
            if self._keymap_generation == generation:
                return resolved
            # The result was reached against a map since replaced: its group
            # widths and core rows may no longer agree, and the replacement
            # can also have moved the active group out from under the pin (a
            # `ru,us`->`us,ru` swap leaves the pin naming the wrong group).
            # Re-read the group and resolve again.
            self._repin_group_after_map_change()
        raise CapabilityUnsupported(
            Capability.TEXT_ENTRY,
            self.name,
            f"{char!r} cannot be resolved safely: the keymap changed during "
            "three successive resolution attempts",
        )

    def _repin_group_after_map_change(self):
        """Re-read the pinned active group after a keymap replacement.

        The group pin (`_pin_group`) holds one group reading for a whole
        public typing call, so the common character-after-character path
        spends no round trip per character. A keymap replacement mid-call --
        the only thing that bumps `_keymap_generation` -- can also reset the
        active group (setxkbmap drops it to 0), which would leave the pin
        naming a group the server has moved past and a retry resolving against
        the wrong group's levels. Re-read it so the next attempt uses the
        group now in force. A paced call holds no pin and `_active_group`
        already reads fresh, so there is nothing to do.
        """
        if self._pinned_group is not None:
            self._pinned_group = (self._read_active_group(), time.monotonic())

    def _resolve_char_once(self, char):
        """One resolution pass against the keymap as it stands; see above."""
        # Each keysym spelling the character may be bound under, tried in
        # turn: `keysym_to_keycode` matches the one the map actually holds,
        # and a legacy and a Unicode form do not both appear on one map.
        # See `_char_keysyms`.
        keysyms = self._char_keysyms(char)
        candidates_by_keysym = [(k, self._keysym_keycodes(k)) for k in keysyms]
        if not any(candidates for _keysym, candidates in candidates_by_keysym):
            raise CapabilityUnsupported(
                Capability.TEXT_ENTRY,
                self.name,
                f"{char!r} has no keycode in the server's current keymap",
            )
        unreachable = None
        no_modifier = None
        last_candidates = None
        # Read once for the whole resolve, so `_level_modifiers` and
        # `_active_group_owns` agree on it and spend a single round trip
        # (one more than none only when the pin has aged out; see
        # `_active_group`).
        active_group = self._active_group()
        for keysym, candidates in candidates_by_keysym:
            if not candidates:
                continue
            last_candidates = candidates
            for keycode in candidates:
                levels = list(self._display.get_keyboard_mapping(keycode, 1)[0])
                for index, present in enumerate(levels):
                    if present != keysym:
                        continue
                    needed = self._level_modifiers(index, active_group)
                    if needed is None:
                        if unreachable is None:
                            unreachable = self._unreachable_level(char, index)
                        continue
                    needs_shift, needs_level3 = needed
                    if not self._active_group_owns(
                        keycode, needs_shift, needs_level3, active_group
                    ):
                        # The core index maps to a level the active group does
                        # not have on this key, so the keysym here belongs to
                        # another layout -- pressing the active group's
                        # modifiers for it would type a different character.
                        if unreachable is None:
                            unreachable = (
                                f"{char!r} sits at a shift level the active "
                                "keyboard group does not have on this key; its "
                                "position on the key belongs to another "
                                "configured layout. Make that layout active first"
                            )
                        continue
                    modifiers, missing = self._press_modifiers(
                        char, needs_shift, needs_level3
                    )
                    if modifiers is None:
                        # A modifier key this keyboard does not bind.
                        # Recorded rather than raised: another candidate may
                        # carry the same character at a level needing it.
                        if no_modifier is None:
                            no_modifier = missing
                        continue
                    return keycode, tuple(modifiers)
        if unreachable is None and no_modifier is None:
            # Every candidate came from python-xlib's cache and each read
            # above is a round trip, so the keymap changed in between. It
            # used to fall through to index 0 and type whatever the key
            # carries now, which is the same wrong character by another
            # route. `last_candidates` is set because reaching here means a
            # keysym had candidates -- an empty set for every one of them
            # raised "no keycode" above.
            assert last_candidates is not None
            raise CapabilityUnsupported(
                Capability.TEXT_ENTRY,
                self.name,
                f"{char!r} is no longer on keycode {last_candidates[0]} in the "
                "server's keymap; it changed between resolving the keysym "
                "and reading the key",
            )
        raise CapabilityUnsupported(
            Capability.TEXT_ENTRY, self.name, no_modifier or unreachable
        )

    def _press_modifiers(self, char, needs_shift, needs_level3):
        """The keycodes to hold for a level, or (None, reason) if unreachable.

        `(modifiers, None)` on success; `(None, message)` where the keyboard
        binds no key for a modifier the level needs -- Shift for a shifted
        level, ISO_Level3_Shift/Mode_switch for an AltGr one. The caller
        records the message and tries the next candidate rather than raising,
        because another position for the same character may need neither:
        see `_resolve_char`. Split out so that loop stays within one
        responsibility (and under the complexity limit).
        """
        modifiers = []
        if needs_shift:
            shift = self._optional_keycode("Shift_L")
            if shift is None:
                return None, (
                    f"{char!r} needs Shift, and the server has no Shift_L "
                    "key to reach it"
                )
            modifiers.append(shift)
        if needs_level3:
            group_switch = self._group_switch_keycode()
            if group_switch is None:
                return None, (
                    f"{char!r} needs this keyboard's third shift level, and "
                    "the server has no ISO_Level3_Shift or Mode_switch key "
                    "to reach it"
                )
            modifiers.append(group_switch)
        return modifiers, None

    def type_text(self, text, delay=0.0, allow_keymap_unsafe=True):
        """Type `text`, pausing `delay` seconds between characters.

        Keymap-correct by construction: each character is resolved to a
        keysym -- the one a layout really binds, legacy rather than
        arithmetic where the two differ, see `_char_keysym` -- and then to
        whatever keycode and modifier keys the *server's current map*
        assigns it. Current, not the map at connect time: a layout switched
        mid-session is picked up, see `_refresh_keymap`. Shift for an
        ordinary shifted key and the AltGr key for the third and fourth
        shift level, never the two confused with each other. This is what
        uinput cannot do, and why the audit ranks scancode injection last.
        `allow_keymap_unsafe` is accepted and ignored: X11 is never
        keymap-unsafe, so there is nothing for it to refuse.

        Raises CapabilityUnsupported rather than typing a character other
        than the one asked for -- see `_resolve_char` for the whole list,
        which is a character with no keycode in the current map, and one
        with no *reachable* position on any keycode that carries it:
        every one of them in a keyboard group that is not the active one,
        or at a map index whose meaning the flattened keymap does not
        settle, or needing a modifier key this server does not have. There
        is no fallback for the first case (xdotool handles it by temporarily
        remapping a spare keycode); this backend does not mutate the
        server's keyboard mapping.
        """
        self.require(Capability.TEXT_ENTRY)
        # One group reading for the whole string, but **only without a
        # delay**. Pinning exists because the read doubled the cost of
        # typing, and that cost only matters when characters follow each
        # other as fast as the server will take them. With a `delay` the
        # string can span seconds, a layout switch can land between two
        # characters, and resolving the rest against the group that was
        # active when the call started would type the wrong ones silently --
        # the very defect the group read was added for. There the round trip
        # is also irrelevant: a sub-millisecond pointer query against a sleep
        # measured in milliseconds. So the fast path pins, the paced re-reads.
        scope = contextlib.nullcontext() if delay else self._pin_group()
        with scope, self._caps_lock_released():
            self._type_resolved(text, delay)

    @contextlib.contextmanager
    def _caps_lock_released(self):
        """Hold Caps Lock off for the block, and put it back afterwards.

        Every character is typed as a keycode plus the modifiers its level
        needs, and that arithmetic assumes no lock is in force. With Caps
        Lock on, the server applies it on top: measured live on two window
        managers, `type_text("Hello")` put `hELLO` in a text field. There
        is no computing around it from here -- whether Shift cancels the
        lock, adds to it, or is ignored is a property of each key's XKB
        type and of options such as `caps:internal_nocancel`, none of
        which the core keymap this connection reads carries (and reading
        XKB's would cost it the core `MappingNotify`; see
        `_read_active_group`). So the lock is released for the duration:
        the key bound to the Lock modifier is tapped, the state is read
        back, and the same key is tapped again on the way out, whether or
        not the typing in between succeeded.

        Refused by name where the lock cannot be released -- no key is
        bound to it, or the tap did not clear it -- rather than typing
        text with its case inverted.
        """
        root = self._display.screen().root
        if not root.query_pointer().mask & self._X.LockMask:
            yield
            return
        keycode = self._lock_keycode()
        if keycode is not None:
            self._tap_keycode(keycode)
        if keycode is None or root.query_pointer().mask & self._X.LockMask:
            raise CapabilityUnsupported(
                Capability.TEXT_ENTRY,
                self.name,
                "Caps Lock is on and could not be released, so the text "
                "would be typed with its case inverted; turn Caps Lock off",
            )
        try:
            yield
        finally:
            self._tap_keycode(keycode)

    def _lock_keycode(self):
        """A keycode bound to the Lock modifier, or None where nothing is."""
        try:
            mapping = self._display.get_modifier_mapping()
            keycodes = mapping[self._X.LockMapIndex]
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None
        return next((keycode for keycode in keycodes if keycode), None)

    def _tap_keycode(self, keycode):
        self._display.xtest_fake_input(self._X.KeyPress, keycode)
        self._display.xtest_fake_input(self._X.KeyRelease, keycode)
        self._sync()

    def _type_resolved(self, text, delay):
        """The typing loop proper, under one pinned group reading."""
        for char in text:
            keycode, modifiers = self._resolve_char(char)
            for mod in modifiers:
                self._display.xtest_fake_input(self._X.KeyPress, mod)
            self._display.xtest_fake_input(self._X.KeyPress, keycode)
            self._display.xtest_fake_input(self._X.KeyRelease, keycode)
            for mod in reversed(modifiers):
                self._display.xtest_fake_input(self._X.KeyRelease, mod)
            if delay:
                self._sync()
                time.sleep(delay)
        self._sync()

    # -- input state: impossible on Wayland, ordinary here -----------------

    def pointer_position(self):
        """The global pointer position. Replaces GetMousePos."""
        self.require(Capability.POINTER_QUERY)
        pointer = self._display.screen().root.query_pointer()
        return (pointer.root_x, pointer.root_y)

    def is_button_pressed(self, button):
        """Whether a mouse button is currently held down.

        Buttons 1 to 5 only, because those are the five the core pointer
        state has a bit for (`Button1Mask` .. `Button5Mask`, bits 8-12).
        Any other number used to be shifted into the same word regardless
        and read whatever lives there -- a modifier below bit 8, the
        keyboard group above bit 12 -- so button -7 answered True while
        Shift was held. ValueError, as the Windows backend raises for a
        button it has no state for.
        """
        self.require(Capability.INPUT_STATE_QUERY)
        if button not in (1, 2, 3, 4, 5):
            raise ValueError(
                f"unsupported button {button!r}; the X pointer state "
                "reports buttons 1 to 5"
            )
        mask = self._display.screen().root.query_pointer().mask
        return bool(mask & (1 << (7 + button)))

    def is_key_pressed(self, key):
        """Replaces IsKeyPressed, via the server's 256-bit keymap vector."""
        self.require(Capability.INPUT_STATE_QUERY)
        keycode = self._keycode(key)
        keymap = self._display.query_keymap()
        return bool(keymap[keycode // 8] & (1 << (keycode % 8)))

    # -- windows -----------------------------------------------------------

    def _walk(self, window):
        """Yield a window and every descendant, iteratively.

        Fallback path for a window manager with no _NET_CLIENT_LIST_STACKING. A
        window destroyed mid-walk raises BadWindow from query_tree(); that
        branch is skipped rather than aborting the whole scan, and the
        traversal is an explicit stack rather than recursion so a deep tree
        cannot exhaust the recursion limit.
        """
        stack = [window]
        while stack:
            current = stack.pop()
            yield current
            try:
                children = current.query_tree().children
            except Exception:  # noqa: BLE001,S112 - best-effort; the failure is handled here, not propagated
                continue
            # Reversed so pop() (LIFO) still visits children left-to-right,
            # matching the original recursive traversal's order.
            stack.extend(reversed(children))

    def _client_list(self, root):
        """Every toplevel from _NET_CLIENT_LIST_STACKING, or None if unsupported.

        One round trip, and exactly the toplevel set every EWMH window
        manager already maintains -- unlike the tree walk, this cannot
        double-count one application as its decoration frame, its client,
        and a decorated child, which is what walking the raw tree does.

        Deliberately _NET_CLIENT_LIST_STACKING, not the plainer
        _NET_CLIENT_LIST: the EWMH spec only guarantees bottom-to-top
        stacking order for the _STACKING property -- the plain one is
        typically mapping order instead. window_at() depends on that
        ordering (the last match in windows() wins, as the topmost); silently
        losing it would make hit-testing pick an arbitrary overlapping
        window instead of the one actually on top.
        """
        try:
            atom = self._display.intern_atom("_NET_CLIENT_LIST_STACKING")
            prop = root.get_full_property(atom, self._X.AnyPropertyType)
            if prop is None:
                return None
            # Empty is an answer: a managed desktop with nothing open.
            return [
                self._display.create_resource_object("window", wid)
                for wid in prop.value
            ]
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None

    def _wm_state_client(self, window):
        """The ICCCM client window at or under `window`, or None.

        `WM_STATE` is the property a window manager puts on the client
        window it has taken on -- ICCCM §4.1.3.1, set when the window
        enters Normal or Iconic state and removed when it is withdrawn --
        and it is the only thing that tells a client apart from the
        decoration frame a reparenting manager wraps it in. Both are
        mapped InputOutput windows; only one of them is the window.

        Searched at `window` first and then downwards, so a manager that
        does not reparent at all answers with the window handed in, and one
        that reparents answers with the client inside its frame. None where
        nothing in the subtree carries the property, which is the
        no-manager case -- there is no client window because nothing has
        taken one on, and `_toplevels` then reports the root's own child.

        The atom comes from `_atom`, which is what that memo is for: this
        runs once per direct child of the root inside `_toplevels`, and
        `_hidden` asks for the same name again per window afterwards.
        """
        atom = self._atom("WM_STATE")
        for candidate in self._walk(window):
            try:
                if candidate.get_full_property(atom, self._X.AnyPropertyType):
                    return candidate
            except Exception:  # noqa: BLE001,S112 - best-effort; the failure is handled here, not propagated
                continue
        return None

    def _toplevels(self, root):
        """The toplevels under `root`, for a manager with no client list.

        One candidate per direct child of the root, which is what a
        toplevel is: the root's children are the windows the server has
        been asked to place on screen, and anything deeper belongs to one
        of them. Where a reparenting manager has put its frame there
        instead, the client inside it is reported in its place -- see
        `_wm_state_client`.

        It used to be every mapped InputOutput descendant of the root, and
        that listed one application several times over. Measured live on a
        display with no client list: a toplevel with a mapped child window
        -- an old-toolkit scrollbar, a drawing area, any real window rather
        than a drawn widget -- was listed twice, and because the walk
        yielded the child after its parent, the child also won
        `window_at`'s last-match-wins tie and the hit test named it. That
        is precisely the double-counting `_client_list`'s docstring claims
        the EWMH property exists to avoid, and the walk was doing it.

        Filtered through `_managed` like before, so an override-redirect
        popup, an unmapped window and an InputOnly focus holder are still
        not toplevels. A root whose children cannot be read answers with
        nothing rather than raising: `windows()` is a listing, and a screen
        that cannot be enumerated is empty as far as it is concerned.
        """
        try:
            children = root.query_tree().children
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return []
        candidates = []
        for child in children:
            client = self._wm_state_client(child)
            candidates.append(child if client is None else client)
        return [window for window in candidates if self._managed(window)]

    def _title(self, window):
        """A window's title: "" if it has none, None if the window is gone.

        The two are kept apart because `windows()` treats them differently:
        an untitled window is still a window, while one whose name cannot be
        read any more has closed between the listing and this read.
        """
        try:
            return window.get_wm_name() or ""
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None

    def windows(self):
        """Every managed toplevel, titled or not, across all screens.

        Prefers _NET_CLIENT_LIST_STACKING; falls back to the root's own
        children only for a window manager that does not maintain it. That
        fallback is filtered to the windows a window manager would have
        managed -- see `_managed` and `_toplevels` -- so the two paths
        answer alike, one application once.

        An untitled window is reported with `title=""`, the way the win32
        and Wayland backends already report one, rather than dropped. It
        used to be dropped, and that made a whole class of dialog
        unreachable by anything that goes through this list: GTK4's
        `Gtk.AlertDialog` (a `dialog` with no accessible name and no WM_NAME,
        measured live on GhostBSD's marco), and a GTK3 `GtkAssistant` the
        application never titled. The accessibility backend places an
        element on screen by the compositor's listing of its window, and
        with the window missing from the list the AlertDialog's buttons
        raised CapabilityUnsupported while the assistant's were placed by
        the application's *main* window -- the only listing left with its
        pid -- and so reported wrong.
        """
        self.require(Capability.WINDOW_LIST)
        found = []
        for screen_number in range(self._display.screen_count()):
            root = self._display.screen(screen_number).root
            clients = self._client_list(root)
            # Falling back to the root's own children, which never include
            # the root itself: mapped, not override-redirect and nameless,
            # it would otherwise list as a screen-sized untitled window
            # sitting under every point on it.
            candidates = clients if clients is not None else self._toplevels(root)
            for child in candidates:
                title = self._title(child)
                if title is None:
                    continue
                found.append(
                    Window(
                        handle=child,
                        backend=self,
                        title=title,
                        app_id=self._app_id(child),
                        pid=self._pid(child),
                    )
                )
        return found

    def _managed(self, window):
        """Whether a window manager would have managed this window.

        The fallback listing exists to stand in for
        `_NET_CLIENT_LIST_STACKING` on a desktop whose window manager does
        not maintain it, so it has to answer the same set that property
        holds: the windows a window manager has taken on. It takes on a
        window only after a `MapRequest` -- so a window that is not mapped
        is not one -- and never an override-redirect one, which is exactly
        what that flag opts a window out of.

        Measured live on a display with no window manager, listing the root's
        children without this: GTK's own combo-box drop-down appeared as a titled
        toplevel sharing its application's pid, sitting over the widget the
        pointer was asked about, so `window_at` named the popup where an EWMH
        client list names the application's window. The accessibility bridge's
        hidden 10x10 toplevel -- unmapped, and titled after the program like
        the popups are -- was listed the same way, giving one application
        several windows that can never be under the pointer.

        Nor an InputOnly window: it has no pixels to show and a window
        manager declines to manage one (Mutter says so by name). The case
        that first found this was GTK3's mapped 1x1 InputOnly focus holder
        -- see `_toplevel_of` -- which the old descendant walk listed as an
        untitled, pid-less window once per GTK3 toplevel; `_toplevels` no
        longer offers it at all, since it is a child of its toplevel rather
        than of the root. The check stays for the shape that is still
        reachable: an InputOnly window placed directly under the root, which
        a toolkit does for input-only purposes of its own, and which is no
        more a toplevel there than it was underneath one.

        Deliberately not applied to the `_NET_CLIENT_LIST_STACKING` path: that
        list is the window manager's own answer, and a minimized window on it
        is mapped-but-unviewable by design (the manager unmaps the client), so
        filtering there would hide windows a caller can still restore. A read
        that fails keeps the window, as the rest of this backend does.
        """
        try:
            attributes = window.get_attributes()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return True
        if getattr(attributes, "override_redirect", False):
            return False
        if getattr(attributes, "win_class", None) == self._X.InputOnly:
            return False
        return attributes.map_state != self._X.IsUnmapped

    def _app_id(self, window):
        """A window's application identity from WM_CLASS, or empty.

        WM_CLASS is a pair -- the instance name, then the class -- and the
        class is what this reports, because that is what sway and Hyprland
        already call the `app_id` of an X11 client. The same application is
        then named the same however it was listed, which is the whole point of
        having the field: titles drift while this does not, so it is the
        identity a script should match on when a title cannot be trusted.
        """
        try:
            pair = window.get_wm_class()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return ""
        return (pair[-1] or "") if pair else ""

    def _pid(self, window):
        """The owning process id from _NET_WM_PID, or None."""
        try:
            atom = self._display.intern_atom("_NET_WM_PID")
            prop = window.get_full_property(atom, self._X.AnyPropertyType)
            return prop.value[0] if prop else None
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None

    def _handle(self, window):
        """The X window object for a Window or raw handle."""
        return window.handle if isinstance(window, Window) else window

    @staticmethod
    def _unreadable(handle, exc):
        """The `WindowNotFound` for a handle this backend could not read.

        Two different failures used to share one sentence. A window that has
        been destroyed makes Xlib raise, and "window is gone" is exactly
        right for it. A handle from *another backend's* namespace -- a KWin
        UUID string, a GNOME Shell stable_sequence integer -- is not a
        window object at all, so the failure is an `AttributeError` for the
        Xlib method that does not exist on it, and calling that "window is
        gone" described a window that was on screen the whole time while
        leaking python-xlib's own type error into the message.

        Measured live on KDE Wayland with a composite of kwinevents + x11:
        `screenshot(window=...)` on a native Wayland window reported
        "window is gone: 'str' object has no attribute 'get_geometry'".
        The window was open; x11 simply cannot see a Wayland client, which
        is what this now says.
        """
        if isinstance(exc, AttributeError):
            return WindowNotFound(
                f"not an X11 window handle ({type(handle).__name__}): a "
                f"Window another backend issued cannot be read here, and on "
                f"a Wayland session X11 does not see native Wayland windows "
                f"at all"
            )
        if X11Backend._refused_not_gone(exc):
            # The server answered *about* the window, so it exists. Only
            # BadWindow and BadDrawable say the id names nothing; BadMatch,
            # BadAccess and the rest are a request the server would not
            # carry out on a window that is still there. All of them used
            # to read "window is gone" -- measured live, a minimized
            # window's refused SetInputFocus was reported as a window that
            # had closed while it sat in `windows()` the whole time.
            return PyGUITestError(
                f"the X server refused the request on a window that still exists: {exc}"
            )
        return WindowNotFound(f"window is gone: {exc}")

    @staticmethod
    def _refused_not_gone(exc):
        """Whether `exc` is an X error other than the two that mean "no such window"."""
        try:
            from Xlib import error
        except ImportError:  # pragma: no cover - this module needs python-xlib
            return False
        return isinstance(exc, error.XError) and not isinstance(
            exc, (error.BadWindow, error.BadDrawable)
        )

    @contextlib.contextmanager
    def _controlling(self, handle):
        """Type a control call's failure the way the read paths already do.

        Yields an error handler the caller passes as `onerror=` to every
        request it makes, because catching an exception is not enough on
        these paths. `ConfigureWindow`, `ChangeProperty`, `UnmapWindow` and
        `SetInputFocus` expect no reply, so python-xlib cannot raise at the
        call site: the server's `BadWindow` arrives later and the default
        handler *prints* it. Measured on a private Xvfb against a window
        destroyed a moment earlier -- `lower_window`, `set_window_title`,
        `minimize_window` and `activate_window` each returned with no error
        while "X protocol error: BadWindow" went to stderr, which is the
        silent success this whole release is about. With a handler passed per
        request and a sync to flush them, the error reaches the caller.

        `_unreadable` covered every path that *reads* a window -- geometry,
        viewability, maximized state, capture -- and none of the ones that
        act on it. So the same foreign handle raised a typed `WindowNotFound`
        from `geometry()` and a bare `AttributeError` from `move_window()`,
        which no caller catching `PyGUITestError` can see coming. The
        asymmetry was invisible while a composite only ever handed this
        backend its own windows; it is reachable wherever a member that
        cannot place windows is the one listing them, which on a COSMIC or
        niri session with Xwayland is now the normal case.

        Wrapping the whole Xlib exchange rather than one call, and `Exception`
        rather than `AttributeError`, because that is exactly what the read
        paths do: `_unreadable` is what decides which of the two failures it
        was, so a destroyed window still reads "window is gone" and only a
        handle from another namespace gets the longer answer.

        The handler has to *claim* the error by returning something true.
        python-xlib's `parse_error_response` reads a falsy return as "this
        handler did not deal with it" and hands the error on to the default
        handler, which is the one that prints -- so a handler built as
        `lambda error, request=None: collected.append(error)` collected the
        error, let it be raised as a typed failure, and still had
        "X protocol error: BadWindow" written to stderr behind it. Measured
        on a live Xvfb against a window destroyed a moment earlier, which is
        the same probe that found this path silent in the first place.
        """
        collected = []

        def claim(error, _request=None):
            """Collect an asynchronous error and tell python-xlib it is ours.

            The second argument is the request the error belongs to, which
            python-xlib passes positionally and this has no use for -- the
            handler is per-request already, so there is nothing to tell
            apart.
            """
            collected.append(error)
            return True

        try:
            yield claim
        except Exception as exc:
            raise self._unreadable(handle, exc) from exc
        # Flush, so an error for a request already sent is delivered before
        # this returns. The methods below used to sync after the block for
        # the same round trip, so this costs nothing extra.
        with contextlib.suppress(Exception):
            self._display.sync()
        if collected:
            raise self._unreadable(handle, collected[0])

    def _advertises(self, *messages, screen=None):
        """Whether the running manager lists every one of `messages`.

        `_has_window_manager` answers "is there a manager". This answers the
        question after it -- "does that manager honor the message this
        operation sends" -- and the two differ on exactly the sessions where
        the first is least informative. Measured live: COSMIC's
        `Smithay X WM` and niri's `xwayland-satellite` both pass the
        handshake, and `_NET_SUPPORTED` on each lists `_NET_WM_STATE` but
        neither `_NET_MOVERESIZE_WINDOW` nor `_NET_CLOSE_WINDOW`. A
        `move_window` against an Xwayland window on COSMIC returned success
        and left the window where it was; a raw `configure` was ignored too,
        so it is the session's answer rather than a message-format mistake.
        Mutter/Muffin on a real X11 session advertises all five of these among
        its 84 hints, so nothing is withheld where the manager really manages.

        EWMH requires a compliant manager to list every hint it supports in
        this property, so an absent entry is the manager's own statement
        rather than an inference. An absent or unreadable property is read the
        way the handshake reads a failure, and for the same reason: of the two
        possible wrong answers, claiming an operation that silently does
        nothing is the one a caller cannot recover from. A manager that
        honors a message it does not advertise loses the operation here and
        refuses by name, which is the recoverable error.

        **Measured, because the obvious implementation was a real cost.**
        `capabilities` is read on every dispatched call --
        `CompositeBackend._delegate` asks `_window_family_provider`, which
        reads every member's set -- so what this does per call lands on every
        click. Written as one property read plus one `intern_atom` per name,
        it cost 0.79 ms against a live X server where the whole of
        `capabilities` had cost 0.12 ms, and `pointer_position()` went from
        0.13 ms to 0.53 ms. python-xlib does not cache interned atoms: each
        name was a 0.045 ms round trip, and the property itself 0.136 ms,
        three times over for the three groups.

        So the atom numbers are interned once for the life of the connection
        (they cannot change on it) and the property is read at most once a
        second. The hints a manager supports cannot change without the
        manager being replaced, which is a different event from the one
        `_has_window_manager` guards against -- that stays live and unached,
        because a manager *starting* against a bare server is exactly the
        case it exists to notice. A replacement is picked up within the
        second, and the names are compared as numbers rather than named back:
        a real `_NET_SUPPORTED` runs to dozens of entries and
        `get_atom_name` would be a round trip each.

        `screen` names the root to read the advertisement off, for a caller
        acting on one particular window; None is the default screen, which
        is what `capabilities` asks for. See `_advertised_messages`.
        """
        advertised = self._advertised_messages(screen)
        if advertised is None:
            return False
        if self._wm_atoms is None:
            try:
                self._wm_atoms = {
                    name: self._display.intern_atom(name)
                    for name in (
                        _MOVERESIZE_MESSAGE,
                        *_MAXIMIZE_MESSAGES,
                        _CLOSE_MESSAGE,
                        _ACTIVATE_MESSAGE,
                    )
                }
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                return False
        return all(self._wm_atoms.get(name) in advertised for name in messages)

    _ADVERTISED_TTL = 1.0
    """How long a `_NET_SUPPORTED` read is reused. See `_advertises`."""

    def _advertised_messages(self, screen=None):
        """The atoms `screen`'s manager advertises, re-read once a second.

        None when the property is absent or unreadable, which `_advertises`
        turns into a refusal -- see its docstring for why that direction is
        the safe one.

        Per screen, and cached per screen. `_NET_SUPPORTED` lives on a root
        window and a display can have several, each with its own manager
        advertising its own hints; read off the default root alone, screen
        1's restore was gated on screen 0's manager. `screen` of None is
        the default screen, which is the scope `capabilities` has.
        """
        if screen is None:
            screen = self._display.get_default_screen()
        now = time.monotonic()
        read_at = self._advertised_at.get(screen)
        if read_at is not None and now - read_at < self._ADVERTISED_TTL:
            return self._advertised[screen]
        try:
            root = self._display.screen(screen).root
            prop = root.get_full_property(
                self._display.intern_atom("_NET_SUPPORTED"), self._X.AnyPropertyType
            )
            self._advertised[screen] = None if prop is None else set(prop.value)
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            self._advertised[screen] = None
        self._advertised_at[screen] = now
        return self._advertised[screen]

    def _frame_extents(self, handle):
        """The shadow a client draws around its own visible window, or None.

        `(left, right, top, bottom)` from the window's `_GTK_FRAME_EXTENTS`
        -- the property a client-side-decorated GTK3 or GTK4 toplevel sets
        under a compositing manager to say how much of its X window is
        translucent shadow rather than window. The window manager treats
        everything inside those margins as the window: that is the
        rectangle it snaps, tiles, constrains to the work area and reports
        as the frame, and what the user sees as the window's edge. None
        for a window that sets no such property, or one whose four values
        are all zero or not all non-negative (nothing to subtract, or
        nothing to trust).

        Measured on GhostBSD's marco with the GTK4 torture fixture: the X
        window `(0, 28, 1024, 716)` on a 1024x768 screen carries
        `[30, 30, 24, 41]`, and the window the user sees -- its header bar's
        top edge at y=52, its content 964 wide -- is exactly the X window
        with those taken off, and exactly the 964x651 the toolkit's own
        accessible frame reports for itself.
        """
        try:
            atom = self._display.intern_atom("_GTK_FRAME_EXTENTS")
            prop = handle.get_full_property(atom, self._X.AnyPropertyType)
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return None
        if prop is None or len(prop.value) < 4:
            return None
        try:
            extents = tuple(int(v) for v in prop.value[:4])
        except (TypeError, ValueError):
            return None
        if min(extents) < 0 or not any(extents):
            return None
        return extents

    @staticmethod
    def _inside_extents(x, y, width, height, extents):
        """The rectangle with its `_frame_extents` margin taken off.

        Unchanged when there is no margin, and unchanged when the margin
        would leave nothing: a window shrunk below its own declared
        shadow (a client mid-unmap, a stale property) is reported whole
        rather than as a negative or empty rectangle. `geometry()` and a
        `window=` capture both go through here so the window one reports
        is the window the other reads.
        """
        if extents is None:
            return (x, y, width, height)
        left, right, top, bottom = extents
        if width <= left + right or height <= top + bottom:
            return (x, y, width, height)
        return (x + left, y + top, width - left - right, height - top - bottom)

    def geometry(self, window):
        """A window's (x, y, width, height), in screen (root) coordinates.

        The rectangle is the window the user sees. An X11 client that draws
        its own decorations under a compositing manager -- a GTK3 or GTK4
        toplevel with a header bar -- makes its X window bigger than that
        by a translucent shadow margin on every side, and declares the
        margin in `_GTK_FRAME_EXTENTS` so the window manager can treat the
        inside as the window; so does this (`_frame_extents`), which is
        also what every Wayland backend reports, since a compositor answers
        with the client's declared window geometry, shadow excluded, and
        what `move_window`/`resize_window` and a `window=` capture then
        agree with. Before 2026-11-04 the raw X window was reported, and
        the element placement built on it (`AtspiBackend`, for a toolkit
        that publishes no screen position of its own) read the 65px of
        shadow in the height as a server-side titlebar and put every
        control of the GTK4 torture fixture 10px too low on marco --
        measured by a screenshot against the placed rectangle.

        get_geometry() alone reports position relative to the window's
        *parent*, which under any reparenting window manager is the
        decoration frame the WM inserted -- not the screen. XTranslateCoordinates
        is what the legacy GetWindowPos used to fix this, so the origin is
        translated to the root window here rather than trusting get_geometry
        directly.

        The direction of that translation is the whole of it, and it used to
        be backwards. `w.translate_coords(src, x, y)` in python-xlib sends
        `src_wid=src, dst_wid=w`, so calling it on the *handle* with the root
        as source asks where the root's origin is in the window's coordinates
        -- which is (-x, -y), the negation of the wanted answer. It has to be
        called on the root with the handle as source.

        That was invisible for as long as every window checked sat at (0, 0),
        where a negation cannot be seen. It is also, in all likelihood, the
        real cause of what was recorded here as a Mutter/XWayland quirk:
        "geometry() can return a position wildly off from where the window is
        actually rendered, while move_window still moves it correctly".
        Negated coordinates are wildly off, only the read-back is affected,
        and it reproduces with no compositor in sight -- caught on a bare Xvfb
        with two windows, one at the origin and one at (600, 400), where the
        second read back as (-600, -400).
        """
        self.require(Capability.WINDOW_GEOMETRY)
        handle = self._handle(window)
        try:
            geom = handle.get_geometry()
            origin = geom.root.translate_coords(handle, 0, 0)
        except Exception as exc:
            raise self._unreadable(handle, exc) from exc
        return self._inside_extents(
            origin.x,
            origin.y,
            geom.width,
            geom.height,
            self._frame_extents(handle),
        )

    _MOVERESIZE_GRAVITY_STATIC = 10
    """Position the window's own top-left corner exactly at (x, y),
    decorations included, regardless of their size -- see _moveresize."""

    _MOVERESIZE_SOURCE_PAGER = 2 << 12
    """Source indication 2 -- "pager or taskbar", i.e. a direct user action.

    Bits 12-15 of `data.l[0]` carry it. Source 1 means "the application
    itself", and EWMH §9.11 explicitly permits a window manager to treat
    that differently from a request made on a user's behalf: an unsolicited
    application reposition is the kind of thing a manager may demote,
    reorder or ignore outright. This package is the user's hand here, which
    is the same reasoning `close_window` and `maximize_window` already
    spell out for sending 2 -- `_moveresize` was the one request in this
    file still claiming to be the application.
    """

    def _moveresize(self, window, x=None, y=None, width=None, height=None):
        """Send _NET_MOVERESIZE_WINDOW: move and/or resize in screen coordinates.

        A raw ConfigureWindow request -- what move_window/resize_window used
        before this -- sets position relative to whatever the window manager
        reparented the client under, not the screen; that mismatch is exactly
        why geometry() has to translate through the root to report a sane
        value, and why plain configure() here silently moved windows to the
        wrong place. StaticGravity (see the EWMH spec's rationale for this
        message) sidesteps needing to know the decoration size at all: the
        window manager is required to honor this message like a
        ConfigureRequest, but positioned by the client window's own corner.
        Only the values that are not None are included in the request, so a
        pure move leaves size alone and a pure resize leaves position alone.

        The window manager is what acts on this, so there has to be one: with
        nothing listening, measured on a bare Xvfb with no manager running,
        both calls do nothing at all -- no error and no change in geometry --
        while WINDOW_PLACEMENT and WINDOW_RESIZE stay declared. And a request
        that arrives before the manager has finished placing a newly mapped
        window is lost to that placement, which is why move_window's docstring
        says to wait for `is_window_viewable` first.

        The corner StaticGravity positions is the X window's own, and for a
        client that draws its shadow inside its X window that corner sits
        a `_GTK_FRAME_EXTENTS` margin outside the window the user sees --
        the one `geometry()` reports. The request is shifted and widened by
        that margin, so `move_window(x, y)` puts the visible corner at
        `(x, y)`, `resize_window(w, h)` makes the visible window `w` by
        `h`, and each reads back through `geometry()` as asked.

        The coordinates are masked to 32-bit two's complement on the way
        into the message, which is not cosmetic. EWMH's x and y are signed
        -- a window parked off the left edge of the screen has a negative
        x, and so does every destination inside the shadow margin above,
        which makes `move_window(w, 0, 0)` on a client-side-decorated GTK
        window ask for `(-left, -top)`. python-xlib builds a format-32
        ClientMessage payload with `array('I')` though, which is
        *unsigned*: measured against a live Xvfb, the construction raised
        `OverflowError: can't convert negative value to unsigned int`
        before any request was sent, `_controlling` collected it as an
        Xlib failure, and the caller was told `WindowNotFound: window is
        gone` about a window that was mapped and on screen. The masked
        value is the same 32 bits a signed field carries on the wire, so
        the window manager reads back exactly the number asked for.
        """
        handle = self._handle(window)
        extents = self._frame_extents(handle)
        if extents is not None:
            left, right, top, bottom = extents
            if x is not None:
                x -= left
            if y is not None:
                y -= top
            if width is not None:
                width += left + right
            if height is not None:
                height += top + bottom
        flags = self._MOVERESIZE_GRAVITY_STATIC | self._MOVERESIZE_SOURCE_PAGER
        values = [0, 0, 0, 0]
        for i, value in enumerate((x, y, width, height)):
            if value is not None:
                flags |= 1 << (8 + i)
                values[i] = value & 0xFFFFFFFF
        atom = self._display.intern_atom("_NET_MOVERESIZE_WINDOW")
        # The handle is read *before* the message is built, and both inside
        # the wrapper: python-xlib packs `ClientMessage.window` as an integer
        # during construction, so a foreign string handle raises struct.error
        # there -- ahead of any Xlib call, and reported as "window is gone"
        # rather than for what it is. `get_geometry` is the probe that names
        # it correctly, so it has to come first. See `_controlling`.
        with self._controlling(handle) as onerror:
            root = handle.get_geometry().root
            message = self._xevent.ClientMessage(
                window=handle, client_type=atom, data=(32, [flags] + values)
            )
            root.send_event(
                message,
                event_mask=self._X.SubstructureRedirectMask
                | self._X.SubstructureNotifyMask,
                onerror=onerror,
            )

    def move_window(self, window, x, y):
        """Move a window's top-left corner to (x, y), in screen coordinates.

        The window manager does the moving, so this needs one running -- see
        `_moveresize` for what that costs, and for why a move issued before a
        newly mapped window has been placed goes nowhere.
        """
        self.require(Capability.WINDOW_PLACEMENT)
        self._moveresize(window, x=x, y=y)

    def resize_window(self, window, width, height):
        """Resize a window to `width` by `height`.

        The same `_NET_MOVERESIZE_WINDOW` route as move_window, including what
        that costs: nothing happens without a window manager.
        """
        self.require(Capability.WINDOW_RESIZE)
        self._moveresize(window, width=width, height=height)

    def activate_window(self, window):
        """Raise a window and give it input focus.

        A minimized window is refused by name, the way the Windows backend
        refuses one: the X server gives input focus only to a viewable
        window, so this call cannot bring one back, and the two ways it
        used to fail said nothing true. Where the manager iconifies by
        unmapping, `SetInputFocus` answered BadMatch and that was reported
        as "window is gone" about a window still listed; where it does
        not unmap, the raise and the focus were both accepted and the
        window stayed iconified with no error at all. Both measured live.
        `_hidden` is the same three-signal read `is_window_viewable`
        uses, so the refusal and that answer cannot disagree.
        """
        self.require(Capability.WINDOW_ACTIVATE)
        handle = self._handle(window)
        with self._controlling(handle) as onerror:
            hidden = self._hidden(handle)
            if not hidden:
                handle.configure(stack_mode=self._X.Above, onerror=onerror)
                handle.set_input_focus(
                    self._X.RevertToParent, self._X.CurrentTime, onerror=onerror
                )
        if hidden:
            raise PyGUITestError(
                f"{window!r} was not activated because it is minimized or "
                "otherwise not on screen, and X11 gives input focus only to "
                "a viewable window; restore it first with "
                "minimize_window(window, False)"
            )

    def lower_window(self, window):
        """Replaces LowerWindow -- no foreign-toplevel protocol offers this."""
        self.require(Capability.WINDOW_LOWER)
        handle = self._handle(window)
        with self._controlling(handle) as onerror:
            handle.configure(stack_mode=self._X.Below, onerror=onerror)

    def set_window_title(self, window, title):
        """Replaces SetWindowName. Impersonation is possible under X11."""
        self.require(Capability.WINDOW_TITLE_SET)
        handle = self._handle(window)
        with self._controlling(handle) as onerror:
            handle.set_wm_name(title, onerror=onerror)

    _ICONIC_STATE = 3
    """ICCCM's IconicState, the value `WM_CHANGE_STATE` asks a manager for."""

    def _manager_request(self, handle, message, values):
        """Send one ClientMessage about `handle` to the root, for the manager.

        The shape `minimize_window` needs twice over -- `WM_CHANGE_STATE`
        to iconify, `_NET_ACTIVE_WINDOW` to restore -- and the same one
        `_moveresize`, `maximize_window` and `close_window` each write out
        inline. Factored for the two directions of the one method this
        release had to change, rather than retrofitted onto those three:
        they work, no measurement implicates them, and moving them would
        make this diff wider than the regressions it answers.

        The handle is read before the message is built and both are inside
        the wrapper, for the reason `_moveresize` spells out: ClientMessage
        packs `window` during construction, so a foreign handle has to be
        named by an Xlib call first or python-xlib raises `struct.error`
        before anything that would have typed the failure runs.
        """
        atom = self._atom(message)
        with self._controlling(handle) as onerror:
            root = handle.get_geometry().root
            event = self._xevent.ClientMessage(
                window=handle,
                client_type=atom,
                data=(32, values),
            )
            root.send_event(
                event,
                event_mask=self._X.SubstructureRedirectMask
                | self._X.SubstructureNotifyMask,
                onerror=onerror,
            )

    def minimize_window(self, window, minimized=True):
        """Iconify a window, or map it again when `minimized` is False.

        Through ICCCM's `WM_CHANGE_STATE` where a window manager is
        running, because unmapping a managed window is not an iconify at
        all -- it is a *withdraw*. ICCCM 4.1.4 gives the two requests
        different meanings and managers act accordingly: a withdrawn window
        comes off `_NET_CLIENT_LIST_STACKING` entirely, which takes it out
        of `windows()` and leaves this method's own restore with no window
        to find. The iconified window stays listed, which is what makes
        `minimize_window(w, minimized=False)` reachable, and is also why
        `_managed` declines to filter the manager's list by map state.

        `WM_CHANGE_STATE` is ICCCM rather than EWMH, so it is not something
        `_NET_SUPPORTED` lists and `_advertises` cannot be asked about it;
        every manager that implements ICCCM at all implements this, which is
        the same assumption `windows()` makes of `WM_STATE`.

        The unmap stays for a display with no manager, and that is what
        keeps WINDOW_MINIMIZE out of `_NEEDS_WINDOW_MANAGER`: with nothing
        listening a ClientMessage goes nowhere and nothing errors -- the
        trap `_moveresize` measured on a bare Xvfb -- while an `unmap` is
        the server's own request and takes the window off the screen with
        no manager involved.

        Restoring asks the manager too, through EWMH's
        `_NET_ACTIVE_WINDOW`, and that is a correction rather than a
        choice. It was a MapWindow request on both paths, on the ICCCM
        reading that a client leaves Iconic by asking for its window to be
        mapped -- true, and useless against a manager that never unmapped
        the window, because the X protocol defines MapWindow on an
        already-mapped window as having no effect. No `MapRequest` is
        generated, the manager hears nothing, and the window stays
        iconified. Measured live on Mint under Muffin: `WM_STATE` did not
        budge off Iconic, and neither did `activate_window`'s raw
        `configure` plus `set_input_focus` move it. `_NET_ACTIVE_WINDOW`
        took it back to Normal on Muffin *and* on metacity, which does
        unmap -- one route for both shapes, since EWMH has a manager
        un-iconify a window it is asked to activate.

        The practical weight of that: 0.34.0 could restore a window
        because it had *withdrawn* it, at the cost of the window
        disappearing from `windows()` in the meantime; iconifying without
        fixing the restore traded a listed window nobody could bring back
        for an unlisted one that could be. Both halves are needed, and
        this is the second.

        Gated on `_advertises` **about the window's own screen**, the same
        correction `_manages_screen` needed one paragraph of this method
        earlier: read off the default root, the advertisement answered for
        screen 0's manager, so a screen-1 window under a manager that does
        list `_NET_ACTIVE_WINDOW` took the `map()` fallback instead -- and
        on a manager that iconifies without unmapping, `map()` on a mapped
        window is defined to do nothing, which left the window minimized
        with no way back. The screen is resolved once here and handed to
        both gates; `_screen_number_of` is a `query_tree` round trip.

        This is the release's own rule applied to the message it adds: a
        manager that does not list `_NET_ACTIVE_WINDOW` is taken at its
        word and the restore refuses by name, rather than sending a
        request that would silently do nothing. The refusal is raised
        here rather than taken out of
        `capabilities`, because it applies to this one direction -- the
        iconify half is the ICCCM request two paragraphs up, which no
        amount of `_NET_SUPPORTED` describes, so WINDOW_MINIMIZE stays out
        of `_NEEDS_WINDOW_MANAGER` and withholding it would withdraw an
        operation that still works.

        `activate_window` deliberately does not share this route. It is
        documented as working with no manager at all, which is what keeps
        it out of `_NEEDS_WINDOW_MANAGER`, and `_NET_ACTIVE_WINDOW` would
        make it manager-dependent -- a different operation's contract, and
        not one these regressions asked to change. The two share
        `_manager_request`'s mechanics and nothing else.
        """
        self.require(Capability.WINDOW_MINIMIZE)
        handle = self._handle(window)
        screen = self._screen_number_of(handle)
        if self._manages_screen(handle, screen):
            if minimized:
                self._manager_request(
                    handle, _CHANGE_STATE_MESSAGE, [self._ICONIC_STATE, 0, 0, 0, 0]
                )
                return
            if not self._advertises(_ACTIVATE_MESSAGE, screen=screen):
                # Falling back to the map rather than refusing, because
                # refusing here would be a trap of this release's own
                # making: the iconify above is ICCCM's `WM_CHANGE_STATE`,
                # which no `_NET_SUPPORTED` entry describes and which is
                # therefore never withheld -- so a manager that iconifies
                # but lists no `_NET_ACTIVE_WINDOW` would let a caller
                # minimize a window and then be told it cannot be
                # restored, with nothing else offering to. The map is what
                # 0.34.0 sent and it is right for every manager that
                # iconifies by unmapping (metacity, measured); on one that
                # does not unmap it is a protocol no-op, which is no worse
                # than the refusal and is the case Mutter and Muffin never
                # reach, both listing the hint (84 and 76 entries measured
                # on Omarchy and Mint). Gating the *iconify* on an EWMH
                # hint it does not use would be the other way to even this
                # up, and would withhold a working ICCCM request over an
                # unrelated advertisement.
                with self._controlling(handle) as onerror:
                    handle.map(onerror=onerror)
                return
            # `data.l[0]` is EWMH's source indication -- 2, "direct user
            # action", the same value `close_window` and `maximize_window`
            # send -- `l[1]` the timestamp, `l[2]` the requestor's own
            # currently-active window, which this has none of.
            self._manager_request(
                handle, _ACTIVATE_MESSAGE, [2, self._X.CurrentTime, 0, 0, 0]
            )
            return
        with self._controlling(handle) as onerror:
            if minimized:
                handle.unmap(onerror=onerror)
            else:
                handle.map(onerror=onerror)

    def maximize_window(self, window, maximized=True):
        """Maximize or restore a window, via `_NET_WM_STATE`.

        One ClientMessage carrying both `_NET_WM_STATE_MAXIMIZED_VERT` and
        `_NET_WM_STATE_MAXIMIZED_HORZ` -- EWMH lets a message name two
        properties exactly so that a maximize is one request rather than
        two half-maximized intermediate states. Routed through the manager
        like `_moveresize` and `close_window`, since the maximized frame is
        the manager's to grant.

        `data.l[0]` is the action (1 add, 0 remove), `l[3]` the same
        source-indication 2 ("direct user action") `close_window` sends.

        The manager does the maximizing, so this inherits `_moveresize`'s
        no-manager trap: on a bare Xvfb with no window manager the request
        goes nowhere, nothing errors, and `is_window_maximized` keeps
        answering False.
        """
        self.require(Capability.WINDOW_MAXIMIZE)
        handle = self._handle(window)
        action = 1 if maximized else 0
        vert = self._display.intern_atom("_NET_WM_STATE_MAXIMIZED_VERT")
        horz = self._display.intern_atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        with self._controlling(handle) as onerror:
            root = handle.get_geometry().root
            message = self._xevent.ClientMessage(
                window=handle,
                client_type=self._display.intern_atom("_NET_WM_STATE"),
                data=(32, [action, vert, horz, 2, 0]),
            )
            root.send_event(
                message,
                event_mask=self._X.SubstructureRedirectMask
                | self._X.SubstructureNotifyMask,
                onerror=onerror,
            )

    def is_window_maximized(self, window):
        """Whether both maximized atoms are in the window's `_NET_WM_STATE`.

        Both, not either: a half-maximized (tiled-to-one-edge) window
        carries exactly one of the pair, and calling that "maximized" would
        report a state `maximize_window` never set. A window with no
        `_NET_WM_STATE` property at all is simply not maximized.
        """
        self.require(Capability.WINDOW_MAXIMIZE)
        handle = self._handle(window)
        atom = self._display.intern_atom("_NET_WM_STATE")
        try:
            prop = handle.get_full_property(atom, self._X.AnyPropertyType)
        except Exception as exc:  # the same idiom is_window_viewable uses
            raise self._unreadable(handle, exc) from exc
        if prop is None:
            return False
        states = set(prop.value)
        vert = self._display.intern_atom("_NET_WM_STATE_MAXIMIZED_VERT")
        horz = self._display.intern_atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        return vert in states and horz in states

    def close_window(self, window):
        """Ask the window manager to close a window, via `_NET_CLOSE_WINDOW`.

        The EWMH route rather than `XDestroyWindow`: the manager forwards it
        to the client as an ordinary `WM_DELETE_WINDOW`, so the application
        keeps its say -- an editor with unsaved work answers with its "Save
        changes?" dialog instead of dying, which is the whole reason this
        operation exists apart from killing the process. Sent to the root
        with the same event mask `_moveresize` uses, since both are requests
        *to the manager* about a window rather than to the window itself.

        `data.l[1]` is 2, "direct user action" -- EWMH's spec for pagers and
        for tools acting on the user's behalf, and the value that entitles
        the request to be honored now rather than demoted the way managers
        may demote an application's own unsolicited request (source 1).
        """
        self.require(Capability.WINDOW_CLOSE)
        handle = self._handle(window)
        atom = self._display.intern_atom("_NET_CLOSE_WINDOW")
        with self._controlling(handle) as onerror:
            root = handle.get_geometry().root
            message = self._xevent.ClientMessage(
                window=handle,
                client_type=atom,
                data=(32, [self._X.CurrentTime, 2, 0, 0, 0]),
            )
            root.send_event(
                message,
                event_mask=self._X.SubstructureRedirectMask
                | self._X.SubstructureNotifyMask,
                onerror=onerror,
            )

    def _font_cursor(self, shape):
        """Build a cursor from the standard "cursor" font, cached by shape.

        Mirrors XCreateFontCursor: the glyph at `shape` is the image and the
        one after it is the mask, which is how the XC_* constants are laid
        out. Those constants are the same values X11::GUITest exports.

        Cached rather than built fresh per call: is_window_cursor() is a
        query a caller may run repeatedly, and there are only a couple of
        hundred distinct standard cursor shapes, so caching by shape bounds
        what would otherwise be one new server-side cursor object per call
        with none of them ever released.
        """
        if self._cursor_font is None:
            self._cursor_font = self._display.open_font("cursor")
        if shape not in self._cursors:
            self._cursors[shape] = self._cursor_font.create_glyph_cursor(
                self._cursor_font, shape, shape + 1, (0, 0, 0), (65535, 65535, 65535)
            )
        return self._cursors[shape]

    def is_window_cursor(self, window, shape):
        """Whether `window` is currently showing cursor `shape`.

        Replaces IsWindowCursor. Impossible on Wayland, where cursor shape is
        negotiated privately between client and compositor -- this is the one
        capability the audit found had no workaround there.

        Typed through `_unreadable` like every other read that takes a
        window, which this was the last one here not to be. A window
        destroyed before the question is asked leaked raw
        `Xlib.error.BadWindow` and a handle from another backend's namespace
        leaked `AttributeError: 'str' object has no attribute
        'xtest_compare_cursor'` -- both measured live, and neither visible
        to a caller catching `PyGUITestError`. The cursor is built outside
        the guard on purpose: a font the server cannot open is this
        installation's problem, not the window's, and calling it
        `WindowNotFound` would name the wrong thing.
        """
        self.require(Capability.WINDOW_CURSOR_QUERY)
        cursor = self._font_cursor(shape)
        handle = self._handle(window)
        try:
            return bool(handle.xtest_compare_cursor(cursor))
        except Exception as exc:
            raise self._unreadable(handle, exc) from exc

    def _toplevel_of(self, window):
        """The toplevel `window` is or sits inside, as `windows()` would list it.

        X input focus is a window, not necessarily a toplevel. GTK3 gives
        every toplevel a hidden 1x1 InputOnly child and sets keyboard focus
        on *that*, so `get_input_focus()` answers a window nothing lists --
        no title, no pid, no entry in the window manager's client list --
        and a caller comparing it with the dialog that plainly holds focus
        is told they differ. Measured live on GhostBSD's marco with Qt's
        native (GTK3) file chooser: focus sat on 0x4200008, an unnamed child
        of the listed 0x4200007 'Census File', while _NET_ACTIVE_WINDOW
        named the toplevel itself; `wait_window_focus(dialog)` therefore
        answered False for two seconds about a dialog the Escape that
        followed closed. Qt-drawn dialogs focus their toplevel directly and
        compared equal all along, which is why the Qt fixture's main window
        never showed this and its GTK-backed file, color and font dialogs
        all did.

        Climbs the tree to the nearest ancestor the window manager lists,
        or -- on a display with no `_NET_CLIENT_LIST_STACKING` to consult --
        to the child of the root, which is the toplevel wherever nothing
        reparents. A window with no such ancestor (the root itself, or a
        focused override-redirect popup no manager lists) is handed back as
        it is, and so is one whose ancestry cannot be read -- an ancestor
        destroyed mid-climb -- since the window focus is on is the one thing
        still known to be true.
        """
        try:
            tree = window.query_tree()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return window
        root = tree.root
        if root is None or window == root:
            return window
        listed = self._client_list(root)
        current = window
        # Bounded: a tree is finite, but a window destroyed mid-climb can
        # make query_tree answer about a recycled id forever.
        for _ in range(64):
            if listed is not None:
                if current in listed:
                    return current
            elif tree.parent == root:
                # The same client-selection rule `_toplevels` applies, and
                # it has to be the same one: under a reparenting manager the
                # child of the root is the *decoration frame*, while
                # `windows()` reports the `WM_STATE` client inside it. This
                # path returned the frame, so a focus comparison against a
                # listed window could never be equal -- which is the exact
                # failure this method exists to prevent, on the display that
                # publishes no `_NET_CLIENT_LIST_STACKING` to climb by.
                # `_wm_state_client` answers `current` itself where nothing
                # reparents, so the no-manager case is unchanged.
                return self._wm_state_client(current) or current
            parent = tree.parent
            if parent is None or (parent == root and listed is not None):
                # Reached the top without finding it on the manager's list:
                # not a managed window, so there is nothing truer to report
                # than the window focus is actually on.
                return window
            try:
                tree = parent.query_tree()
            except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
                return window
            current = parent
        return window

    def active_window(self):
        """The window holding input focus, or None per the base contract.

        get_input_focus().focus is ordinarily a window object, but can also
        be the PointerRoot or None X constants -- both plain integers, not
        window objects -- when nothing has taken focus explicitly. Wrapping
        either as a Window used to produce a handle to nothing, silently:
        _title()'s bare except swallowed the resulting AttributeError and
        returned "", so the caller got Window('') with no indication
        anything was wrong.

        The focused window is resolved to its toplevel first -- see
        `_toplevel_of` -- so that what comes back is a window `windows()`
        lists and `Window.__eq__` can match, rather than the focus-holding
        child a toolkit may have put underneath it.
        """
        self.require(Capability.WINDOW_STATE)
        focus = self._display.get_input_focus().focus
        if isinstance(focus, int):
            return None
        focus = self._toplevel_of(focus)
        # Carries the same identity fields as a listed window. Without them a
        # caller had to decide whether a window came from windows() or from
        # here before it could rely on `app_id` or `pid` being populated, and
        # nothing said so.
        return Window(
            handle=focus,
            backend=self,
            title=self._title(focus) or "",
            app_id=self._app_id(focus),
            pid=self._pid(focus),
        )

    def _atom(self, name):
        """`intern_atom`, memoized for the life of the connection.

        An atom's number cannot change on an open connection and
        python-xlib does not cache one: each name is a 0.045 ms round
        trip, measured in `_advertises`, which is where that cost was
        first paid for. Used by the reads that run once per window inside
        a loop -- `window_at` calls `_hidden` for every window it lists --
        rather than retrofitted across every `intern_atom` call site in
        this file, which would be a wider change than these two
        regressions needed and would move code no measurement implicates.
        """
        if name not in self._atoms:
            self._atoms[name] = self._display.intern_atom(name)
        return self._atoms[name]

    def _hidden(self, handle):
        """Whether a window is not showing, by every signal there is.

        Three of them, because no one of them is enough: which signals
        answer depends on how the window manager implements minimize, and
        the two implementations in the wild disagree about all but one.

        `map_state` is the X server's own answer and the only one that
        needs no manager at all. `IsUnmapped` is not on screen, and
        `IsUnviewable` is mapped underneath an unmapped ancestor, which is
        just as invisible -- so a manager that iconifies by unmapping the
        client is completely described by it. Measured live under metacity:
        an iconified window's client and frame both read `IsUnmapped`.

        A *compositing* manager need not unmap anything to hide a window,
        and Mutter does not. Measured live on Mint under Mutter (Muffin),
        with xwininfo and python-xlib agreeing: an iconified window
        answers `IsViewable` for the client and for its frame, unchanged
        from Normal through Iconic and back, while a screenshot of that
        same rectangle showed the wallpaper behind it. The only signals
        that moved were ICCCM's `WM_STATE`, Normal -> Iconic, and EWMH's
        `_NET_WM_STATE`, gaining `_NET_WM_STATE_HIDDEN`. Asking map state
        alone therefore called a minimized window viewable and let
        `window_at` name it where a click would have reached the desktop
        -- on GNOME's window manager, which is the largest X11 desktop
        there is, so this was the common case rather than an edge one.

        All three are consulted and any one of them hides the window. The
        two properties are not redundant either: ICCCM's Iconic means the
        user minimized it, `_NET_WM_STATE_HIDDEN` means it is not on
        screen for whatever reason, which also covers a shaded window.
        Muffin and metacity each set both, so neither is load-bearing
        alone on the managers measured -- they are read together because a
        manager is free to set one and not the other, and the cost of
        asking is one round trip.

        That cost is measured, since `window_at` runs this once per listed
        window. Against a live X server on the Muffin session, interleaved
        with the one-read version in a single process so scheduling drift
        lands on both: 0.044 ms a window for map state alone against
        0.094 ms for all three, so 0.050 ms added where the window is
        showing and nothing short-circuits. The `geometry()` call that
        follows it in the same loop costs 0.504 ms on the same windows, so
        this is a tenth of the read it sits beside, and a whole-desktop
        `window_at` over six windows went from 6.3 ms to 6.7 ms. A
        minimized window leaves before the third read. The atom numbers
        come from `_atom`, so none of the three is paying to intern a name
        more than once per connection.

        The map-state read is the existence probe and is left to raise:
        a window that has gone cannot be reported on, which is what
        `is_window_viewable`'s typed refusal and `window_at`'s skip are
        each built on. The two property reads are guarded instead, because
        an unreadable property is not evidence of hiding -- it falls back
        to what map state already said, which is the direction `_managed`
        takes for the same reason.

        One helper rather than the question asked twice, so `window_at`
        and `is_window_viewable` cannot drift: they disagreed about the
        same window for one release, and `base.py` has them answering the
        same thing. COSMIC's `is_window_viewable` is literally "whether
        `window` is not minimized", which is the contract this restores
        for X11.
        """
        if handle.get_attributes().map_state != self._X.IsViewable:
            return True
        try:
            state = handle.get_full_property(
                self._atom("WM_STATE"), self._X.AnyPropertyType
            )
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            state = None
        if state is not None and list(state.value)[:1] == [self._ICONIC_STATE]:
            return True
        try:
            states = handle.get_full_property(
                self._atom("_NET_WM_STATE"), self._X.AnyPropertyType
            )
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return False
        return states is not None and self._atom(_HIDDEN_STATE) in set(states.value)

    def is_window_viewable(self, window):
        """Whether `window` is mapped and actually showing on screen.

        Replaces X11::GUITest's WaitWindowViewable poll target directly.
        Not XGetWindowAttributes' map_state alone, which is what this used
        to be: a window manager that composites hides a minimized window
        without unmapping it, so that read answered True for a window the
        user had minimized and could not see. See `_hidden` for the
        measurement and for the two properties consulted alongside it.
        """
        self.require(Capability.WINDOW_STATE)
        handle = self._handle(window)
        try:
            return not self._hidden(handle)
        except Exception as exc:
            raise self._unreadable(handle, exc) from exc

    # -- capture -----------------------------------------------------------
    #
    # GetImage returns a raw buffer whose layout is the *server's*, not a
    # format anyone can assume. Two things vary and both are read from the
    # connection rather than guessed: the visual's channel masks say which
    # bits are red, green and blue, and image_byte_order says whether a
    # pixel's bytes arrive most- or least-significant first. Hard-coding the
    # usual x86 answer (32bpp, BGRX, little-endian) would work on most
    # machines and silently swap the color channels on the rest.

    _MAX_REQUEST_ROWS = 64
    """Scanlines per GetImage request -- see _read_image."""

    def _visual_masks(self):
        """The root visual's (red, green, blue) bit masks.

        Walks the screen's advertised depths because python-xlib's Screen
        carries only the root visual's *id*, not the visual itself.
        """
        screen = self._display.screen()
        for depth in screen.allowed_depths:
            for visual in depth.visuals:
                if visual.visual_id == screen.root_visual:
                    return (visual.red_mask, visual.green_mask, visual.blue_mask)
        raise CapabilityUnsupported(
            Capability.SCREEN_CAPTURE,
            self.name,
            "the root visual is not among the screen's advertised depths, "
            "so its channel layout cannot be determined",
        )

    @staticmethod
    def _shift(mask):
        """How far right to shift a channel so its top bit lands at bit 7.

        Returns the shift and the bit width, so a channel narrower than 8
        bits (a 16-bit 5-6-5 visual) can be scaled up rather than left dark.
        """
        shift = 0
        while mask and not mask & 1:
            mask >>= 1
            shift += 1
        width = mask.bit_length()
        return shift, width

    def _read_image(self, drawable, x, y, width, height):
        """GetImage over a rectangle, in horizontal bands.

        One request for a whole screen would routinely exceed the X server's
        maximum request length -- the limit is on the *reply* too, and a 4K
        frame is ~33MB against a typical few-megabyte ceiling. python-xlib
        raises rather than splitting, so the read is banded here. The band
        height is a fixed small number rather than one computed from
        max_request_length: the latter is what the limit is nominally about,
        but servers and extensions disagree on how it applies to replies,
        and a conservative constant costs only a few extra round trips.
        """
        bands = []
        for top in range(0, height, self._MAX_REQUEST_ROWS):
            rows = min(self._MAX_REQUEST_ROWS, height - top)
            try:
                reply = drawable.get_image(
                    x, y + top, width, rows, self._X.ZPixmap, 0xFFFFFFFF
                )
            except Exception as exc:
                if self._refused_not_gone(exc):
                    # BadMatch is GetImage's answer for a rectangle that is
                    # not wholly viewable, which is a statement about the
                    # rectangle and not about the drawable having gone --
                    # see `_unreadable` for the same split.
                    raise CaptureRegionUnsupported(
                        f"the X server would not read those pixels: {exc}"
                    ) from exc
                raise WindowNotFound(f"cannot read pixels: {exc}") from exc
            data = reply.data
            bands.append(data if isinstance(data, bytes) else bytes(data))
        return b"".join(bands)

    # The four memory layouts that need no per-pixel arithmetic, keyed by
    # (bytes per pixel, MSBFirst). All four are the same visual -- 8 bits
    # each of red, green and blue in the usual masks -- seen through the
    # two byte orders. A pixel P with red at 0xFF0000 arrives LSBFirst as
    # B, G, R, X and MSBFirst as X, R, G, B, so which bytes to drop and
    # whether to swap is all that differs.
    _DIRECT_MASKS = (0xFF0000, 0x00FF00, 0x0000FF)
    _DIRECT_LAYOUTS: ClassVar = {
        (4, False): "BGRX",
        (4, True): "XRGB",
        (3, False): "BGR",
        (3, True): "RGB",
    }

    @staticmethod
    def _to_rgb_direct(row, layout):
        """Convert one scanline in a known layout, with no Python loop.

        Worth the special case by a wide margin: the general decoder shifts
        and masks every channel of every pixel in Python, which on a
        1920x1080 frame is six million operations and takes roughly twenty
        seconds. These slice assignments run in C and do the same frame in
        well under a tenth of a second. The general path stays for the
        visuals this does not cover.
        """
        if layout == "XRGB":
            del row[0::4]
            return bytes(row)
        if layout == "BGRX":
            del row[3::4]
        elif layout == "RGB":
            return bytes(row)
        blue = row[0::3]
        row[0::3] = row[2::3]
        row[2::3] = blue
        return bytes(row)

    def _to_rgb_rows(self, data, width, height):
        """Decode a ZPixmap buffer into per-scanline RGB bytes."""
        masks = self._visual_masks()
        big_endian = self._display.display.info.image_byte_order == 1
        stride = len(data) // height
        # X pads each scanline out to a whole number of words, so the row is
        # not always width * bytes-per-pixel. The padding is at most a few
        # bytes and the pixel size is a whole number, so integer division by
        # the width recovers the latter for any image wider than the padding.
        # One pixel of a 16-bit screen is narrower than that: two bytes of it
        # and two of padding, which is the one case the channel masks settle.
        bytes_per_pixel = max(1, stride // width)
        if width < 4 and max(masks) <= 0xFFFF:
            bytes_per_pixel = 2
        if bytes_per_pixel not in (2, 3, 4):
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE,
                self.name,
                f"{bytes_per_pixel * 8}-bit pixels are not supported; only "
                "16, 24 and 32-bit TrueColor visuals are decoded",
            )
        row_bytes = width * bytes_per_pixel
        layout = None
        if masks == self._DIRECT_MASKS:
            layout = self._DIRECT_LAYOUTS.get((bytes_per_pixel, big_endian))

        order: Literal["big", "little"] = "big" if big_endian else "little"
        channels = [self._shift(mask) for mask in masks]

        rows = []
        for row in range(height):
            start = row * stride
            raw = bytearray(data[start : start + row_bytes])
            if layout is not None:
                rows.append(self._to_rgb_direct(raw, layout))
                continue
            out = bytearray(width * 3)
            for column in range(width):
                offset = column * bytes_per_pixel
                pixel = int.from_bytes(raw[offset : offset + bytes_per_pixel], order)
                for channel, (shift, bits) in enumerate(channels):
                    value = (pixel >> shift) & ((1 << bits) - 1)
                    # Scale a narrow channel to a full byte by repeating its
                    # high bits, so 5-bit 31 becomes 255 rather than 248.
                    if bits < 8:
                        value = (value << (8 - bits)) | (value >> (2 * bits - 8))
                    elif bits > 8:
                        value >>= bits - 8
                    out[column * 3 + channel] = value & 0xFF
            rows.append(bytes(out))
        return rows

    def _drawable_size(self, drawable, window=None) -> tuple[int, int]:
        """The drawable's (width, height), asked of the server.

        Deliberately not `screen.width_in_pixels`. That comes from the
        connection *setup*, which the server sends once when the
        connection opens and never revises -- so after a RandR resize it
        reports the size the screen used to be. In a virtual machine
        whose guest resolution follows the host window, or on any desktop
        where a monitor is plugged in or a resolution changed after the
        process started, it is simply stale.

        Asking for a rectangle larger than the drawable is not a soft
        failure: GetImage answers BadMatch, which surfaced as
        "cannot read pixels: BadMatch" the first time this ran against a
        real X server. get_geometry() is a round trip to the server and
        always current.
        """
        try:
            geometry = drawable.get_geometry()
        except Exception as exc:
            if window is not None:
                raise self._unreadable(drawable, exc) from exc
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE,
                self.name,
                f"cannot read the root window's geometry: {exc}",
            ) from exc
        return (geometry.width, geometry.height)

    def _fit_within(self, region, bounds):
        """Fit a region into the drawable, refusing one genuinely outside.

        X requires the requested rectangle to lie entirely inside the
        drawable; anything else is BadMatch, an error that names none of
        the numbers involved and so says nothing about which side was
        wrong. The shared `fit_region` turns that into either a fitted
        rectangle (one pixel of covering overhang, the legitimate HiDPI
        edge case) or a ValueError with both rectangles in it. ValueError,
        not CapabilityUnsupported, on purpose: a bad region is the
        caller's geometry, not this installation's mechanism, and the
        composite's capture fallback caches mechanism failures for the
        whole session -- a typed capability error here would blacklist
        this backend over one stale rectangle.
        """
        limit_width, limit_height = bounds
        return fit_region(
            region,
            (limit_width, limit_height),
            "drawable (X refuses a GetImage that reaches outside it)",
        )

    def capture(self, window=None, path=None, region=None):
        """Screenshot the root window, one window, or one rectangle.

        With `window`, this reads that window's own drawable rather than
        the screen coordinates it occupies, so anything stacked on top of
        it is not in the image. The X server is only obliged to keep those
        pixels while the window is viewable, though: a minimized or
        unmapped window has no backing content unless the server has
        backing store enabled, and GetImage on one raises rather than
        returning a blank frame.

        "Its own pixels" is something a compositing manager provides, by
        having the server keep every window in off-screen storage. Without
        one a window's pixels exist only where it is showing on the
        screen, and the part under another window or past the screen edge
        exists nowhere. That case is refused with
        `CaptureRegionUnsupported`, naming which it was -- see
        `_require_retained_pixels` for what the server answered before
        this checked.

        The image is the window `geometry()` reports: a client that draws
        its shadow inside its own X window (`_frame_extents`) has that
        margin left out, so the PNG is the window the user sees and its
        size matches the geometry -- not a larger picture with a band of
        shadow pixels, drawn translucent over nothing, around it.

        Writes a PNG through this package's own encoder -- no image
        library and no screenshot tool involved, so this is the one capture
        path with nothing to install.
        """
        # Only the capability actually being used. Requiring
        # SCREEN_CAPTURE up front refused a per-window capture on the one
        # session that most needs it: under XWayland this backend drops
        # SCREEN_CAPTURE (the root is unreadable) while keeping
        # WINDOW_CAPTURE (an X11 client's own drawable is readable, and
        # measured to be), so window= was rejected for lacking a
        # capability it does not use.
        region = check_region(region, window)
        if window is not None:
            self.require(Capability.WINDOW_CAPTURE)
            drawable = self._handle(window)
        else:
            self.require(Capability.SCREEN_CAPTURE)
            drawable = self._display.screen().root
        bounds = self._drawable_size(drawable, window)

        if region is not None:
            x, y, width, height = self._fit_within(region, bounds)
        elif window is not None:
            # The window inside its shadow margin -- a sub-rectangle of the
            # drawable, so it cannot be out of bounds either.
            x, y, width, height = self._inside_extents(
                0, 0, *bounds, self._frame_extents(drawable)
            )
        else:
            # A whole-root capture is exactly the drawable's own rectangle,
            # which cannot be out of bounds.
            x, y = 0, 0
            width, height = bounds

        if window is not None:
            self._require_retained_pixels(drawable, (x, y, width, height), window)
        data = self._read_image(drawable, x, y, width, height)
        rows = self._to_rgb_rows(data, width, height)
        with capture_path(path) as out:
            return _png.write_rgb(out, width, height, rows)

    def _require_retained_pixels(self, drawable, rect, window):
        """Refuse a window capture whose pixels the server does not hold.

        Measured live with a window manager's compositing switched off: a
        window with another stacked over two thirds of it came back with
        that two thirds solid black and no error, and one hanging off the
        screen edge raised "window is gone" about a window that was
        plainly there. With compositing on, both captures were correct.
        The black is not a bug in the read -- an unredirected window has
        no storage of its own, so GetImage has nothing to return for the
        part of it that is not on the glass -- which makes it something
        to detect beforehand rather than repair afterwards.

        A compositing manager announces itself by owning the
        `_NET_WM_CM_S<n>` selection (EWMH), and with one running every
        toplevel is redirected and nothing here applies. So does XWayland,
        which redirects every toplevel itself whatever the Wayland
        compositor's X window manager claims. Otherwise the rectangle has
        to be inside the screen and under no viewable sibling stacked
        above the window's toplevel; `query_tree` lists a root's children
        bottom to top.

        `CaptureRegionUnsupported` rather than the base error: the
        mechanism is fine for every window that is showing, and the
        composite caches the base error for the session.
        """
        if self._is_xwayland:
            return
        with self._reading(drawable):
            tree = drawable.query_tree()
            root = tree.root
            screen = self._screen_number_of(drawable)
            selection = self._display.intern_atom(f"_NET_WM_CM_S{screen}")
            if self._display.get_selection_owner(selection):
                return
            x, y, width, height = rect
            origin = drawable.translate_coords(root, 0, 0)
            left, top = -origin.x + x, -origin.y + y
            bounds = root.get_geometry()
            toplevel = drawable
            while tree.parent is not None and tree.parent != root:
                toplevel = tree.parent
                tree = toplevel.query_tree()
            above = list(root.query_tree().children)
            above = above[above.index(toplevel) + 1 :] if toplevel in above else []
        if (
            left < 0
            or top < 0
            or left + width > bounds.width
            or top + height > bounds.height
        ):
            raise CaptureRegionUnsupported(
                f"{window!r} reaches past the edge of the screen and no "
                "compositing manager is running, so the X server holds no "
                "pixels for the part that is off screen; move the window "
                "fully onto the screen or turn compositing on"
            )
        for sibling in above:
            if self._covers(sibling, (left, top, width, height)):
                raise CaptureRegionUnsupported(
                    f"{window!r} is partly covered by another window and no "
                    "compositing manager is running, so the X server holds "
                    "no pixels for the covered part; activate the window "
                    "first or turn compositing on"
                )

    @contextlib.contextmanager
    def _reading(self, handle):
        """Type a failed read of `handle` the way `_unreadable` decides it."""
        try:
            yield
        except Exception as exc:
            raise self._unreadable(handle, exc) from exc

    def _covers(self, sibling, rect):
        """Whether a viewable `sibling` overlaps `rect`, in root coordinates.

        A sibling that cannot be read covers nothing: it closed between
        the listing and this read, which is ordinary.
        """
        left, top, width, height = rect
        try:
            attributes = sibling.get_attributes()
            if (
                attributes.map_state != self._X.IsViewable
                or attributes.win_class == self._X.InputOnly
            ):
                return False
            geometry = sibling.get_geometry()
        except Exception:  # noqa: BLE001 - best-effort; the failure is handled here, not propagated
            return False
        border = 2 * getattr(geometry, "border_width", 0)
        return (
            geometry.x < left + width
            and left < geometry.x + geometry.width + border
            and geometry.y < top + height
            and top < geometry.y + geometry.height + border
        )

    def window_at(self, x, y, screen=0):
        """The topmost window covering a screen coordinate, or None.

        Covering by `geometry()`'s rectangle -- the window the user sees --
        so a point in a client-drawn shadow margin is not inside that
        window, just as a click there would reach whatever is beneath.

        A window that is not showing is not under the point at all, however
        well its geometry fits. A minimized window is the case that matters:
        EWMH has it stay on `_NET_CLIENT_LIST_STACKING` -- deliberately, so
        `windows()` can still list it for a caller to restore, which
        `_managed`'s docstring spells out -- and it keeps answering the
        geometry it had when it was last on screen, so the topmost-match
        test below handed back an invisible window. Measured on a live X
        server, `window_at` named a minimized window stacked over a visible
        one.

        Decided by `_hidden`, which is the same question `is_window_viewable`
        asks and therefore has to be the same answer. It is not `map_state`
        alone: Mutter iconifies without unmapping, so that read left this
        naming a minimized window over bare desktop on the largest X11
        desktop there is -- measured, with an A/B whose two sides were
        byte-identical, which is how a check that looked right turned out to
        be inert. The read is guarded like the geometry read below it, and
        for the same reason: a window that has gone between the listing and
        this round trip cannot be confirmed on screen, and must not fail the
        hit test for every window that is still open.
        """
        self.require(Capability.WINDOW_AT_POINT)
        match = None
        for window in self.windows():
            handle = self._handle(window)
            try:
                if self._hidden(handle):
                    continue
            except Exception:  # noqa: BLE001,S112 - best-effort; the failure is handled here, not propagated
                continue
            try:
                rect = self.geometry(window)
            except WindowNotFound:
                # A window closing between the listing above and this
                # per-window read is ordinary -- one gone window unrelated
                # to the point asked about must not fail the whole hit
                # test for every other window still open.
                continue
            if rect_contains(rect, x, y):
                match = window
        return match
