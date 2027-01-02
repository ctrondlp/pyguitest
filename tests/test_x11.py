"""X11 backend tests against a stand-in python-xlib.

The architectural point under test: X11 serves the tier-6 capabilities that no
Wayland compositor can. The tier scale is a Wayland ceiling, not an absolute
one, and the capability set is how a caller discovers the difference.
"""

import array
import itertools
import os
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

from pyguitest.backends.base import Screen
from pyguitest.capabilities import Capability, Tier
from pyguitest.errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PyGUITestError,
    WindowNotFound,
)


class _AsyncErrors:
    """Delivers a scheduled X error the way a server does: after the fact.

    The requests the control paths send -- ConfigureWindow, ChangeProperty,
    UnmapWindow, SetInputFocus, SendEvent -- expect no reply, so a real
    server's `BadWindow` arrives later and python-xlib hands it to the
    per-request `onerror` handler, or prints it where there is none. A double
    that merely accepted the argument and ignored it would report these paths
    covered while no error ever arrived, which is how they came to report
    success on a window that had been destroyed. Setting `async_error` is how
    a test arranges the real thing.
    """

    async_error = None

    def _maybe_async_error(self, onerror):
        if self.async_error is None:
            return
        # python-xlib's own routing, from Xlib.protocol.display's
        # parse_error_response: the per-request handler's *return value*
        # decides whether the error has been dealt with, and a falsy one
        # sends it on to default_error_handler, which writes "X protocol
        # error" to stderr. A double that called the handler and ignored
        # what it answered reported this path covered while every failure
        # was still being printed -- measured on a live Xvfb, where
        # `lower_window` on a destroyed window raised the typed error *and*
        # leaked "X protocol error: BadWindow" to stderr.
        if onerror is None or not onerror(self.async_error, None):
            sys.stderr.write(f"X protocol error:\n{self.async_error}\n")


class _FakeRoot(_AsyncErrors):
    """Stands in for the root window's identity.

    Also carries send_event, so _NET_MOVERESIZE_WINDOW's ClientMessage can be
    captured and asserted on. Reset by FakeDisplay.__init__, since it is
    otherwise a module-level singleton shared across every test in this file.
    """

    # The root window is by definition the origin of screen coordinates, which
    # is what makes it the right window to translate *into*.
    _root_pos = (0, 0)

    def __init__(self):
        self.sent_events = []

    def send_event(self, event, event_mask=0, onerror=None):
        self._maybe_async_error(onerror)
        self.sent_events.append((event, event_mask))

    def translate_coords(self, src, x, y):
        """(x, y) in `src`'s space, expressed in root (screen) coordinates."""
        sx, sy = src._root_pos
        return types.SimpleNamespace(x=sx + x, y=sy + y)


_ROOT = _FakeRoot()

# The id of the window an EWMH manager keeps alive to answer
# `_NET_SUPPORTING_WM_CHECK`. Any value a test can recognise; what matters is
# that the root points at it and that it points at itself.
_WM_CHECK_ID = 0xDEAD

# What a compliant EWMH manager lists in `_NET_SUPPORTED`. The names rather
# than numeric atoms, because this fake's intern_atom is the identity -- see
# FakeDisplay. Mutter/Muffin advertises all of these on a real X11 session.
_WM_ADVERTISED = (
    "_NET_MOVERESIZE_WINDOW",
    "_NET_WM_STATE",
    "_NET_WM_STATE_MAXIMIZED_VERT",
    "_NET_WM_STATE_MAXIMIZED_HORZ",
    "_NET_CLOSE_WINDOW",
    # Measured present on both managers this was validated against:
    # Muffin lists it among 84 hints, metacity among 76.
    "_NET_ACTIVE_WINDOW",
)


class FakeClientMessage:
    """Stands in for Xlib.protocol.event.ClientMessage.

    Not a *plain* data holder, and that cost a bug: python-xlib 0.33
    serializes the event during construction and packs `window` as an
    integer, so a handle from another backend's namespace -- a KWin UUID
    string -- raises `struct.error` right here, before any code that was
    going to convert the failure into a typed error runs. A fake that
    accepted anything made that path look covered when it was not, which is
    the "fake written to the same understanding as the code" trap
    docs/validation.md names at the top. It refuses a non-integer window
    the way the library does.

    It packs the format-32 payload the same way too, and that cost the
    second bug on this path: python-xlib builds those five values with
    `array('I')`, which is *unsigned*, so a negative one raises
    `OverflowError` during construction -- again before any Xlib call.
    EWMH's `_NET_MOVERESIZE_WINDOW` carries a signed x and y, and a
    client-side-decorated window's `_GTK_FRAME_EXTENTS` subtraction turns
    `move_window(w, 0, 0)` into exactly that. Measured against a live Xvfb:
    `OverflowError: can't convert negative value to unsigned int`,
    collected by `_controlling` and reported as "window is gone" about a
    window that was on screen.
    """

    def __init__(self, window=None, client_type=None, data=None):
        # An Xlib window resource or a bare integer id, which is what the
        # library's own Window field packs. Anything else -- a KWin UUID
        # string, a GNOME Shell sequence wrapped in the wrong type -- is what
        # raises there, and what the backend has to have refused already.
        if window is not None and not isinstance(window, (int, FakeWindow)):
            # python-xlib's own message, from struct.pack.
            raise struct.error("required argument is not an integer")
        if data is not None:
            fmt, values = data
            if fmt == 32:
                # The library's own packing: Xlib.protocol.rq builds
                # format-32 ClientMessage data as an array of 'I'. Only the
                # integers are offered to it, because this fake interns an
                # atom as its own *name* (see FakeDisplay.intern_atom) and
                # the library would only ever have been handed a number.
                array.array("I", [v for v in values if isinstance(v, int)])
        self.window = window
        self.client_type = client_type
        self.data = data


class FakeWindow(_AsyncErrors):
    def __init__(
        self,
        name="",
        children=(),
        geom=(0, 0, 100, 100),
        root_pos=None,
        wm_class=None,
    ):
        self._name = name
        # (instance, class), as python-xlib returns it; None for a window that
        # never set the property, which is what a bare X client looks like.
        self._wm_class = wm_class
        self._children = list(children)
        # QueryTree answers the parent too, and the backend climbs it to find
        # the toplevel a focus-holding child belongs to. Set by whichever
        # window lists this one among its children; None for a root.
        self._parent = None
        for child in self._children:
            child._parent = self
        # InputOutput (1) unless a test makes it the InputOnly (2) focus child
        # GTK3 keeps under each toplevel.
        self.win_class = 1
        self._geom = geom
        # Absolute, root-relative position. Defaults to the geometry's own
        # x/y (no reparenting simulated); a test passes root_pos explicitly
        # to simulate a decorating WM where the two differ.
        self._root_pos = root_pos if root_pos is not None else geom[:2]
        self.configured = {}
        self.focused = False
        self.mapped = True
        # Override-redirect, as a GTK popup sets it: the window manager never
        # manages one, so a WM-maintained client list never holds one. A test
        # sets this to model a combo box's drop-down or a menu.
        self.override_redirect = False
        # GetImage bookkeeping, so a test can assert the rectangle actually
        # asked for and simulate a window that has gone away.
        self.image_requests = []
        self.image_fails = False
        # _NET_CLIENT_LIST_STACKING support, on the root window only. None (the
        # default) means an EWMH-unaware WM -- windows() falls back to the
        # root's own children. A test sets this to the ids
        # create_resource_object should resolve, to exercise the EWMH path
        # instead.
        self.client_list_ids = None
        # _GTK_FRAME_EXTENTS: the (left, right, top, bottom) shadow margin a
        # client-side-decorated GTK toplevel declares around the window the
        # user sees. None (the default) means the property is not set -- a
        # server-side-decorated or non-GTK client.
        self.frame_extents = None

    def query_tree(self):
        root = self
        while root._parent is not None:
            root = root._parent
        return types.SimpleNamespace(
            children=self._children, parent=self._parent, root=root
        )

    def get_wm_name(self):
        return self._name

    def get_wm_class(self):
        return self._wm_class

    def set_wm_name(self, name, onerror=None):
        self._maybe_async_error(onerror)
        self._name = name

    def get_geometry(self):
        x, y, w, h = self._geom
        return types.SimpleNamespace(x=x, y=y, width=w, height=h, root=_ROOT)

    def translate_coords(self, src, x, y):
        """Real semantics: (x, y) in `src`'s space, expressed in this window's.

        Modelled the way X actually defines it, not the way the caller wished
        it worked. The earlier fake took the point to be relative to the window
        it was *called on*, which is the same misreading the backend had, so a
        geometry() that returned negated coordinates matched a fake that
        returned negated coordinates and the pair of them agreed all the way
        to a green suite.
        """
        sx, sy = src._root_pos
        rx, ry = self._root_pos
        return types.SimpleNamespace(x=sx + x - rx, y=sy + y - ry)

    def configure(self, onerror=None, **kw):
        self._maybe_async_error(onerror)
        self.configured.update(kw)

    def set_input_focus(self, revert, time, onerror=None):
        self._maybe_async_error(onerror)
        self.focused = True

    # Button 1 down and nothing else: bit 8 of the core pointer state.
    pointer_mask = 0x100

    def query_pointer(self):
        return types.SimpleNamespace(root_x=640, root_y=480, mask=self.pointer_mask)

    def get_full_property(self, atom, kind):
        if atom == "_NET_CLIENT_LIST_STACKING":
            # None means "unsupported", the fallback-to-tree-walk case;
            # a test opts into EWMH support by setting client_list_ids.
            if self.client_list_ids is None:
                return None
            return types.SimpleNamespace(value=self.client_list_ids)
        if atom == "_GTK_FRAME_EXTENTS":
            if self.frame_extents is None:
                return None
            return types.SimpleNamespace(value=list(self.frame_extents))
        if atom == "_NET_WM_STATE":
            state = getattr(self, "wm_state", None)
            if state is None:
                return None
            return types.SimpleNamespace(value=list(state))
        if atom == "_XKB_RULES_NAMES":
            # NUL-separated rules, model, layout, variant, options, as the
            # X server writes it on the root and every desktop's keyboard
            # configuration sets it. The default is the measured shape of
            # `setxkbmap -layout us,ru -variant intl,` -- the dual-layout
            # session the keycode-24 fixture below comes from. None models
            # a root nothing has written it on.
            names = getattr(
                self,
                "xkb_rules_names",
                (b"evdev", b"pc105", b"us,ru", b"intl,", b"", b""),
            )
            if names is None:
                return None
            return types.SimpleNamespace(value=b"\x00".join(names))
        if atom == "WM_STATE":
            # ICCCM's own property, and not the EWMH one above it. A window
            # manager puts this on the *client* window it took on, which is
            # what tells the client apart from the frame a reparenting
            # manager wraps it in -- the one question the fallback walk has
            # to answer without a client list to consult. Absent by default:
            # no manager has touched these windows.
            if not getattr(self, "icccm_state", None):
                return None
            return types.SimpleNamespace(value=[self.icccm_state, 0])
        if atom == "_NET_SUPPORTING_WM_CHECK":
            # Both halves of the EWMH handshake come through here: the root
            # names the manager's check window, and that window names itself.
            # Answered explicitly rather than by the fall-through below,
            # because a fake that invents a manager is how the
            # manager-dependent capabilities went unexamined in the first
            # place. None is "property absent" -- the bare-server case on the
            # root, and the stale-property case on the check window.
            owner = getattr(self, "supporting_wm", _WM_CHECK_ID)
            if owner is None:
                return None
            return types.SimpleNamespace(value=[owner])
        if atom == "_NET_SUPPORTED":
            # What the manager says it will honour. Answered explicitly for
            # the same reason as the handshake above: a fake that advertises
            # everything is how a manager that advertises nothing -- COSMIC's
            # and niri's Xwayland shims, measured live -- went unexamined.
            # Default is a compliant manager, like Mutter/Muffin on a real
            # X11 session; `net_supported` narrows or empties it.
            advertised = getattr(self, "net_supported", _WM_ADVERTISED)
            if advertised is None:
                return None
            return types.SimpleNamespace(value=list(advertised))
        return types.SimpleNamespace(value=[4242])  # _NET_WM_PID

    def xtest_compare_cursor(self, cursor):
        return cursor == ("cursorfont", 68)  # XC_LEFT_PTR

    def unmap(self, onerror=None):
        self._maybe_async_error(onerror)
        self.mapped = False

    def map(self, onerror=None):
        self._maybe_async_error(onerror)
        self.mapped = True

    def get_attributes(self):
        # 2 == Xlib.X.IsViewable, 0 == IsUnmapped -- matches the real
        # values so a test could compare against the fake X module's
        # constants directly instead of the magic numbers.
        return types.SimpleNamespace(
            map_state=2 if self.mapped else 0,
            override_redirect=self.override_redirect,
            win_class=self.win_class,
        )

    def get_image(self, x, y, width, height, format, plane_mask):
        """Stand in for GetImage: 32bpp BGRX, the usual x86 TrueColor case.

        Each pixel encodes its own position so a test can tell a correctly
        decoded, correctly ordered image from a plausible-looking wrong one:
        red carries the column, green the row, blue a constant.
        """
        self.image_requests.append((x, y, width, height))
        if self.image_fails:
            raise RuntimeError("BadDrawable")
        buffer = bytearray()
        for row in range(height):
            for column in range(width):
                red = (x + column) % 256
                green = (y + row) % 256
                buffer += bytes([0x40, green, red, 0])  # B, G, R, unused
        return types.SimpleNamespace(data=bytes(buffer))


class FakeDisplay:
    # Who owns this screen's WM_S<n> selection, which is how ICCCM 2.8 has a
    # manager announce itself. None means nobody -- a bare X server.
    icccm_owner = None

    def get_default_screen(self):
        return 0

    def get_selection_owner(self, selection):
        self.selections_asked.append(selection)
        if selection in self.selection_owners:
            return self.selection_owners[selection]
        return self.icccm_owner

    def __init__(self, *a, **kw):
        _ROOT.sent_events = []
        self.editor = FakeWindow(
            "Editor", geom=(0, 0, 800, 600), wm_class=("gedit", "Gedit")
        )
        # Deliberately without a WM_CLASS: plenty of X clients set none, and
        # the property is optional in ICCCM.
        self.browser = FakeWindow("Browser", geom=(800, 0, 400, 600))
        # Sized to match screen() deliberately: a root whose live
        # geometry disagrees with the connection-setup screen record is
        # the *bug* case, exercised explicitly in TestCapture.
        self.root = FakeWindow("", [self.editor, self.browser], geom=(0, 0, 1920, 1080))
        # The window an EWMH manager keeps alive solely to answer "am I
        # here", naming itself in the same property the root points at. A
        # managed session by default, which is what every other test assumes;
        # the bare-server and stale-property cases set `root.supporting_wm`
        # and `wm_check.supporting_wm` respectively.
        self.wm_check = FakeWindow("", geom=(-100, -100, 1, 1))
        self.wm_check.supporting_wm = _WM_CHECK_ID
        self._by_id = {100: self.editor, 101: self.browser, _WM_CHECK_ID: self.wm_check}
        # Which WM_S<n> selections have been asked about, and who owns
        # them. The dict is consulted per selection, so a test can model a
        # display whose screens are managed differently; `icccm_owner`
        # remains the catch-all answer for everything it does not name.
        self.selections_asked = []
        self.selection_owners = {}
        # Extra X screens -- the `:0.1` of a `:0.0` -- each with their own
        # root. Empty by default: one screen is what every other test here
        # assumes, and `windows()` lists across all of them.
        self.extra_roots = []
        self.synced = 0
        self.events = []
        self.closed = False
        self.image_byte_order = 0
        # The server's current keymap, and this connection's cached view of
        # it -- two different things, which is the whole of the stale-keymap
        # finding. Both start out agreeing, as they do at connect time.
        self._keycode_levels = dict(self._KEYCODE_LEVELS)
        self._KEYSYM_CODES = self._index(self._keycode_levels)
        self._KEYSYM_TO_KEYCODE = self._primary(self._KEYSYM_CODES)
        # Events the server has sent and nothing has read yet.
        self.events_queued = []
        self.refreshed = 0
        # What this server advertises. Every modern X server has XKEYBOARD;
        # a test narrows this to model the core-protocol one that does not.
        self.extensions = {"XTEST", "XKEYBOARD"}

    def query_extension(self, name):
        # Per name, not "yes to everything". XKEYBOARD is the one that
        # changes an answer: with XKB present the core keymap is *derived*
        # from the XKB one, and its per-keycode index 2/3 is a keyboard
        # group selected by a configurable group toggle -- not something
        # Mode_switch reaches, which is what it means on a core-protocol
        # server without the extension. See `_resolve_char`.
        return name in self.extensions

    def screen_count(self):
        return 1 + len(self.extra_roots)

    # A 32-bit TrueColor visual with the usual x86 channel masks, plus a
    # decoy visual before it so a backend that grabs the first one it sees
    # rather than matching root_visual is caught.
    _VISUAL = types.SimpleNamespace(
        visual_id=0x21, red_mask=0xFF0000, green_mask=0xFF00, blue_mask=0xFF
    )
    _DECOY = types.SimpleNamespace(
        visual_id=0x99, red_mask=0xFF, green_mask=0xFF00, blue_mask=0xFF0000
    )

    def screen(self, n=0):
        return types.SimpleNamespace(
            width_in_pixels=1920,
            height_in_pixels=1080,
            root=self.root if n == 0 else self.extra_roots[n - 1],
            root_visual=self._VISUAL.visual_id,
            allowed_depths=[
                types.SimpleNamespace(depth=24, visuals=[self._DECOY, self._VISUAL])
            ],
        )

    @property
    def display(self):
        """python-xlib's protocol-level display, for image_byte_order.

        0 is LSBFirst, the x86 answer; a test sets image_byte_order to 1
        (MSBFirst) to check the other branch.
        """
        return types.SimpleNamespace(
            info=types.SimpleNamespace(image_byte_order=self.image_byte_order)
        )

    def sync(self):
        self.synced += 1

    def close(self):
        self.closed = True

    # A small, deliberately asymmetric keymap: keycode 38 carries both
    # levels of 'a'/'A' (an ordinary shifted key), keycode 40 carries all
    # four of the core protocol's legacy shape -- 'd'/'D' in group 1,
    # 'e'/'E' in group 2 -- and the rest are single-level. Keysyms outside
    # this table have no keycode, exercising the "unmapped" rejection path.
    #
    # Keycode 24 is a live measurement rather than an invention: it is what
    # an X server flattens `setxkbmap -layout us,ru -variant intl,` to,
    # read back with python-xlib 0.33 under Xvfb. The layout is what
    # `_resolve_char` has to invert -- group 1's levels 1 and 2 first, then
    # group 2's, then group 1's AltGr levels at index 4 and 5 -- and the
    # reason it cannot be read as "level 0, 1, 2, 3".
    _KEYCODE_LEVELS = {
        38: [0x61, 0x41],  # a, A
        56: [0x62, 0x42],  # b, B
        40: [0x64, 0x44, 0x65, 0x45],  # d, D, e, E
        50: [0xFFE1],  # Shift_L
        92: [0xFE03],  # ISO_Level3_Shift
        36: [0xFF0D],  # Return
        23: [0xFF09],  # Tab
        # q Q | Cyrillic_shorti (group 2) | adiaeresis Adiaeresis (AltGr)
        24: [0x71, 0x51, 0x6CA, 0x6EA, 0xE4, 0xC4],
    }

    @staticmethod
    def _index(levels_by_keycode):
        """Index keysym -> [(index, keycode)], as python-xlib's `_keymap_syms`.

        Sorted, which is the whole reason this models the library's own
        structure rather than a flat keysym->keycode dict: one keysym can
        sit at several (index, keycode) pairs, and python-xlib's tie-break
        between them is "lowest index, then lowest code" -- its
        `keysym_to_keycode` is literally `_keymap_syms[keysym][0][1]`. That
        order is what decides which keycode the backend is offered first,
        and a fake that answered last-writer-wins could not express the
        case where the offered one is unreachable and another is not.
        """
        index: dict[int, list[tuple[int, int]]] = {}
        for keycode, levels in levels_by_keycode.items():
            for level, keysym in enumerate(levels):
                if keysym:
                    index.setdefault(keysym, []).append((level, keycode))
        for entries in index.values():
            entries.sort()
        return index

    @staticmethod
    def _primary(index):
        """Map each keysym to the keycode `keysym_to_keycode` answers with.

        Derived from `_index` rather than built beside it, so the two
        cannot disagree about which keycode is the primary one.
        """
        return {keysym: entries[0][1] for keysym, entries in index.items()}

    def keysym_to_keycode(self, keysym):
        # Answered from the *cache*, not from the live table. python-xlib
        # builds its keysym->keycode map when the display is opened and
        # never revises it on its own: only refresh_keyboard_mapping does,
        # and only when handed a MappingNotify. Modelled here because a
        # fake that answered from the current keymap would have reported a
        # mid-session layout switch handled while it was not -- the fake
        # written to the same understanding as the code, again.
        return self._KEYSYM_TO_KEYCODE.get(keysym, 0)

    def keysym_to_keycodes(self, keysym):
        # python-xlib returns (keycode, index) pairs -- the reverse of what
        # it stores -- sorted primarily on the lowest index and secondarily
        # on the lowest keycode. A `map` object there; a list here, since
        # nothing depends on the laziness.
        return [
            (keycode, level) for level, keycode in self._KEYSYM_CODES.get(keysym, ())
        ]

    def get_keyboard_mapping(self, first_keycode, count):
        # GetKeyboardMapping is a round trip, so this one *is* live.
        return [self._keycode_levels.get(first_keycode + i, []) for i in range(count)]

    def switch_layout(self, levels_by_keycode):
        """Change the server's keymap and announce it, as setxkbmap does.

        The announcement is a MappingNotify, which the server sends to every
        client whether or not it selected for events. The client's cache is
        untouched until that event is handed to refresh_keyboard_mapping.
        """
        self._keycode_levels = dict(levels_by_keycode)
        self.events_queued.append(
            types.SimpleNamespace(
                type=34,  # Xlib.X.MappingNotify
                request=1,  # Xlib.X.MappingKeyboard
                first_keycode=8,
                count=248,
            )
        )

    def pending_events(self):
        return len(self.events_queued)

    def next_event(self):
        return self.events_queued.pop(0)

    def refresh_keyboard_mapping(self, event):
        # python-xlib's own contract: it refuses anything but a
        # MappingNotify, and acts only on the keyboard half of one.
        if getattr(event, "type", None) != 34:
            raise TypeError("expected a MappingNotify event")
        self.refreshed += 1
        if event.request == 1:
            self._KEYSYM_CODES = self._index(self._keycode_levels)
            self._KEYSYM_TO_KEYCODE = self._primary(self._KEYSYM_CODES)

    def intern_atom(self, name):
        # Identity is enough here: the fake doesn't need real X atom
        # numbers, only something get_full_property can switch on.
        return name

    def create_resource_object(self, cls, wid):
        return self._by_id[wid]

    def query_keymap(self):
        keymap = bytearray(32)
        keymap[38 // 8] |= 1 << (38 % 8)  # keycode 38 held down
        return bytes(keymap)

    def get_input_focus(self):
        return types.SimpleNamespace(focus=self.editor)

    # The keycodes bound to the Lock modifier, as GetModifierMapping lists
    # them: a fixed-width row padded with zeroes. 66 is Caps Lock's usual
    # evdev keycode.
    lock_keycodes = (66, 0)
    # Whether pressing one of them toggles the lock, as a real server does.
    lock_toggles = True

    def get_modifier_mapping(self):
        rows = [[0, 0] for _ in range(8)]
        rows[1] = list(self.lock_keycodes)  # X.LockMapIndex
        return rows

    def xtest_fake_input(self, event_type, detail=0, **kw):
        self.events.append((event_type, detail, kw))
        if (
            self.lock_toggles
            and detail
            and detail in self.lock_keycodes
            and event_type == 4  # the fake X module's KeyPress
        ):
            self.root.pointer_mask ^= 2  # X.LockMask

    def open_font(self, name):
        return types.SimpleNamespace(
            create_glyph_cursor=lambda mask, src, msk, fg, bg: (name + "font", src)
        )


# Keysym names that are not single printable characters, and so are not
# covered by the "keysym equals codepoint" rule below.
_NAMED_KEYSYMS = {
    "Shift_L": 0xFFE1,
    "Return": 0xFF0D,
    "Tab": 0xFF09,
    "Escape": 0xFF1B,
    "BackSpace": 0xFF08,
    "ISO_Level3_Shift": 0xFE03,
    "Mode_switch": 0xFF7E,
}


def _fake_string_to_keysym(name):
    """Stand-in for Xlib.XK.string_to_keysym.

    Named keysyms come from the table above; a single printable Latin-1
    character resolves to its own codepoint, matching real X11 semantics for
    that range. Anything else -- notably an empty string, and any character
    string_to_keysym would not actually recognise -- is 0 (unknown), the
    signal press_key and type_text both check for.
    """
    if name in _NAMED_KEYSYMS:
        return _NAMED_KEYSYMS[name]
    if len(name) == 1 and 0x20 <= ord(name) <= 0xFF:
        return ord(name)
    return 0


class FakeXError(Exception):
    """Stands in for Xlib.error.XError, the base of every protocol error."""


class _OnlyTheseXlibModules:
    """`patch.dict(sys.modules, fakes)` that unloads every other Xlib module."""

    def __init__(self, fakes):
        self._fakes = fakes
        # It restores the whole table on the way out, removals included.
        self._patch = mock.patch.dict(sys.modules, fakes)

    def start(self):
        self._patch.start()
        for name in [n for n in sys.modules if n.startswith("Xlib.")]:
            if name not in self._fakes:
                del sys.modules[name]

    def stop(self):
        self._patch.stop()

    def __enter__(self):
        self.start()

    def __exit__(self, *_exc):
        self.stop()


def install_fake_xlib(load_keysym_group=None):
    xlib = types.ModuleType("Xlib")
    X = types.ModuleType("Xlib.X")
    for i, name in enumerate(
        [
            "MotionNotify",
            "ButtonPress",
            "ButtonRelease",
            "KeyPress",
            "KeyRelease",
            "Above",
            "Below",
            "RevertToParent",
            "CurrentTime",
            "AnyPropertyType",
        ]
    ):
        setattr(X, name, i + 1)
    # Real values, not sequential like the above -- IsUnmapped=0 is
    # otherwise indistinguishable from a stub returning 0 by omission.
    X.IsUnmapped, X.IsUnviewable, X.IsViewable = 0, 1, 2
    # Real too: CopyFromParent=0, InputOutput=1, InputOnly=2.
    X.InputOutput, X.InputOnly = 1, 2
    # Also real: matches include/uapi and the X protocol spec, in case a
    # test ever needs to tell these apart from the sequential ones above.
    X.SubstructureNotifyMask, X.SubstructureRedirectMask = 1 << 19, 1 << 20
    # Real too: the event the server sends every client when the keymap
    # changes, and the "it was the keyboard" half of its `request` field.
    X.MappingNotify, X.MappingKeyboard = 34, 1
    # Real GetImage format values: XYBitmap=0, XYPixmap=1, ZPixmap=2.
    X.XYBitmap, X.XYPixmap, X.ZPixmap = 0, 1, 2
    # Real: the Lock modifier's bit in a core state, and its row in
    # GetModifierMapping's reply.
    X.LockMask, X.LockMapIndex = 1 << 1, 1
    error = types.ModuleType("Xlib.error")
    error.XError = FakeXError
    error.BadWindow = type("BadWindow", (FakeXError,), {})
    error.BadDrawable = type("BadDrawable", (FakeXError,), {})
    error.BadMatch = type("BadMatch", (FakeXError,), {})
    xlib.error = error
    XK = types.ModuleType("Xlib.XK")
    XK.string_to_keysym = _fake_string_to_keysym
    XK.load_keysym_group_calls = []
    if load_keysym_group is None:
        XK.load_keysym_group = XK.load_keysym_group_calls.append
    else:
        XK.load_keysym_group = load_keysym_group
    display = types.ModuleType("Xlib.display")
    display.Display = FakeDisplay
    ext = types.ModuleType("Xlib.ext")
    xtest = types.ModuleType("Xlib.ext.xtest")
    protocol = types.ModuleType("Xlib.protocol")
    event = types.ModuleType("Xlib.protocol.event")
    event.ClientMessage = FakeClientMessage

    xtest.fake_input = lambda disp, et, detail=0, **kw: disp.xtest_fake_input(
        et, detail, **kw
    )
    xlib.X, xlib.XK, xlib.display, xlib.ext, xlib.protocol = (
        X,
        XK,
        display,
        ext,
        protocol,
    )
    ext.xtest = xtest
    protocol.event = event
    fakes = {
        "Xlib": xlib,
        "Xlib.X": X,
        "Xlib.error": error,
        "Xlib.XK": XK,
        "Xlib.display": display,
        "Xlib.ext": ext,
        "Xlib.ext.xtest": xtest,
        "Xlib.protocol": protocol,
        "Xlib.protocol.event": event,
    }
    # Where python-xlib is installed and an earlier test imported it, `from
    # Xlib.protocol import rq` finds the real one in sys.modules behind the
    # fake parent. A real request built on a fake display waits for its reply
    # forever, and a Mock display recorded every turn of that loop until the
    # machine ran out of memory. So nothing real stays loaded meanwhile.
    return _OnlyTheseXlibModules(fakes)


class TestTheFakeXlibIsComplete(unittest.TestCase):
    """No real python-xlib module is reachable while the fake is installed."""

    def test_an_already_imported_real_module_is_hidden(self):
        real = types.ModuleType("Xlib.protocol.rq")
        with mock.patch.dict(sys.modules, {"Xlib.protocol.rq": real}):
            with install_fake_xlib():
                with self.assertRaises(ImportError):
                    from Xlib.protocol import rq  # noqa: F401
            self.assertIs(sys.modules["Xlib.protocol.rq"], real)


class TestXkbKeysymLoading(unittest.TestCase):
    """`Xlib.XK` needs the 'xkb' group loaded before ISO_Level3_Shift exists.

    Confirmed live, on python-xlib 0.33: `XK` auto-loads only 'miscellany'
    and 'latin1' at import time, so without this, both `MODIFIER_KEYS["&"]`
    (send_keys()'s AltGr syntax) and `_group_switch_keycode()` fail to
    resolve the one keysym name each exists for -- `press_key(
    "ISO_Level3_Shift")` raised `ValueError: unknown key name` on a real
    server before this fix.
    """

    def test_the_xkb_group_is_loaded_on_construction(self):
        patcher = install_fake_xlib()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import x11

        gui = x11.X11Backend()
        self.addCleanup(gui.close)
        self.assertIn("xkb", gui._XK.load_keysym_group_calls)

    def test_a_load_failure_does_not_break_construction(self):
        # A defensive swallow, not a hard dependency: an unresolvable
        # keysym name is already an ordinary, handled outcome for both of
        # this group's callers.
        def raising(group):
            raise RuntimeError("boom")

        patcher = install_fake_xlib(load_keysym_group=raising)
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import x11

        gui = x11.X11Backend()
        gui.close()


class X11TestCase(unittest.TestCase):
    def setUp(self):
        patcher = install_fake_xlib()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import x11

        self.module = x11
        self.gui = x11.X11Backend()
        # The per-key group widths come from libxkbcommon compiling a real
        # keymap, which a fake display's synthetic keycodes cannot stand in
        # for and which a unit run should not depend on being installed. So
        # the width source is off by default -- the resolver then keeps the
        # core map's own layout, exactly as before the width check -- and the
        # tests that exercise the check set `_level_counts` themselves. The
        # real function is covered against libxkbcommon in test_xkb.py and
        # live on an X server in docs/validation.md.
        counts = mock.patch("pyguitest.xkb.group_level_counts", return_value=None)
        counts.start()
        self.addCleanup(counts.stop)


class TestTierSixOnX11(X11TestCase):
    def test_x11_serves_capabilities_no_compositor_can(self):
        # The whole reason the tier is documented as a Wayland ceiling.
        for cap in (
            Capability.POINTER_QUERY,
            Capability.INPUT_STATE_QUERY,
            Capability.WINDOW_TITLE_SET,
            Capability.WINDOW_LOWER,
            Capability.WINDOW_CURSOR_QUERY,
        ):
            with self.subTest(cap=cap.name):
                self.assertEqual(cap.tier, Tier.NO_PATH)
                self.assertIn(cap, self.gui.capabilities)

    def test_cursor_query_is_served_too(self):
        # python-xlib does bind XTestCompareCursorWithWindow, as
        # window.xtest_compare_cursor -- so all five tier-6 caps are available.
        self.assertIn(Capability.WINDOW_CURSOR_QUERY, self.gui.capabilities)

    def test_cursor_shape_is_compared_against_the_cursor_font(self):
        window = self.gui.windows()[0]
        self.assertTrue(self.gui.is_window_cursor(window, 68))  # XC_LEFT_PTR
        self.assertFalse(self.gui.is_window_cursor(window, 152))  # XC_XTERM

    def test_cursor_is_cached_per_shape_rather_than_rebuilt_each_call(self):
        # Regression: every call built a brand new server-side cursor object
        # via create_glyph_cursor and freed none of them.
        first = self.gui._font_cursor(68)
        second = self.gui._font_cursor(68)
        self.assertIs(first, second)

    def test_pointer_position_reads_back(self):
        self.assertEqual(self.gui.pointer_position(), (640, 480))

    def test_key_state_reads_the_keymap_vector(self):
        self.assertTrue(self.gui.is_key_pressed("a"))

    def test_title_can_be_rewritten(self):
        window = self.gui.windows()[0]
        self.gui.set_window_title(window, "Renamed")
        self.assertEqual(window.handle.get_wm_name(), "Renamed")

    def test_lower_restacks_below(self):
        window = self.gui.windows()[0]
        self.gui.lower_window(window)
        self.assertIn("stack_mode", window.handle.configured)


class TestActiveWindow(X11TestCase):
    def test_returns_the_focused_window(self):
        self.assertEqual(self.gui.active_window().title, "Editor")

    def test_returns_none_for_pointer_root_rather_than_a_bogus_window(self):
        # get_input_focus().focus can be the PointerRoot or None X
        # constants -- plain integers, not window objects -- when nothing
        # has taken focus explicitly. Wrapping either as a Window used to
        # silently produce a Window('') with no indication anything was
        # wrong: _title()'s bare except swallowed the resulting error.
        PointerRoot = 1
        self.gui._display.get_input_focus = lambda: types.SimpleNamespace(
            focus=PointerRoot
        )
        self.assertIsNone(self.gui.active_window())

    def _focus_on_a_child_of(self, toplevel):
        """GTK3's shape: focus on a hidden InputOnly child, not the toplevel."""
        focus_child = FakeWindow("", geom=(-1, -1, 1, 1))
        focus_child.win_class = 2  # InputOnly
        toplevel._children.append(focus_child)
        focus_child._parent = toplevel
        self.gui._display.get_input_focus = lambda: types.SimpleNamespace(
            focus=focus_child
        )
        return focus_child

    def test_focus_on_a_toplevels_child_is_reported_as_the_toplevel(self):
        # Measured live on GhostBSD's marco: a GTK3 dialog (Qt's native file
        # chooser) sets X input focus on a 1x1 child it keeps for the
        # purpose, so get_input_focus() answered a window with no title, no
        # pid and no place on the window manager's list, and
        # wait_window_focus(dialog) said False about a dialog that was
        # plainly focused -- the Escape sent next closed it. Qt-drawn
        # dialogs focus their toplevel directly, which is why only the
        # GTK-backed ones showed it.
        display = self.gui._display
        display.root.client_list_ids = [100, 101]
        self._focus_on_a_child_of(display.browser)
        active = self.gui.active_window()
        self.assertEqual(active.title, "Browser")
        self.assertEqual(active, self.gui.windows()[1])
        self.assertEqual(active.pid, 4242)

    def test_the_climb_stops_at_the_managed_client_not_the_decoration(self):
        # A reparenting window manager puts the client inside a frame of its
        # own; the client is what the manager lists and what windows()
        # hands out, so the climb must stop there and not go on to the
        # frame above it.
        display = self.gui._display
        frame = FakeWindow("", geom=(800, 0, 400, 640))
        display.root._children[1] = frame
        frame._children.append(display.browser)
        display.browser._parent = frame
        display.root.client_list_ids = [100, 101]
        self._focus_on_a_child_of(display.browser)
        self.assertEqual(self.gui.active_window(), self.gui.windows()[1])

    def test_a_focused_popup_no_manager_lists_is_reported_as_itself(self):
        # Nothing truer to say about a focused override-redirect window than
        # the window itself: it has no listed ancestor to resolve to.
        display = self.gui._display
        popup = FakeWindow("Popup", geom=(10, 10, 50, 50))
        popup.override_redirect = True
        display.root._children.append(popup)
        popup._parent = display.root
        display.root.client_list_ids = [100, 101]
        display.get_input_focus = lambda: types.SimpleNamespace(focus=popup)
        self.assertIs(self.gui.active_window().handle, popup)

    def test_without_a_client_list_the_toplevel_is_the_child_of_the_root(self):
        # A display with no window manager keeps no client list; there the
        # toplevel is whatever sits directly under the root.
        display = self.gui._display
        self._focus_on_a_child_of(display.editor)
        self.assertEqual(self.gui.active_window(), self.gui.windows()[0])

    def test_a_tree_read_failing_mid_climb_reports_the_focused_window(self):
        display = self.gui._display
        focus_child = self._focus_on_a_child_of(display.browser)

        def gone():
            raise RuntimeError("BadWindow")

        display.browser.query_tree = gone
        display.root.client_list_ids = [100, 101]
        self.assertIs(self.gui.active_window().handle, focus_child)


class TestWindows(X11TestCase):
    def test_the_root_is_listed_from_but_never_reported(self):
        # Mapped, not override-redirect and nameless, the root would
        # otherwise pass the fallback listing's filter and show up as a
        # screen-sized untitled window sitting under every point on it.
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

    def test_an_untitled_window_is_still_a_window(self):
        # Measured live on GhostBSD's marco: GTK4's Gtk.AlertDialog sets no
        # WM_NAME at all, and a GtkAssistant the application never titled
        # sets none either. Dropping them from this list -- which is what a
        # "titled toplevels only" filter did -- made both unreachable by
        # everything built on it: the accessibility backend places an
        # element by the listing of its window, so the AlertDialog's buttons
        # were refused and the assistant's were placed by the application's
        # main window instead. win32 and the Wayland backends already list
        # an untitled window as title "".
        untitled = FakeWindow("", geom=(300, 300, 400, 150), wm_class=("app", "App"))
        self.gui._display.root._children.append(untitled)
        self.assertEqual(
            [w.title for w in self.gui.windows()], ["Editor", "Browser", ""]
        )
        listed = self.gui.windows()[2]
        self.assertEqual((listed.app_id, listed.pid), ("App", 4242))
        self.assertEqual(self.gui.window_at(350, 350).title, "")

    def test_a_toplevels_input_only_focus_child_is_not_a_window(self):
        # GTK3 keeps a mapped 1x1 InputOnly child under every toplevel to
        # hold keyboard focus. It is not override-redirect and it is mapped,
        # so the tree walk's filter passed it -- and with untitled windows
        # now listed, every GTK3 toplevel on a display with no window
        # manager would have been followed by a nameless, pid-less window
        # of its own. Nothing under a toplevel is a candidate any more (see
        # `_toplevels`), so this is now covered twice over.
        focus_child = FakeWindow("", geom=(-1, -1, 1, 1))
        focus_child.win_class = 2  # InputOnly
        self.gui._display.editor._children.append(focus_child)
        focus_child._parent = self.gui._display.editor
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

    def test_an_input_only_child_of_the_root_is_not_a_window_either(self):
        # The shape the InputOnly filter is still reached by: directly under
        # the root, where `_toplevels` does offer it and only `_managed` can
        # decline it. A window manager never manages an InputOnly window --
        # it has no pixels to show -- so neither does this listing.
        input_only = FakeWindow("", geom=(0, 0, 1920, 1080))
        input_only.win_class = 2  # InputOnly
        self.gui._display.root._children.append(input_only)
        input_only._parent = self.gui._display.root
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_a_toplevels_mapped_child_is_not_a_second_window(self):
        # The fallback walk listed every mapped InputOutput descendant as a
        # toplevel, so an application whose toplevel has a mapped child --
        # an old-toolkit scrollbar, a drawing area, anything that is a real
        # window rather than a drawn widget -- was listed twice. Measured
        # live on a display with no client list: the child was yielded after
        # its parent, so it also won `window_at`'s topmost-match tie and the
        # hit test named a window no caller has ever heard of. The whole
        # point of `_client_list`'s docstring -- that the walk "cannot
        # double-count one application as its decoration frame, its client,
        # and a decorated child" -- was the thing the walk did.
        child = FakeWindow("", geom=(15, 15, 100, 190))
        self.gui._display.editor._children.append(child)
        child._parent = self.gui._display.editor
        self.assertIsNone(self.gui._display.root.client_list_ids)
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_a_reparented_client_is_listed_rather_than_its_frame(self):
        # The other half: a window manager that reparents but keeps no
        # client list puts its own frame directly under the root and the
        # client inside it, so "direct children of the root" alone would
        # list the frame -- untitled, pid-less -- in place of the window.
        # ICCCM has the manager set `WM_STATE` on the client it took on, and
        # that is the window to report.
        frame = FakeWindow("", geom=(500, 400, 420, 664))
        client = FakeWindow("Reparented", geom=(10, 24, 400, 640), root_pos=(510, 424))
        client.icccm_state = 1  # NormalState, as a manager sets it
        frame._children.append(client)
        client._parent = frame
        self.gui._display.root._children.append(frame)
        frame._parent = self.gui._display.root
        self.assertEqual(
            [w.title for w in self.gui.windows()],
            ["Editor", "Browser", "Reparented"],
        )
        self.assertEqual(self.gui.window_at(600, 500).title, "Reparented")

    def test_focus_inside_a_frame_resolves_to_the_same_client_windows_lists(self):
        """From PR #91 review: listing and focus used different identities.

        With no `_NET_CLIENT_LIST_STACKING` to climb by, `_toplevel_of`
        stopped at the child of the root -- which under a reparenting
        manager is the *decoration frame* -- while `windows()` reports the
        `WM_STATE` client inside it. The two could then never compare equal,
        so `wait_window_focus` on a listed window answered False about a
        window that plainly held focus: the exact failure `_toplevel_of`
        exists to prevent, on the path that has no client list.
        """
        frame = FakeWindow("", geom=(500, 400, 420, 664))
        client = FakeWindow("Reparented", geom=(10, 24, 400, 640), root_pos=(510, 424))
        client.icccm_state = 1  # NormalState, as a manager sets it
        frame._children.append(client)
        client._parent = frame
        self.gui._display.root._children.append(frame)
        frame._parent = self.gui._display.root
        # A GTK3 toplevel focuses a hidden child, so start one level deeper
        # still: the climb must reach the client, not the frame.
        inner = FakeWindow("", geom=(0, 0, 1, 1), root_pos=(510, 424))
        client._children.append(inner)
        inner._parent = client
        listed = [w for w in self.gui.windows() if w.title == "Reparented"]
        self.assertEqual(len(listed), 1)
        resolved = self.gui._toplevel_of(inner)
        self.assertIs(resolved, client, "focus resolved to the frame, not the client")
        self.assertEqual(self.gui._handle(listed[0]), resolved)

    def test_with_nothing_reparenting_the_root_child_is_still_the_answer(self):
        # The rule must not change where no manager reparents: the child of
        # the root *is* the toplevel there, and `_wm_state_client` answers
        # with the window handed to it.
        editor = self.gui._display.root._children[0]
        inner = FakeWindow("", geom=(0, 0, 1, 1))
        editor._children.append(inner)
        inner._parent = editor
        self.assertIs(self.gui._toplevel_of(inner), editor)

    def test_an_untitled_window_on_the_window_managers_list_is_kept_too(self):
        # The EWMH path is the one every real window manager takes, so it is
        # the path the live finding was made on.
        untitled = FakeWindow("", geom=(300, 300, 400, 150))
        self.gui._display._by_id[102] = untitled
        self.gui._display.root.client_list_ids = [100, 101, 102]
        self.assertEqual(
            [w.title for w in self.gui.windows()], ["Editor", "Browser", ""]
        )

    def test_pid_comes_from_net_wm_pid(self):
        self.assertEqual(self.gui.windows()[0].pid, 4242)

    def test_app_id_comes_from_the_wm_class_class(self):
        # WM_CLASS is (instance, class) and the class is what sway and
        # Hyprland already report as an X11 client's app_id, so the same
        # application is named the same however it was listed.
        self.assertEqual(self.gui.windows()[0].app_id, "Gedit")

    def test_a_window_with_no_wm_class_has_an_empty_app_id(self):
        # The property is optional in ICCCM and plenty of clients set none.
        # Empty is the honest answer; app_id is documented as "" when unknown.
        self.assertEqual(self.gui.windows()[1].app_id, "")

    def test_the_active_window_carries_the_same_identity_as_a_listed_one(self):
        # It used to carry only a title, so whether app_id and pid were
        # populated depended on which call the Window came from, and nothing
        # said so.
        active = self.gui.active_window()
        self.assertEqual(active.app_id, "Gedit")
        self.assertEqual(active.pid, 4242)

    def test_geometry(self):
        self.assertEqual(self.gui.geometry(self.gui.windows()[1]), (800, 0, 400, 600))

    def test_geometry_is_translated_to_root_not_the_parent(self):
        # get_geometry() alone would report (10, 10) here -- the offset
        # inside the decoration frame a reparenting WM inserted. geometry()
        # must translate that to the window's real screen position.
        reparented = FakeWindow(
            "Decorated", geom=(10, 10, 300, 200), root_pos=(500, 400)
        )
        self.assertEqual(self.gui.geometry(reparented), (500, 400, 300, 200))

    def test_hit_test(self):
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")
        self.assertEqual(self.gui.window_at(900, 50).title, "Browser")
        self.assertIsNone(self.gui.window_at(5000, 5000))

    def test_a_popup_a_window_manager_would_not_manage_is_not_a_window(self):
        # Measured live on a display with no window manager: GTK's combo-box
        # drop-down is a titled toplevel sharing its application's pid, so the
        # raw tree walk listed it and window_at then named the popup over the
        # widget underneath it. An EWMH client list never holds one -- a window
        # manager does not manage an override-redirect window -- so windows()
        # answered differently depending on whether a window manager was
        # running, and the recorder's window/element agreement broke on one of
        # the two answers.
        popup = FakeWindow("App", geom=(100, 350, 300, 95), wm_class=("app", "App"))
        popup.override_redirect = True
        self.gui._display.root._children.append(popup)
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])
        self.assertEqual(self.gui.window_at(150, 400).title, "Editor")

    def test_an_unmapped_window_is_not_a_window(self):
        # The accessibility bridge's own hidden toplevel: unmapped, 10x10, and
        # titled after the program, so it listed as a second window of the same
        # application that can never be under the pointer. A window manager
        # learns of a window through a MapRequest, so this is not one either.
        hidden = FakeWindow("App", geom=(10, 10, 10, 10))
        hidden.unmap()
        self.gui._display.root._children.append(hidden)
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

    def test_the_window_managers_own_list_is_taken_as_it_stands(self):
        # A minimized window is mapped-but-unviewable by design -- the manager
        # unmaps the client -- so applying the fallback listing's filter to
        # the EWMH list would hide a window a caller can still restore. It
        # is `window_at` that declines to hit-test one, not `windows()` that
        # declines to list it.
        minimized = FakeWindow("Minimized", geom=(0, 0, 300, 200))
        minimized.unmap()
        self.gui._display._by_id[102] = minimized
        self.gui._display.root.client_list_ids = [100, 101, 102]
        self.assertEqual(
            [w.title for w in self.gui.windows()],
            ["Editor", "Browser", "Minimized"],
        )

    def test_a_minimized_window_does_not_win_the_hit_test(self):
        # A minimized window is on the manager's client list by design -- the
        # manager unmaps the client and `windows()` keeps it so a caller can
        # restore it -- and it keeps answering its last geometry, so the
        # topmost-match hit test handed it back. Measured against a live X
        # server: with "Minimized" listed above "Editor", `window_at(50, 50)`
        # named a window that was not on screen at all, which a caller then
        # clicked into or waited on forever. Nothing can be under a window
        # that is not mapped, so the hit test has to read map_state.
        minimized = FakeWindow("Minimized", geom=(0, 0, 400, 300))
        minimized.unmap()
        self.gui._display._by_id[102] = minimized
        # Listed bottom-to-top, so the minimized one is the topmost match.
        self.gui._display.root.client_list_ids = [100, 102]
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Minimized"])
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_an_unviewable_window_does_not_win_it_either(self):
        # IsUnviewable is mapped-but-with-an-unmapped-ancestor, which is just
        # as invisible as IsUnmapped -- `is_window_viewable` already draws the
        # line at IsViewable and the hit test has to draw it in the same place.
        unviewable = FakeWindow("Unviewable", geom=(0, 0, 400, 300))
        unviewable.get_attributes = lambda: types.SimpleNamespace(
            map_state=1,  # Xlib.X.IsUnviewable
            override_redirect=False,
            win_class=1,
        )
        self.gui._display._by_id[102] = unviewable
        self.gui._display.root.client_list_ids = [100, 102]
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_an_iconified_window_the_manager_never_unmapped_loses_it_too(self):
        # The shape these fakes could not express until now, and the reason
        # the hit test above went on naming an invisible window on the
        # largest X11 desktop there is: a *compositing* manager iconifies
        # without unmapping anything. Measured live on Mint under Mutter
        # (Muffin), with xwininfo and python-xlib agreeing: an iconified
        # window answers `IsViewable` for the client AND for the frame,
        # from Normal through Iconic and back, and the only things that
        # move are `WM_STATE` (Normal -> Iconic) and `_NET_WM_STATE`
        # (gaining `_NET_WM_STATE_HIDDEN`). A screenshot of the window's
        # own rectangle proved it really was off the screen, and
        # `window_at` over it still answered its title.
        #
        # Do not model this by unmapping the window as the test above
        # does -- that is the metacity shape, and a fixture built only
        # that way is exactly what let the map-state-only check through.
        iconified = FakeWindow("Iconified", geom=(0, 0, 400, 300))
        self.assertTrue(iconified.mapped)  # the manager unmaps nothing
        iconified.icccm_state = 3  # ICCCM IconicState
        self.gui._display._by_id[102] = iconified
        self.gui._display.root.client_list_ids = [100, 102]
        # Still listed, so a caller can restore it -- that part was right.
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Iconified"])
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_a_window_the_manager_marks_hidden_loses_it_as_well(self):
        # EWMH's own "not visible to the user" flag, and the second signal
        # Muffin sets on an iconified window. Read alongside `WM_STATE`
        # rather than instead of it: a manager is free to set either, and
        # the two mean subtly different things -- ICCCM's Iconic is "the
        # user minimized it", `_NET_WM_STATE_HIDDEN` is "it is not on
        # screen", which also covers a shaded window.
        hidden = FakeWindow("Hidden", geom=(0, 0, 400, 300))
        hidden.wm_state = ["_NET_WM_STATE_HIDDEN"]
        self.gui._display._by_id[102] = hidden
        self.gui._display.root.client_list_ids = [100, 102]
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_a_normal_window_carrying_other_net_wm_states_still_wins_it(self):
        # The control for the test above: `_NET_WM_STATE` holds whatever
        # else the manager has set -- focused, maximized, above -- and none
        # of those make a window invisible. Only HIDDEN does.
        normal = FakeWindow("Normal", geom=(0, 0, 400, 300))
        normal.wm_state = ["_NET_WM_STATE_FOCUSED", "_NET_WM_STATE_MAXIMIZED_VERT"]
        normal.icccm_state = 1  # ICCCM NormalState
        self.gui._display._by_id[102] = normal
        self.gui._display.root.client_list_ids = [100, 102]
        self.assertEqual(self.gui.window_at(50, 50).title, "Normal")

    def test_a_window_whose_state_properties_cannot_be_read_still_wins_it(self):
        # A property that cannot be read is not evidence of hiding. The
        # map-state read above it is the existence probe -- that one failing
        # skips the window -- while an unreadable `WM_STATE` falls back to
        # what map state already said, which is the direction `_managed`
        # takes for the same reason.
        unreadable = FakeWindow("Unreadable", geom=(0, 0, 400, 300))
        original = unreadable.get_full_property

        def boom(atom, kind):
            # Only the two state properties: the window is otherwise
            # perfectly readable, so this isolates the fallback from a
            # window that has simply gone.
            if atom in ("WM_STATE", "_NET_WM_STATE"):
                raise Exception("BadWindow")
            return original(atom, kind)

        unreadable.get_full_property = boom
        self.gui._display._by_id[102] = unreadable
        self.gui._display.root.client_list_ids = [100, 102]
        self.assertEqual(self.gui.window_at(50, 50).title, "Unreadable")

    def test_a_window_closing_between_the_listing_and_the_map_state_read_is_skipped(
        self,
    ):
        # The same race the geometry read below guards against, one round trip
        # earlier: a window that has gone cannot be confirmed to be on screen,
        # and must not fail the hit test for every window still open.
        class ClosesBeforeAttributes(FakeWindow):
            def get_attributes(self):
                raise Exception("BadWindow")

        self.gui._display.root._children.append(ClosesBeforeAttributes("Closing"))
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_a_window_closing_between_the_listing_and_the_geometry_read_is_skipped(
        self,
    ):
        # A real race, not a hypothetical: windows() lists what exists at
        # that instant, and window_at() then reads each one's geometry in a
        # second, separate round trip -- a window closing in between must
        # not fail the whole hit test for every other window still open.
        class ClosesBeforeGeometry(FakeWindow):
            def get_geometry(self):
                raise Exception("BadWindow")

        self.gui._display.root._children.append(ClosesBeforeGeometry("Closing"))
        self.assertEqual(self.gui.window_at(50, 50).title, "Editor")

    def test_move_sends_net_moveresize_window_not_a_raw_configure(self):
        # Regression: a raw ConfigureWindow request sets position relative
        # to whatever the window manager reparented the client under, not
        # the screen -- the same mismatch geometry() already has to correct
        # for. move_window must go through the EWMH message instead, which
        # window managers are required to honour in screen coordinates.
        window = self.gui.windows()[0]
        self.gui.move_window(window, 50, 60)

        sent = _ROOT.sent_events
        self.assertEqual(len(sent), 1)
        message, mask = sent[0]
        self.assertEqual(message.window, window.handle)
        self.assertEqual(message.client_type, "_NET_MOVERESIZE_WINDOW")
        fmt, values = message.data
        self.assertEqual(fmt, 32)
        flags, x, y, _width, _height = values
        self.assertEqual((x, y), (50, 60))
        # Only x and y were requested -- width/height's presence bits (10, 11)
        # must stay clear so the window manager leaves the size alone.
        self.assertTrue(flags & (1 << 8))  # x present
        self.assertTrue(flags & (1 << 9))  # y present
        self.assertFalse(flags & (1 << 10))  # width absent
        self.assertFalse(flags & (1 << 11))  # height absent
        self.assertEqual(
            mask,
            self.gui._X.SubstructureRedirectMask | self.gui._X.SubstructureNotifyMask,
        )

    def test_resize_sets_only_the_size_presence_bits(self):
        window = self.gui.windows()[0]
        self.gui.resize_window(window, 500, 400)

        message, _mask = _ROOT.sent_events[0]
        flags, _x, _y, width, height = message.data[1]
        self.assertEqual((width, height), (500, 400))
        self.assertFalse(flags & (1 << 8))  # x absent
        self.assertFalse(flags & (1 << 9))  # y absent
        self.assertTrue(flags & (1 << 10))  # width present
        self.assertTrue(flags & (1 << 11))  # height present

    def test_moveresize_uses_static_gravity(self):
        # StaticGravity (10) is what lets the request position the window's
        # own corner exactly, without the window manager needing to know
        # the size of its own decorations.
        window = self.gui.windows()[0]
        self.gui.move_window(window, 0, 0)
        flags = _ROOT.sent_events[0][0].data[1][0]
        self.assertEqual(flags & 0xFF, 10)

    def test_moveresize_claims_a_user_action_not_an_application_request(self):
        # Bits 12-15 are EWMH's source indication. 2 is "pager/taskbar",
        # i.e. acting for the user; 1 is "the application itself", which
        # §9.11 lets a window manager treat differently -- demote, reorder
        # or ignore. close_window and maximize_window already send 2, and
        # move/resize claiming to be the application was the odd one out.
        window = self.gui.windows()[0]
        self.gui.move_window(window, 0, 0)
        flags = _ROOT.sent_events[0][0].data[1][0]
        self.assertEqual((flags >> 12) & 0xF, 2)

    def test_resize_claims_the_same_source_as_move(self):
        window = self.gui.windows()[0]
        self.gui.resize_window(window, 640, 480)
        flags = _ROOT.sent_events[0][0].data[1][0]
        self.assertEqual((flags >> 12) & 0xF, 2)

    def test_net_client_list_is_used_when_the_wm_maintains_it(self):
        # Regression: the tree walk sees a WM's decoration frames and any
        # client sub-windows alongside the toplevel, so one application can
        # be reported two or three times. _NET_CLIENT_LIST_STACKING is exactly the
        # toplevel set an EWMH window manager maintains -- no duplicates.
        self.gui._display.root.client_list_ids = [100, 101]
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

    def test_uses_the_stacking_property_not_the_unordered_one(self):
        # Regression: _NET_CLIENT_LIST (no ordering guarantee) is easy to
        # reach for instead of _NET_CLIENT_LIST_STACKING (guaranteed
        # bottom-to-top). window_at()'s "last match wins" hit-test depends
        # on that ordering; the wrong property would make it pick an
        # arbitrary overlapping window instead of the topmost one.
        root = self.gui._display.root
        original_get_full_property = root.get_full_property

        def strict_get_full_property(atom, kind):
            assert atom != "_NET_CLIENT_LIST", (
                "must query _NET_CLIENT_LIST_STACKING, not the "
                "unordered _NET_CLIENT_LIST"
            )
            return original_get_full_property(atom, kind)

        root.get_full_property = strict_get_full_property
        root.client_list_ids = [100, 101]
        self.gui.windows()  # raises via the assert above if this regresses

    def test_hit_test_honours_stacking_order_via_net_client_list(self):
        # Two overlapping windows: stacking order alone decides which one
        # window_at() reports, since the tree-walk fallback isn't involved.
        overlap_a = FakeWindow("Back", geom=(0, 0, 200, 200))
        overlap_b = FakeWindow("Front", geom=(0, 0, 200, 200))
        self.gui._display._by_id[200] = overlap_a
        self.gui._display._by_id[201] = overlap_b
        # Listed back-to-front: "Front" is last, i.e. topmost.
        self.gui._display.root.client_list_ids = [200, 201]
        self.assertEqual(self.gui.window_at(100, 100).title, "Front")

    def test_an_empty_client_list_is_an_answer(self):
        # A managed desktop with nothing open; read as "no such property" the
        # fallback reported the manager's own frames and panels.
        root = mock.Mock()
        root.get_full_property.return_value = mock.Mock(value=[])
        self.assertEqual(self.gui._client_list(root), [])
        root.get_full_property.return_value = None
        self.assertIsNone(self.gui._client_list(root))

    def test_falls_back_to_the_roots_children_without_net_client_list(self):
        # client_list_ids defaults to None -- an EWMH-unaware WM.
        self.assertIsNone(self.gui._display.root.client_list_ids)
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

    def test_tree_walk_skips_a_window_destroyed_mid_scan(self):
        # query_tree() on a destroyed window raises BadWindow; the walk must
        # skip that branch rather than aborting the whole scan. The title
        # read fails the same way, and that is what tells a window that has
        # gone from one that merely has no title -- now that an untitled
        # window is listed, a destroyed one must not list as untitled.
        class Destroyed:
            def query_tree(self):
                raise Exception("BadWindow")

            def get_wm_name(self):
                raise Exception("BadWindow")

        gone = Destroyed()
        self.gui._display.root._children.append(gone)
        titles = [w.title for w in self.gui.windows()]
        self.assertEqual(titles, ["Editor", "Browser"])

    def test_a_window_closing_between_the_managers_list_and_the_title_read_is_skipped(
        self,
    ):
        class Destroyed(FakeWindow):
            def get_wm_name(self):
                raise Exception("BadWindow")

        self.gui._display._by_id[102] = Destroyed("Closing")
        self.gui._display.root.client_list_ids = [100, 101, 102]
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

    def test_minimize_asks_the_manager_to_iconify_rather_than_unmapping(self):
        # Unmapping a window under a running window manager is an ICCCM
        # *withdraw*, not an iconify, and the two differ in the one way that
        # matters here: a withdrawn window comes off
        # `_NET_CLIENT_LIST_STACKING` altogether, so `windows()` stops
        # listing it and `minimize_window(w, minimized=False)` has no window
        # left to find -- the restore this method offers cannot be reached.
        # ICCCM 4.1.4's `WM_CHANGE_STATE` -> IconicState is the request that
        # means minimize, and a manager honouring it keeps the window listed
        # precisely so it can be brought back.
        window = self.gui.windows()[0]
        self.assertTrue(self.gui._has_window_manager)
        self.gui.minimize_window(window)
        # The manager does the unmapping; this backend must not do it itself.
        self.assertTrue(window.handle.mapped)
        self.assertEqual(len(_ROOT.sent_events), 1)
        message, mask = _ROOT.sent_events[0]
        self.assertIs(message.window, window.handle)
        self.assertEqual(message.client_type, "WM_CHANGE_STATE")
        fmt, values = message.data
        self.assertEqual(fmt, 32)
        self.assertEqual(values, [3, 0, 0, 0, 0])  # IconicState, ICCCM's value
        # Sent to the root with substructure redirection, the mask ICCCM
        # names for this message and the one every other manager request
        # here already uses.
        self.assertEqual(
            mask,
            self.gui._X.SubstructureRedirectMask | self.gui._X.SubstructureNotifyMask,
        )

    def test_an_icccm_only_manager_still_gets_the_iconify_request(self):
        """From PR #91 review: the EWMH check is the wrong gate for this.

        `_has_window_manager` asks whether an **EWMH** manager is running,
        both halves of the handshake intact. A manager can implement ICCCM's
        `WM_CHANGE_STATE` while publishing no `_NET_SUPPORTING_WM_CHECK` at
        all -- and for one of those, the bare `UnmapWindow` this fell back
        to is a *withdraw*, which is exactly the confusion this method was
        rewritten to stop. ICCCM 2.8 has such a manager own `WM_S0`.

        The absent handshake is modelled on the root rather than by
        patching `_has_window_manager` off. PR #91's third round made the
        point: the property reads the default root and the gate now reads
        the *window's* root, so patching the property would leave the real
        read underneath to answer "managed" from this fake's default and
        the ICCCM branch below would never be reached.
        """
        window = self.gui.windows()[0]
        # No EWMH handshake, but somebody owns the screen's selection.
        self.gui._display.root.supporting_wm = None
        self.gui._display.icccm_owner = object()
        try:
            self.assertFalse(self.gui._has_window_manager, "the fixture must be bare")
            self.assertTrue(self.gui._manages_screen(window.handle))
            _ROOT.sent_events.clear()
            self.gui.minimize_window(window)
        finally:
            self.gui._display.icccm_owner = None
        self.assertTrue(window.handle.mapped, "this backend unmapped it itself")
        self.assertEqual(len(_ROOT.sent_events), 1)
        message, _mask = _ROOT.sent_events[0]
        self.assertEqual(message.client_type, "WM_CHANGE_STATE")

    def test_a_bare_server_with_no_manager_at_all_still_unmaps(self):
        # The path that must not change: with nobody owning the screen there
        # is no manager to act on a client message, and the direct map/unmap
        # is the only thing that does anything.
        window = self.gui.windows()[0]
        self.gui._display.root.supporting_wm = None
        self.gui._display.icccm_owner = None
        self.assertFalse(self.gui._manages_screen(window.handle))
        _ROOT.sent_events.clear()
        self.gui.minimize_window(window)
        self.assertFalse(window.handle.mapped, "the bare path must unmap")
        self.assertEqual(_ROOT.sent_events, [])

    def test_the_manager_is_asked_about_the_windows_own_screen(self):
        """From PR #91 review: `WM_S0` is only the default screen's selection.

        Separate X screens each have their own root, their own manager and
        their own `WM_S<n>`, and `windows()` lists across all of them. A
        window on `:0.1` whose manager owns `WM_S1` was asked about with
        `WM_S0`, answered "no manager", and took the `UnmapWindow` path --
        the withdraw, on a managed window, which is the exact regression
        this check exists to prevent.
        """
        display = self.gui._display
        second = FakeWindow("", geom=(0, 0, 1280, 1024))
        remote = FakeWindow("Editor on the second screen", geom=(0, 0, 640, 480))
        second._children = [remote]
        remote._parent = second
        display.extra_roots = [second]
        # Nobody manages either screen by EWMH; somebody owns WM_S1.
        display.root.supporting_wm = None
        second.supporting_wm = None
        display.icccm_owner = None
        display.selection_owners = {"WM_S1": object()}
        self.assertEqual(self.gui._screen_number_of(remote), 1)
        self.assertTrue(
            self.gui._manages_screen(remote),
            "the window's own screen is managed",
        )
        # And the window on screen 0 still gets screen 0's answer.
        self.assertFalse(self.gui._manages_screen(self.gui.windows()[0].handle))
        self.assertIn("WM_S1", display.selections_asked)

    def test_an_ewmh_manager_on_screen_zero_does_not_answer_for_screen_one(self):
        """From PR #91's third round: the EWMH shortcut read the wrong root.

        The reversed arrangement of the test above, and the one the
        second round's fix did not cover: screen 0 has a manager and
        screen 1 has none. `_has_window_manager` reads the *default* root,
        so the shortcut answered "managed" for a screen-1 window, the
        iconify went out as a client message to screen 1's root with
        nobody listening -- a silent no-op -- and the `UnmapWindow` that
        would have minimized it was skipped. The window stayed visible.
        """
        display = self.gui._display
        second = FakeWindow("", geom=(0, 0, 1280, 1024))
        remote = FakeWindow("Editor on the second screen", geom=(0, 0, 640, 480))
        second._children = [remote]
        remote._parent = second
        display.extra_roots = [second]
        # Screen 0 is managed -- the fake's default handshake -- and screen 1
        # has neither an EWMH manager nor an owner for WM_S1.
        second.supporting_wm = None
        display.icccm_owner = None
        display.selection_owners = {}
        self.assertTrue(self.gui._has_window_manager, "screen 0 is managed")
        self.assertTrue(self.gui._manages_screen(display.editor))
        self.assertFalse(
            self.gui._manages_screen(remote),
            "screen 0's manager answered for screen 1",
        )
        # And the operation follows the gate: the unmanaged screen takes the
        # direct unmap rather than a client message nothing would act on.
        # A raw handle, which `_handle` takes as readily as a `Window`: this
        # window is on a root the fixture's `windows()` does not walk.
        _ROOT.sent_events.clear()
        self.gui.minimize_window(remote)
        self.assertFalse(remote.mapped, "the unmanaged screen must unmap")
        self.assertEqual(_ROOT.sent_events, [])
        self.assertIn("WM_S1", display.selections_asked)

    def test_restore_reads_activation_support_from_the_windows_own_screen(self):
        """From PR #91's third round: `_advertises` read the default root too.

        `_NET_SUPPORTED` is a per-root property and each screen's manager
        advertises its own. Read off screen 0, a screen-1 window under a
        manager that *does* list `_NET_ACTIVE_WINDOW` took the `map()`
        fallback -- and on a manager that iconifies without unmapping,
        MapWindow on an already-mapped window is defined to do nothing, so
        the window stayed minimized with no way back.

        The client message itself is asserted on `_ROOT`, which is where
        this fake funnels every `send_event`; the subject here is which
        root the *advertisement* was read from.
        """
        display = self.gui._display
        second = FakeWindow("", geom=(0, 0, 1280, 1024))
        remote = FakeWindow("Editor on the second screen", geom=(0, 0, 640, 480))
        second._children = [remote]
        remote._parent = second
        display.extra_roots = [second]
        # Screen 1's manager advertises activation; screen 0's does not.
        display.root.net_supported = ("_NET_WM_STATE",)
        second.net_supported = _WM_ADVERTISED
        self.assertEqual(self.gui._screen_number_of(remote), 1)
        _ROOT.sent_events.clear()
        self.gui.minimize_window(remote, minimized=False)
        self.assertEqual(len(_ROOT.sent_events), 1, "screen 0's answer was used")
        message, _mask = _ROOT.sent_events[0]
        self.assertEqual(message.client_type, "_NET_ACTIVE_WINDOW")

    def test_each_screens_advertisement_is_cached_separately(self):
        # One slot handed the second screen the first screen's answer for a
        # second -- the cache turning a per-screen property into a shared one.
        display = self.gui._display
        second = FakeWindow("", geom=(0, 0, 1280, 1024))
        display.extra_roots = [second]
        display.root.net_supported = ("_NET_WM_STATE",)
        second.net_supported = _WM_ADVERTISED
        self.assertFalse(self.gui._advertises("_NET_ACTIVE_WINDOW"))
        self.assertTrue(self.gui._advertises("_NET_ACTIVE_WINDOW", screen=1))
        self.assertFalse(self.gui._advertises("_NET_ACTIVE_WINDOW", screen=0))

    def test_an_unreadable_handle_falls_back_to_the_default_screen(self):
        # A handle from another backend's namespace has no query_tree at
        # all. Deciding which protocol to use must not raise here -- the
        # operation itself reports the window that is not there.
        self.assertEqual(self.gui._screen_number_of("{a-kwin-uuid}"), 0)

    def test_restoring_asks_the_manager_to_activate_rather_than_mapping(self):
        # Regression, measured live on Mint under Muffin: this used to be a
        # MapWindow request on both paths, on the ICCCM reading that a
        # client leaves Iconic by asking for its window to be mapped. That
        # reading assumes the manager unmapped the window to iconify it.
        # Muffin does not -- it leaves the client mapped and `IsViewable`
        # (see the hit-test tests above) -- and MapWindow on an
        # already-mapped window is defined by the X protocol as having no
        # effect, so no MapRequest was generated, the manager never heard
        # anything, and `minimize_window(w, False)` left the window
        # iconified for good. 0.34.0 could restore a window because it had
        # *withdrawn* it; 0.35.0 could not restore one it had iconified.
        #
        # `_NET_ACTIVE_WINDOW` is the manager's own un-iconify route and is
        # measured working on both shapes: Muffin (never unmaps) and
        # metacity (does unmap) each took the window Iconic -> Normal.
        window = self.gui.windows()[0]
        self.assertTrue(self.gui._has_window_manager)
        window.handle.icccm_state = 3  # iconified, and still mapped
        maps = []
        window.handle.map = lambda onerror=None: maps.append("map")
        _ROOT.sent_events.clear()
        self.gui.minimize_window(window, minimized=False)
        # The manager does the mapping; a MapWindow here would be the no-op.
        self.assertEqual(maps, [])
        self.assertEqual(len(_ROOT.sent_events), 1)
        message, mask = _ROOT.sent_events[0]
        self.assertIs(message.window, window.handle)
        self.assertEqual(message.client_type, "_NET_ACTIVE_WINDOW")
        fmt, values = message.data
        self.assertEqual(fmt, 32)
        # EWMH's own layout: l[0] the source indication -- 2, "direct user
        # action", the same value close_window and maximize_window send --
        # l[1] the timestamp, l[2] the requestor's currently-active window,
        # which this has none of.
        self.assertEqual(values, [2, self.gui._X.CurrentTime, 0, 0, 0])
        self.assertEqual(
            mask,
            self.gui._X.SubstructureRedirectMask | self.gui._X.SubstructureNotifyMask,
        )

    def test_restoring_maps_the_window_where_there_is_no_window_manager(self):
        # The other half of the split the minimize side already makes. With
        # nothing listening a ClientMessage goes nowhere, and with nothing
        # managing the window it really is unmapped -- so MapWindow is both
        # the only route and a working one.
        self.gui._display.root.supporting_wm = None
        window = self.gui.windows()[0]
        window.handle.unmap()
        _ROOT.sent_events.clear()
        self.gui.minimize_window(window, minimized=False)
        self.assertTrue(window.handle.mapped)
        self.assertEqual(_ROOT.sent_events, [])

    def test_restoring_falls_back_to_the_map_without_the_activate_hint(self):
        # This test asserted a refusal, and the refusal was a trap of this
        # release's own making. The iconify half is ICCCM's
        # `WM_CHANGE_STATE`, which `_NET_SUPPORTED` does not describe and
        # which is therefore never withheld -- so on a manager that
        # iconifies while listing no `_NET_ACTIVE_WINDOW`, a caller could
        # minimize a window and then be told it could not be restored,
        # with nothing else on offer. The map is what 0.34.0 sent, it is
        # correct for every manager that iconifies by unmapping (metacity,
        # measured), and on one that does not unmap it is a protocol no-op
        # -- no worse than the refusal, and a case Mutter and Muffin never
        # reach, both listing the hint.
        self.gui._display.root.net_supported = ("_NET_MOVERESIZE_WINDOW",)
        window = self.gui.windows()[0]
        window.handle.icccm_state = 3
        _ROOT.sent_events.clear()
        window.handle.mapped = False
        self.gui.minimize_window(window, minimized=False)
        self.assertTrue(window.handle.mapped, "the restore must try the map")
        self.assertEqual(_ROOT.sent_events, [], "and send the manager nothing")
        # And the minimize direction is unaffected either way.
        self.gui.minimize_window(window)
        self.assertEqual(len(_ROOT.sent_events), 1)
        self.assertEqual(_ROOT.sent_events[0][0].client_type, "WM_CHANGE_STATE")

    def test_minimize_unmaps_where_there_is_no_window_manager(self):
        # With nothing listening, a ClientMessage goes nowhere and nothing
        # errors -- the trap `_moveresize` measured on a bare Xvfb -- so
        # unmapping is the only thing that takes the window off the screen.
        # That is why WINDOW_MINIMIZE is deliberately not among
        # `_NEEDS_WINDOW_MANAGER`, and the unmap path is what keeps the
        # claim true.
        self.gui._display.root.supporting_wm = None
        window = self.gui.windows()[0]
        self.gui.minimize_window(window)
        self.assertFalse(window.handle.mapped)
        self.assertEqual(_ROOT.sent_events, [])

    def test_a_failed_iconify_request_reports_the_error_the_server_sent_later(self):
        # The managed path sends its request to the root, so the asynchronous
        # error arrives there -- the unmap path's own case is covered by
        # TestAForeignHandleOnAControlPath.
        class Gone(Exception):
            def __str__(self):
                return "BadWindow"

        window = self.gui.windows()[0]
        _ROOT.async_error = Gone()
        self.addCleanup(setattr, _ROOT, "async_error", None)
        with self.assertRaises(WindowNotFound) as caught:
            self.gui.minimize_window(window)
        self.assertIn("window is gone", str(caught.exception))

    def test_maximize_sends_net_wm_state_with_both_atoms(self):
        # One message naming both MAXIMIZED atoms -- EWMH lets a message
        # carry two properties exactly so a maximize is one request, not
        # two half-maximized intermediate states.
        window = self.gui.windows()[0]
        self.gui.maximize_window(window)
        message, mask = _ROOT.sent_events[0]
        self.assertIs(message.window, window.handle)
        self.assertEqual(
            mask,
            self.gui._X.SubstructureRedirectMask | self.gui._X.SubstructureNotifyMask,
        )
        self.assertEqual(message.client_type, "_NET_WM_STATE")
        fmt, values = message.data
        self.assertEqual(fmt, 32)
        action, vert, horz, source, _zero = values
        self.assertEqual(action, 1)  # add
        self.assertEqual(
            {vert, horz},
            {"_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ"},
        )
        self.assertEqual(source, 2)
        _ROOT.sent_events.clear()
        self.gui.maximize_window(window, maximized=False)
        message, _mask = _ROOT.sent_events[0]
        self.assertEqual(message.data[1][0], 0)  # remove

    def test_is_window_maximized_needs_both_atoms(self):
        # A half-maximized (tiled-to-one-edge) window carries exactly one
        # of the pair, and is not what maximize_window ever sets.
        window = self.gui.windows()[0]
        self.assertFalse(self.gui.is_window_maximized(window))
        window.handle.wm_state = ["_NET_WM_STATE_MAXIMIZED_VERT"]
        self.assertFalse(self.gui.is_window_maximized(window))
        window.handle.wm_state = [
            "_NET_WM_STATE_MAXIMIZED_VERT",
            "_NET_WM_STATE_MAXIMIZED_HORZ",
        ]
        self.assertTrue(self.gui.is_window_maximized(window))

    def test_close_sends_net_close_window_to_the_root(self):
        # The EWMH request, so the manager forwards it to the client as an
        # ordinary WM_DELETE_WINDOW and the application keeps its "Save
        # changes?" say -- never XDestroyWindow.
        window = self.gui.windows()[0]
        self.gui.close_window(window)
        sent = _ROOT.sent_events
        self.assertEqual(len(sent), 1)
        message, mask = sent[0]
        self.assertIs(message.window, window.handle)
        self.assertEqual(message.client_type, "_NET_CLOSE_WINDOW")
        # The same mask _moveresize uses: requests *to the manager* about a
        # window go to the root with substructure redirection.
        self.assertEqual(
            mask,
            self.gui._X.SubstructureRedirectMask | self.gui._X.SubstructureNotifyMask,
        )
        fmt, values = message.data
        self.assertEqual(fmt, 32)
        # data.l[0] is the timestamp slot, l[1] the source indicator: 2,
        # "direct user action", the value that entitles the request to be
        # honoured now rather than demoted like an application's own
        # unsolicited one.
        self.assertEqual(values[0], self.gui._X.CurrentTime)
        self.assertEqual(values[1], 2)
        self.assertEqual(values[2:], [0, 0, 0])

    def test_is_window_viewable_reads_map_state(self):
        window = self.gui.windows()[0]
        self.assertTrue(self.gui.is_window_viewable(window))
        # Unmapped directly, which is what the window manager does to the
        # client when it iconifies it. This used to go through
        # `minimize_window`, but that now asks the manager to iconify
        # instead of unmapping the window itself -- see
        # `test_minimize_asks_the_manager_to_iconify_rather_than_unmapping`
        # -- and nothing in this fake plays the manager's part.
        window.handle.unmap()
        self.assertFalse(self.gui.is_window_viewable(window))

    def test_is_window_viewable_is_false_for_an_iconified_window_still_mapped(self):
        # The same Muffin measurement as the hit-test pair above, and the
        # same defect: asking map state alone, this answered True for a
        # window the user had minimized and could not see. Measured live on
        # Mint under Muffin, where `gui.windows()` listed it, `geometry()`
        # answered its last rectangle, and `is_window_viewable()` said True
        # while a screenshot of that rectangle showed the wallpaper.
        #
        # It is also what the sibling backends already answer: COSMIC's
        # `is_window_viewable` is literally "whether `window` is not
        # minimized", so x11 saying True here disagreed with its own
        # composite partners about the same window.
        window = self.gui.windows()[0]
        self.assertTrue(self.gui.is_window_viewable(window))
        window.handle.icccm_state = 3  # ICCCM IconicState, nothing unmapped
        self.assertTrue(window.handle.mapped)
        self.assertFalse(self.gui.is_window_viewable(window))

    def test_is_window_viewable_is_false_for_a_window_marked_hidden(self):
        # EWMH's flag, read for the same reason and through the same helper
        # the hit test uses -- the two must not be able to drift.
        window = self.gui.windows()[0]
        window.handle.wm_state = ["_NET_WM_STATE_HIDDEN"]
        self.assertFalse(self.gui.is_window_viewable(window))

    def test_a_foreign_handle_is_not_reported_as_a_vanished_window(self):
        """A handle from another backend is not an X11 window at all.

        Measured live on KDE Wayland with a composite of kwinevents + x11:
        `screenshot(window=...)` on a native Wayland window reported
        "window is gone: 'str' object has no attribute 'get_geometry'" --
        about a window that was open the whole time, leaking python-xlib's
        own type error. x11 simply cannot see a Wayland client.
        """
        for call in (
            lambda: self.gui.geometry("{a-kwin-uuid}"),
            lambda: self.gui.is_window_viewable("{a-kwin-uuid}"),
            lambda: self.gui.is_window_maximized("{a-kwin-uuid}"),
            # The last window-taking read with no `_unreadable` discipline:
            # it leaked python-xlib's own `AttributeError: 'str' object has
            # no attribute 'xtest_compare_cursor'`, measured live, which no
            # caller catching `PyGUITestError` can see coming.
            lambda: self.gui.is_window_cursor("{a-kwin-uuid}", 68),
        ):
            with self.subTest(call=call):
                with self.assertRaises(WindowNotFound) as ctx:
                    call()
                message = str(ctx.exception)
                self.assertIn("not an X11 window handle", message)
                self.assertIn("str", message)
                self.assertNotIn("window is gone", message)

    def test_a_destroyed_window_is_still_reported_as_gone(self):
        """The other half: a real Xlib failure keeps the old sentence."""

        class Destroyed:
            def get_geometry(self):
                raise Exception("BadWindow")

        with self.assertRaises(WindowNotFound) as ctx:
            self.gui.geometry(Destroyed())
        self.assertIn("window is gone", str(ctx.exception))

    def test_is_window_viewable_for_a_destroyed_window(self):
        class Destroyed:
            def get_attributes(self):
                raise Exception("BadWindow")

        with self.assertRaises(WindowNotFound):
            self.gui.is_window_viewable(Destroyed())

    def test_is_window_cursor_for_a_destroyed_window(self):
        # XTestCompareCursorWithWindow takes a window like every other read
        # here, so a window destroyed before the question is asked has to
        # answer the same way. It raised raw `Xlib.error.BadWindow` instead,
        # measured live against a window destroyed a moment earlier -- the
        # one window-taking method in this backend with no `_unreadable`
        # discipline at all.
        class Destroyed(FakeWindow):
            def xtest_compare_cursor(self, cursor):
                raise Exception("BadWindow")

        with self.assertRaises(WindowNotFound) as caught:
            self.gui.is_window_cursor(Destroyed(), 68)
        self.assertIn("window is gone", str(caught.exception))


class TestAForeignHandleOnAControlPath(X11TestCase):
    """A Window another backend issued fails typed, not with AttributeError.

    `_unreadable` covered every path that *reads* a window -- geometry,
    viewability, maximized state, capture -- and none of the ones that act on
    it, so one foreign handle raised `WindowNotFound` from `geometry()` and a
    bare `AttributeError` from `move_window()`, which a caller catching
    `PyGUITestError` cannot see coming.

    Reachable wherever a member that cannot place windows is the one listing
    them, which on a COSMIC or niri session composing `x11` alongside the
    compositor's own backend is the normal case: those hand out
    `zcosmic_toplevel_handle_v1` ids (high bit set) and KWin UUID strings,
    and `CompositeBackend._rehomed` returns the original handle untouched
    whenever it cannot find a unique counterpart to swap it for.
    """

    FOREIGN = (0xFF000001, "{uuid-1}")

    def _assert_typed(self, call):
        for handle in self.FOREIGN:
            with self.subTest(handle=handle):
                with self.assertRaises(WindowNotFound) as caught:
                    call(handle)
                self.assertIn("not an X11 window handle", str(caught.exception))

    def test_move_window_refuses_it(self):
        self._assert_typed(lambda handle: self.gui.move_window(handle, 50, 60))

    def test_resize_window_refuses_it(self):
        self._assert_typed(lambda handle: self.gui.resize_window(handle, 700, 500))

    def test_activate_window_refuses_it(self):
        self._assert_typed(self.gui.activate_window)

    def test_lower_window_refuses_it(self):
        self._assert_typed(self.gui.lower_window)

    def test_a_refusal_about_a_live_window_is_not_reported_as_gone(self):
        # Measured live: a minimized window's refused SetInputFocus
        # (BadMatch) read "window is gone" while the window was listed.
        from Xlib import error

        editor = self.gui._display.editor

        def refuse(onerror=None, **kw):
            raise error.BadMatch("BadMatch")

        editor.configure = refuse
        with self.assertRaises(PyGUITestError) as raised:
            self.gui.lower_window(editor)
        self.assertNotIsInstance(raised.exception, WindowNotFound)
        self.assertIn("still exists", str(raised.exception))

    def test_bad_window_and_bad_drawable_still_mean_gone(self):
        from Xlib import error

        editor = self.gui._display.editor
        for kind in (error.BadWindow, error.BadDrawable):

            def refuse(onerror=None, kind=kind, **kw):
                raise kind(kind.__name__)

            editor.configure = refuse
            with self.subTest(kind=kind.__name__), self.assertRaises(WindowNotFound):
                self.gui.lower_window(editor)

    def test_activating_a_minimized_window_is_refused_by_name(self):
        # Unmapped (metacity, marco, xfwm4) and iconified-but-mapped
        # (Mutter, Muffin) both: neither is focused, neither is "gone".
        editor = self.gui._display.editor
        for label, arrange in (
            ("unmapped", lambda: setattr(editor, "mapped", False)),
            ("iconic", lambda: setattr(editor, "icccm_state", 3)),
        ):
            editor.mapped, editor.icccm_state = True, None
            editor.focused, editor.configured = False, {}
            arrange()
            with self.subTest(label), self.assertRaises(PyGUITestError) as raised:
                self.gui.activate_window(editor)
            self.assertNotIsInstance(raised.exception, WindowNotFound)
            self.assertIn("minimize_window(window, False)", str(raised.exception))
            self.assertFalse(editor.focused)
            self.assertEqual(editor.configured, {})

    def test_activating_a_showing_window_raises_and_focuses_it(self):
        editor = self.gui._display.editor
        self.gui.activate_window(editor)
        self.assertTrue(editor.focused)
        self.assertEqual(editor.configured, {"stack_mode": self.gui._X.Above})

    def test_set_window_title_refuses_it(self):
        self._assert_typed(lambda handle: self.gui.set_window_title(handle, "x"))

    def test_minimize_window_refuses_it(self):
        self._assert_typed(self.gui.minimize_window)

    def test_a_no_reply_request_reports_the_error_the_server_sent_later(self):
        # The requests these paths send expect no reply, so python-xlib
        # cannot raise at the call site: the server's BadWindow arrives
        # afterwards and the default handler prints it. Measured on a private
        # Xvfb against a window destroyed a moment earlier, every one of
        # these returned with no error while "X protocol error: BadWindow"
        # went to stderr -- a success reported for a window that was gone.
        class Gone(Exception):
            """Stands in for Xlib.error.BadWindow, which is also an Exception."""

            def __str__(self):
                return "BadWindow"

        # `minimize_window` only reaches an UnmapWindow request where no
        # window manager is running; with one it asks the manager to iconify
        # instead, and that request's late error arrives at the root --
        # covered by TestWindows'
        # `test_a_failed_iconify_request_reports_the_error_the_server_sent_later`.
        # The other three need no manager either way.
        self.gui._display.root.supporting_wm = None
        for label, call in (
            ("lower_window", lambda w: self.gui.lower_window(w)),
            ("set_window_title", lambda w: self.gui.set_window_title(w, "gone")),
            ("minimize_window", lambda w: self.gui.minimize_window(w)),
            ("activate_window", lambda w: self.gui.activate_window(w)),
        ):
            with self.subTest(call=label):
                window = self.gui.windows()[0].handle
                window.async_error = Gone()
                with self.assertRaises(WindowNotFound) as caught:
                    call(window)
                self.assertIn("window is gone", str(caught.exception))
                window.async_error = None

    def test_a_collected_error_is_not_also_printed_to_stderr(self):
        # The handler `_controlling` yields has to *claim* the error, and
        # claiming it in python-xlib means returning something true:
        # parse_error_response treats a falsy return as "this handler did not
        # deal with it" and runs the default handler, which prints. The
        # handler was `lambda error, request=None: collected.append(error)`,
        # and `list.append` returns None -- so the error was collected,
        # raised as a typed `WindowNotFound`, *and* printed. Measured on a
        # live Xvfb against a window destroyed a moment earlier: the typed
        # error arrived and "X protocol error: BadWindow ..." went to stderr
        # with it, which is noise a caller cannot suppress and a line in a
        # test run's output that belongs to nothing.
        import contextlib
        import io

        class Gone(Exception):
            def __str__(self):
                return "BadWindow"

        captured = io.StringIO()
        window = self.gui.windows()[0].handle
        window.async_error = Gone()
        self.addCleanup(setattr, window, "async_error", None)
        with contextlib.redirect_stderr(captured):
            with self.assertRaises(WindowNotFound):
                self.gui.lower_window(window)
        self.assertEqual(captured.getvalue(), "")

    def test_a_destroyed_window_still_reads_as_gone_not_as_foreign(self):
        # The control condition: `_controlling` wraps `Exception` rather than
        # `AttributeError` precisely because `_unreadable` is what tells the
        # two apart, so collapsing them into one message would be the easy
        # mistake here. A real window that has been destroyed makes Xlib
        # raise, and "window is gone" is the right answer for it.
        class Destroyed:
            def get_geometry(self):
                raise Exception("BadWindow")

            def configure(self, **kwargs):
                raise Exception("BadWindow")

        for call in (
            lambda handle: self.gui.move_window(handle, 50, 60),
            self.gui.lower_window,
        ):
            with self.assertRaises(WindowNotFound) as caught:
                call(Destroyed())
            self.assertIn("window is gone", str(caught.exception))
            self.assertNotIn("not an X11 window handle", str(caught.exception))


class TestClientDrawnShadow(X11TestCase):
    """A client-side-decorated window is smaller than its X window.

    Under a compositing manager a GTK3 or GTK4 toplevel draws a translucent
    shadow inside its own X window and declares the margin in
    _GTK_FRAME_EXTENTS. Measured live on GhostBSD's marco with the GTK4
    torture fixture: the X window (0, 28, 1024, 716) carried [30, 30, 24, 41],
    and the window the user sees -- header bar top edge at y=52, 964 wide --
    was that rectangle with the margin taken off. Reporting the raw X window
    had the accessibility backend read the 65px of shadow in the height as a
    server-side titlebar and place every control 10px too low.

    Every answer about the rectangle has to agree: geometry() reports the
    visible window, window_at() hits by it, move_window/resize_window take it
    (StaticGravity positions the X window's own corner, a margin away), and
    a window capture reads it.
    """

    # The marco measurement, verbatim.
    _X_WINDOW = (0, 28, 1024, 716)
    _EXTENTS = (30, 30, 24, 41)
    _VISIBLE = (30, 52, 964, 651)

    def _shadowed(self, geom=_X_WINDOW, extents=_EXTENTS):
        window = FakeWindow("Shadowed", geom=geom, wm_class=("app", "App"))
        window.frame_extents = extents
        return window

    def test_geometry_is_the_window_inside_the_shadow(self):
        self.assertEqual(self.gui.geometry(self._shadowed()), self._VISIBLE)

    def test_a_window_declaring_no_margin_is_reported_whole(self):
        self.assertEqual(
            self.gui.geometry(self._shadowed(extents=None)), self._X_WINDOW
        )
        self.assertEqual(
            self.gui.geometry(self._shadowed(extents=(0, 0, 0, 0))), self._X_WINDOW
        )

    def test_the_margin_is_read_fresh_on_every_call(self):
        # The shadow is not a constant of the window: GTK drops it to zero
        # when the window is maximized or tiled, clears it when the
        # compositor goes away (no compositing, no translucent shadow), and
        # resizes it with the theme. Each answer has to be for the window
        # as it is now, so nothing about the margin may be cached.
        window = self._shadowed()
        self.assertEqual(self.gui.geometry(window), self._VISIBLE)
        window.frame_extents = (0, 0, 0, 0)  # maximized, or compositing off
        self.assertEqual(self.gui.geometry(window), self._X_WINDOW)
        window.frame_extents = (10, 10, 8, 14)  # a theme with a tighter shadow
        self.assertEqual(self.gui.geometry(window), (10, 36, 1004, 694))
        self.gui.move_window(window, 100, 200)
        self.assertEqual(_ROOT.sent_events[-1][0].data[1][1:3], [90, 192])
        window.frame_extents = None  # the property withdrawn altogether
        self.assertEqual(self.gui.geometry(window), self._X_WINDOW)
        self.gui.move_window(window, 100, 200)
        self.assertEqual(_ROOT.sent_events[-1][0].data[1][1:3], [100, 200])

    def test_a_margin_that_would_swallow_the_window_is_ignored(self):
        # A window shrunk below its own declared shadow -- a client mid-unmap
        # or a stale property -- must not come back negative or empty.
        self.assertEqual(
            self.gui.geometry(self._shadowed(geom=(0, 28, 60, 65))), (0, 28, 60, 65)
        )
        self.assertEqual(
            self.gui.geometry(self._shadowed(geom=(0, 28, 61, 65))), (0, 28, 61, 65)
        )
        self.assertEqual(
            self.gui.geometry(self._shadowed(geom=(0, 28, 61, 66))),
            (30, 52, 1, 1),
        )

    def test_a_malformed_property_is_ignored(self):
        for extents in ((30, 30), (30, -1, 24, 41), ("30", "x", 24, 41)):
            with self.subTest(extents=extents):
                self.assertEqual(
                    self.gui.geometry(self._shadowed(extents=extents)),
                    self._X_WINDOW,
                )

    def test_a_property_read_that_fails_is_not_a_missing_window(self):
        # get_geometry() has already answered, so the window exists; a
        # property read failing after it (a client racing its own unmap)
        # means no margin to subtract, not WindowNotFound.
        class PropertyFails(FakeWindow):
            def get_full_property(self, atom, kind):
                if atom == "_GTK_FRAME_EXTENTS":
                    raise Exception("BadWindow")
                return super().get_full_property(atom, kind)

        window = PropertyFails("Shadowed", geom=self._X_WINDOW)
        window.frame_extents = self._EXTENTS
        self.assertEqual(self.gui.geometry(window), self._X_WINDOW)

    def test_hit_test_reaches_the_window_beneath_the_shadow(self):
        # The shadow is translucent and a click in it reaches what is
        # underneath, so a point there is not inside the shadowed window.
        # X window (300, 300, 400, 300): visible (330, 324, 340, 235).
        window = self._shadowed(geom=(300, 300, 400, 300))
        self.gui._display.root._children.append(window)
        self.assertEqual(self.gui.window_at(310, 310).title, "Editor")
        self.assertEqual(self.gui.window_at(340, 340).title, "Shadowed")
        self.assertEqual(self.gui.window_at(669, 558).title, "Shadowed")
        self.assertEqual(self.gui.window_at(670, 559).title, "Editor")

    def test_move_puts_the_visible_corner_at_the_point(self):
        window = self._shadowed()
        self.gui.move_window(window, 100, 200)
        message, _mask = _ROOT.sent_events[0]
        flags, x, y, _width, _height = message.data[1]
        self.assertEqual((x, y), (70, 176))
        self.assertTrue(flags & (1 << 8) and flags & (1 << 9))
        self.assertFalse(flags & (1 << 10) or flags & (1 << 11))
        # A manager honouring StaticGravity puts the X window's corner where
        # the message said; geometry() then reads back what was asked for.
        window._root_pos = (x, y)
        self.assertEqual(self.gui.geometry(window)[:2], (100, 200))

    def test_resize_sizes_the_visible_window(self):
        window = self._shadowed()
        self.gui.resize_window(window, 500, 400)
        message, _mask = _ROOT.sent_events[0]
        flags, _x, _y, width, height = message.data[1]
        self.assertEqual((width, height), (560, 465))
        self.assertFalse(flags & (1 << 8) or flags & (1 << 9))
        self.assertTrue(flags & (1 << 10) and flags & (1 << 11))
        window._geom = window._geom[:2] + (width, height)
        self.assertEqual(self.gui.geometry(window)[2:], (500, 400))

    def test_moving_a_shadowed_window_to_the_origin_is_not_an_overflow(self):
        # The margin subtraction makes the request's x and y *negative* for
        # any destination inside the shadow -- `move_window(w, 0, 0)` on this
        # window asks for (-30, -24) -- and EWMH's x/y are signed, so that is
        # a legitimate request. python-xlib packs format-32 data through
        # `array('I')` though, which is unsigned: measured against a live
        # Xvfb, the construction raised `OverflowError: can't convert
        # negative value to unsigned int`, `_controlling` collected it, and
        # `move_window` reported `WindowNotFound: window is gone` about a
        # window that was mapped and on screen the whole time.
        window = self._shadowed()
        self.gui.move_window(window, 0, 0)
        flags, x, y, _width, _height = _ROOT.sent_events[0][0].data[1]
        # Two's complement, which is what a 32-bit signed field is on the
        # wire -- the manager reads the same bits back as -30 and -24.
        self.assertEqual((x, y), (-30 & 0xFFFFFFFF, -24 & 0xFFFFFFFF))
        self.assertTrue(flags & (1 << 8) and flags & (1 << 9))

    def test_a_window_moved_off_the_left_edge_survives_too(self):
        # The same packing, reached without a shadow at all: a window parked
        # partly off-screen is an ordinary thing to ask for, and EWMH's
        # signed coordinates are what make it expressible.
        window = self._shadowed(extents=None)
        self.gui.move_window(window, -200, -100)
        _flags, x, y, _width, _height = _ROOT.sent_events[0][0].data[1]
        self.assertEqual((x, y), (-200 & 0xFFFFFFFF, -100 & 0xFFFFFFFF))

    def test_a_window_without_a_margin_moves_and_resizes_unshifted(self):
        window = self._shadowed(extents=None)
        self.gui.move_window(window, 100, 200)
        self.gui.resize_window(window, 500, 400)
        self.assertEqual(_ROOT.sent_events[0][0].data[1][1:3], [100, 200])
        self.assertEqual(_ROOT.sent_events[1][0].data[1][3:], [500, 400])

    def test_a_window_capture_is_the_window_inside_the_shadow(self):
        editor = self.gui._display.editor  # 800x600 at the origin
        editor.frame_extents = self._EXTENTS
        path = self.gui.capture(window=self.gui.windows()[0])
        self.addCleanup(os.unlink, path)
        # Read from (30, 24) for 740x535 -- banded, so the first request is
        # the first band and the bands add up to the visible height.
        self.assertEqual(editor.image_requests[0][:3], (30, 24, 740))
        self.assertEqual(sum(request[3] for request in editor.image_requests), 535)
        width, height, rows = TestCapture._decode(self, path)
        self.assertEqual((width, height), (740, 535))
        self.assertEqual((width, height), self.gui.geometry(editor)[2:])
        # The fake encodes each pixel's own position: the first pixel of the
        # image is the one at (30, 24) of the drawable.
        self.assertEqual(rows[0][0:3], bytes([30, 24, 0x40]))


class TestInput(X11TestCase):
    def test_typing_resolves_each_character_through_the_server_keymap(self):
        # Keymap-correct by construction -- what raw uinput cannot do.
        self.gui.type_text("ab")
        presses = list(self.gui._display.events)
        self.assertEqual(len(presses), 4)  # two chars, press + release each

    def test_capital_letters_are_shifted(self):
        # "Hello" typed lowercase was the bug: no shift meant every capital
        # arrived as its unshifted (lowercase) neighbour.
        self.gui.type_text("aB")
        events = list(self.gui._display.events)
        self.assertEqual(len(events), 6)
        keycodes = [detail for _etype, detail, _kw in events]
        shift, b = self.gui._keycode("Shift_L"), self.gui._keycode("B")
        # a is unshifted; B is bracketed by a Shift_L press and release around
        # its own keycode, rather than shift being held for the whole string.
        self.assertEqual(keycodes[:2], [self.gui._keycode("a")] * 2)
        self.assertEqual(keycodes[2:], [shift, b, b, shift])
        shift_presses = [etype for etype, detail, _kw in events if detail == shift]
        self.assertEqual(shift_presses, [self.gui._X.KeyPress, self.gui._X.KeyRelease])

    def _with_caps_lock_on(self):
        root = self.gui._display.root
        root.pointer_mask = 2  # X.LockMask
        self.addCleanup(setattr, root, "pointer_mask", 0x100)
        return root

    def test_typing_releases_caps_lock_and_puts_it_back(self):
        # Measured live on two window managers: with Caps Lock on,
        # type_text("Hello") put `hELLO` in a text field.
        root = self._with_caps_lock_on()
        self.gui.type_text("a")
        keycodes = [detail for _etype, detail, _kw in self.gui._display.events]
        a = self.gui._keycode("a")
        self.assertEqual(keycodes, [66, 66, a, a, 66, 66])
        self.assertTrue(root.pointer_mask & 2, "Caps Lock was not put back")

    def test_caps_lock_is_put_back_when_the_typing_fails(self):
        root = self._with_caps_lock_on()
        with self.assertRaises(CapabilityUnsupported):
            self.gui.type_text("a\N{SNOWMAN}")
        self.assertTrue(root.pointer_mask & 2)

    def test_typing_with_caps_lock_off_taps_no_lock_key(self):
        self.gui.type_text("a")
        keycodes = [detail for _etype, detail, _kw in self.gui._display.events]
        self.assertNotIn(66, keycodes)

    def test_a_caps_lock_that_will_not_release_is_refused_by_name(self):
        self._with_caps_lock_on()
        display = self.gui._display
        display.lock_toggles = False
        with self.assertRaises(CapabilityUnsupported) as raised:
            self.gui.type_text("a")
        self.assertIn("Caps Lock", str(raised.exception))
        # Nothing of the text itself was typed.
        a = self.gui._keycode("a")
        self.assertNotIn(a, [detail for _e, detail, _kw in display.events])

    def test_a_lock_with_no_key_bound_to_it_is_refused_by_name(self):
        self._with_caps_lock_on()
        self.gui._display.lock_keycodes = (0, 0)
        with self.assertRaises(CapabilityUnsupported) as raised:
            self.gui.type_text("a")
        self.assertIn("Caps Lock", str(raised.exception))
        self.assertEqual(list(self.gui._display.events), [])

    def test_a_button_the_pointer_state_has_no_bit_for_is_refused(self):
        # 1 << (7 + button) was applied to any number: -7 read bit 0, which
        # is Shift. Measured live -- True while Shift was held.
        self.gui._display.root.pointer_mask = 1  # ShiftMask
        self.addCleanup(setattr, self.gui._display.root, "pointer_mask", 0x100)
        for button in (-7, 0, 6, 7, 8):
            with self.subTest(button=button), self.assertRaises(ValueError):
                self.gui.is_button_pressed(button)
        self.assertFalse(self.gui.is_button_pressed(1))

    def _core_protocol_server(self):
        """Drop XKEYBOARD, leaving the legacy core keymap semantics."""
        self.gui._display.extensions = {"XTEST"}

    def test_an_altgr_character_holds_the_level3_key_not_nothing(self):
        # Measured live, and the worst kind of bug this file has: on
        # `setxkbmap -layout us,ru -variant intl,` the server flattens the
        # two XKB groups into one per-keycode list as
        # [q, Q, group-2, group-2, adiaeresis, Adiaeresis] -- group 1's
        # AltGr levels land at index 4 and 5, *after* group 2's. The old
        # code read that index as a shift level, found 4 in neither of its
        # two cases, and fell through to level 0 with no modifiers at all:
        # `type_text("ä")` pressed the unmodified key and typed "q". No
        # error, no warning, the wrong character.
        self.gui.type_text("ä")
        events = list(self.gui._display.events)
        level3 = self.gui._group_switch_keycode()
        key = self.gui._display.keysym_to_keycode(0xE4)
        self.assertEqual(key, 24)
        self.assertEqual(
            [detail for _etype, detail, _kw in events],
            [level3, key, key, level3],
        )
        # And emphatically not the character the unmodified key carries.
        self.assertEqual(self.gui._display._keycode_levels[key][0], 0x71)  # q

    def test_a_shifted_altgr_character_holds_both_modifiers(self):
        # Index 5 is the same group-1 AltGr pair, shifted: both keys held,
        # Shift outermost, released in reverse.
        self.gui.type_text("Ä")
        events = list(self.gui._display.events)
        shift = self.gui._keycode("Shift_L")
        level3 = self.gui._group_switch_keycode()
        key = self.gui._display.keysym_to_keycode(0xC4)
        self.assertEqual(
            [detail for _etype, detail, _kw in events],
            [shift, level3, key, key, level3, shift],
        )

    def test_an_altgr_character_with_no_level3_key_is_refused(self):
        # Rather than dropping the modifier and typing the group-1
        # character at that keycode -- which is exactly the bug above --
        # a server with no ISO_Level3_Shift and no Mode_switch refuses.
        with mock.patch.object(self.gui, "_group_switch_keycode", return_value=None):
            with self.assertRaises(CapabilityUnsupported):
                self.gui.type_text("ä")
        self.assertEqual(self.gui._display.events, [])

    def test_a_character_at_an_inactive_groups_altgr_level_is_refused(self):
        """Core index 4/5 is group 1's AltGr only when group 1 is four wide.

        CodeRabbit, PR #91. On `us,de` with `us` active, de's `€`
        flattens to index 4; without the width check the resolver read that
        as us's own AltGr and pressed ISO_Level3_Shift for it, typing the
        wrong character -- the one thing `_resolve_char` promises never to
        do. libxkbcommon's width (group 0 = 2 levels here) refuses it
        instead. Confirmed live on GhostBSD 26.1 / Xorg.
        """
        display = self.gui._display
        display.switch_layout({24: [0x71, 0x51, 0x71, 0x51, 0x20AC]})  # q Q q Q €
        with mock.patch.object(self.gui, "_level_counts", return_value={(24, 0): 2}):
            with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x20AC):
                with self.assertRaises(CapabilityUnsupported) as caught:
                    self.gui.type_text("€")
        self.assertIn("another configured layout", str(caught.exception))
        self.assertEqual(display.events, [], "a wrong character was typed")

    def test_the_active_groups_own_altgr_still_types_when_the_group_is_wide(self):
        # The guard must not over-refuse: with group 0 four levels wide, index
        # 4 is genuinely its AltGr and `ä` types, exactly as without the check.
        with mock.patch.object(self.gui, "_level_counts", return_value={(24, 0): 4}):
            self.gui.type_text("ä")
        key = self.gui._display.keysym_to_keycode(0xE4)
        level3 = self.gui._group_switch_keycode()
        self.assertEqual(
            [detail for _etype, detail, _kw in self.gui._display.events],
            [level3, key, key, level3],
        )

    def test_an_unknown_width_leaves_the_core_map_layout_in_force(self):
        # No libxkbcommon, or names that will not compile: the width is
        # unknown, so the core map's own layout stands and `ä` still types --
        # the behavior wherever the active group is four levels wide, which is
        # every single-layout desktop. The default `_level_counts` is already
        # None here; this states the contract rather than leaning on setUp.
        with mock.patch.object(self.gui, "_level_counts", return_value=None):
            self.gui.type_text("ä")
        self.assertTrue(self.gui._display.events, "the character was refused")

    def test_the_group_widths_are_not_reread_per_character(self):
        # The widths come from a root property; reading it per character would
        # put two X round trips on every keystroke -- the per-character cost
        # the group pin exists to avoid. Read once and cached until the keymap
        # changes.
        calls = []
        real = self.gui._rule_names
        self.gui._rule_names = lambda: (calls.append(1), real())[1]
        self.gui.type_text("aaaa")
        self.assertEqual(len(calls), 1, f"read the rules property {len(calls)} times")

    def test_a_keymap_change_rereads_the_group_widths(self):
        # A layout switch arrives as a MappingNotify, which bumps the keymap
        # generation; the next resolve re-reads the property so the widths
        # follow the new layout rather than staying on the old one.
        calls = []
        real = self.gui._rule_names
        self.gui._rule_names = lambda: (calls.append(1), real())[1]
        self.gui.type_text("q")
        # Still carries q, so the char resolves; the point is the notify.
        self.gui._display.switch_layout({24: [0x71, 0x51]})  # queues a MappingNotify
        self.gui.type_text("q")
        self.assertEqual(len(calls), 2, "a keymap change must re-read the widths")

    def test_a_pointer_mapping_notify_does_not_bump_the_generation(self):
        # A MappingPointer carries the MappingNotify type but leaves the
        # keyboard map untouched -- so it must not count toward the keymap
        # generation, or one stray pointer remap during a resolve could raise a
        # keymap-churn refusal for a character whose map never moved.
        before = self.gui._keymap_generation
        # request 2 = MappingPointer.
        self.gui._display.events_queued.append(
            types.SimpleNamespace(type=34, request=2, first_keycode=8, count=1)
        )
        self.gui._refresh_keymap()
        self.assertEqual(
            self.gui._keymap_generation, before, "a pointer remap bumped the generation"
        )
        # A keyboard mapping (request 1) still does.
        self.gui._display.events_queued.append(
            types.SimpleNamespace(type=34, request=1, first_keycode=8, count=248)
        )
        self.gui._refresh_keymap()
        self.assertEqual(self.gui._keymap_generation, before + 1)

    def test_the_server_map_outranks_the_libxkbcommon_compile(self):
        """The widths come from the X server itself where they can.

        The server's `XkbGetMap` answer is the live map every injected
        keystroke resolves against, and it needs no library beyond the X
        connection -- the whole point, after a round in which correctness
        quietly rested on libxkbcommon being installed. When it answers,
        the RMLVO is not even read.
        """
        with mock.patch.object(
            self.gui, "_server_level_counts", return_value={(24, 0): 4}
        ):
            with mock.patch.object(self.gui, "_rule_names") as names:
                self.gui._keymap_generation += 1
                self.assertEqual(self.gui._level_counts(), {(24, 0): 4})
        names.assert_not_called()

    def test_a_failed_server_fetch_falls_back_to_the_compile(self):
        # A server whose XKB map cannot be fetched still gets widths where
        # libxkbcommon can compile the recorded RMLVO.
        with mock.patch.object(self.gui, "_server_level_counts", return_value=None):
            with mock.patch(
                "pyguitest.xkb.group_level_counts", return_value={(24, 0): 2}
            ):
                self.gui._keymap_generation += 1
                self.assertEqual(self.gui._level_counts(), {(24, 0): 2})

    def test_a_server_map_is_not_reused_once_the_server_stops_answering(self):
        # The cache key for a server-derived dict is a sentinel no RMLVO can
        # equal, so a later fallback recomputes instead of mistaking the old
        # server map for its own cache -- even when the RMLVO is unreadable
        # and both sides of the comparison would otherwise be None.
        with mock.patch.object(
            self.gui, "_server_level_counts", return_value={(24, 0): 4}
        ):
            self.gui._keymap_generation += 1
            self.assertEqual(self.gui._level_counts(), {(24, 0): 4})
        with mock.patch.object(self.gui, "_server_level_counts", return_value=None):
            with mock.patch.object(self.gui, "_rule_names", return_value=None):
                self.gui._keymap_generation += 1
                self.assertIsNone(
                    self.gui._level_counts(), "a stale server map survived"
                )

    def test_missing_xkb_request_machinery_is_recorded_once(self):
        # The fake Xlib has no `Xlib.protocol.rq`, so `_xkb_map_requests()`
        # returns None and `_xkb_connection` records the side connection as
        # permanently unavailable *before opening any display* -- a property of
        # the installed library, not the server, so it is asked once and a
        # later keymap change does not reopen. (A server that HAS the machinery
        # but no XKEYBOARD is the separate query_extension->None case, covered
        # by `test_a_server_without_xkeyboard_is_recorded_permanently`.)
        with mock.patch.object(self.gui._display_mod, "Display") as opener:
            self.assertIsNone(self.gui._xkb_connection())
            self.assertTrue(self.gui._xkb_connection_unavailable)
            self.assertIsNone(self.gui._xkb_connection())
        opener.assert_not_called()

    def test_a_failed_xkb_setup_closes_the_side_display(self):
        # The side display is opened before anything can fail, and it is not
        # stored until setup succeeds -- so the failure path has to close it
        # itself, or nothing ever would.
        opened = []
        real = self.gui._display_mod.Display

        def capture(name=None):
            side = real(name)
            opened.append(side)
            return side

        # The fake Xlib has no `Xlib.protocol`, so the request builder is
        # stubbed to get past it -- the subject here is the display's
        # lifetime, and query_extension's bool answer fails setup anyway.
        with mock.patch.object(
            self.module, "_xkb_map_requests", return_value=(None, None)
        ):
            with mock.patch.object(
                self.gui._display_mod, "Display", side_effect=capture
            ):
                self.assertIsNone(self.gui._xkb_connection())
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed, "the failed side display leaked")

    def test_a_declined_xkb_version_is_unavailable_not_an_error(self):
        # XkbUseExtension can decline in a normal reply (`supported` 0)
        # rather than an X error; that is the same "cannot provide it" as a
        # missing extension, and the side display still must not leak.
        class DecliningUse:
            def __init__(self, **kw):
                self.supported = 0

        side = types.SimpleNamespace(
            display=object(),
            closed=False,
            query_extension=lambda name: types.SimpleNamespace(major_opcode=135),
        )
        side.close = lambda: setattr(side, "closed", True)
        with mock.patch.object(self.gui._display_mod, "Display", return_value=side):
            with mock.patch.object(
                self.module,
                "_xkb_map_requests",
                return_value=(DecliningUse, object),
            ):
                self.assertIsNone(self.gui._xkb_connection())
        self.assertTrue(self.gui._xkb_connection_unavailable)
        self.assertTrue(side.closed, "the declined side display leaked")

    def test_the_side_connection_uses_the_resolved_display_name(self):
        # The primary resolved a concrete name at open; the side connection
        # must reuse exactly that, not re-resolve $DISPLAY -- which can have
        # been rewritten since, pointing the two connections at different
        # servers whose widths and keymaps have nothing to do with each other.
        with mock.patch.object(
            FakeDisplay, "get_display_name", create=True, return_value=":9.0"
        ):
            gui = self.module.X11Backend()
            self.assertEqual(gui._display_name, ":9.0")
            with mock.patch.object(
                self.module, "_xkb_map_requests", return_value=(None, None)
            ):
                with mock.patch.object(gui._display_mod, "Display") as side:
                    side.return_value = types.SimpleNamespace(
                        display=object(),
                        close=lambda: None,
                        query_extension=lambda name: None,
                    )
                    gui._xkb_connection()
            side.assert_called_once_with(":9.0")

    def test_a_failed_server_map_fetch_drops_the_side_connection(self):
        # A request failing on an established connection most likely means
        # the connection died; it is dropped so the next keymap change
        # reopens fresh, rather than pinning the fallback until restart.
        class Boom:
            def __init__(self, **kw):
                raise OSError("connection reset")

        side = types.SimpleNamespace(closed=False, display=object())
        side.close = lambda: setattr(side, "closed", True)
        self.gui._xkb_connection_state = (side, 135, Boom)
        self.assertIsNone(self.gui._server_level_counts())
        self.assertIsNone(self.gui._xkb_connection_state, "dead connection kept")
        self.assertTrue(side.closed)
        self.assertFalse(
            self.gui._xkb_connection_unavailable,
            "a dead connection must not be mistaken for a server with no XKB",
        )

    def test_a_transient_side_connection_failure_is_retried_next_time(self):
        # Failing to open a *second* X connection can be a momentary resource
        # limit, not a server without XKB -- so it must not pin the fallback
        # for the whole process. The permanent flag stays clear and the next
        # attempt reopens, unlike a confirmed-absent extension.
        with mock.patch.object(
            self.module, "_xkb_map_requests", return_value=(object, object)
        ):
            with mock.patch.object(
                self.gui._display_mod, "Display", side_effect=OSError("too many files")
            ) as opener:
                self.assertIsNone(self.gui._xkb_connection())
                self.assertFalse(
                    self.gui._xkb_connection_unavailable,
                    "a transient open failure was recorded as permanent",
                )
                self.assertIsNone(self.gui._xkb_connection())
                self.assertEqual(
                    opener.call_count, 2, "a transient failure was not retried"
                )

    def test_a_server_without_xkeyboard_is_recorded_permanently(self):
        # python-xlib returns None for an absent extension; that is a fact a
        # running server cannot change, so it is asked exactly once and the
        # side display is not leaked.
        side = types.SimpleNamespace(
            display=object(),
            closed=False,
            query_extension=lambda name: None,
        )
        side.close = lambda: setattr(side, "closed", True)
        with mock.patch.object(
            self.module, "_xkb_map_requests", return_value=(object, object)
        ):
            with mock.patch.object(
                self.gui._display_mod, "Display", return_value=side
            ) as opener:
                self.assertIsNone(self.gui._xkb_connection())
                self.assertTrue(self.gui._xkb_connection_unavailable)
                self.assertTrue(side.closed, "the absent-extension display leaked")
                self.assertIsNone(self.gui._xkb_connection())
                opener.assert_called_once()

    def test_a_keymap_change_during_resolution_reruns_it(self):
        """A map swap between the two reads discards the pairing.

        The row and the widths are two separate server reads; a keymap
        replaced between them must not pair old rows with new widths, so
        the resolution reruns on the new map.
        """
        checks = []
        real = self.gui._refresh_keymap

        def refresh():
            real()
            checks.append(1)
            if len(checks) == 2:  # the post-resolution check of attempt one
                self.gui._keymap_generation += 1

        self.gui._refresh_keymap = refresh
        keycode, _modifiers = self.gui._resolve_char("a")
        self.assertEqual(keycode, 38)
        # initial drain + stale check + clean check: the rerun happened.
        self.assertGreaterEqual(len(checks), 3)

    def test_a_keymap_churning_through_every_attempt_is_refused(self):
        # No safe answer exists against a map that changes faster than a
        # character can be resolved; after three attempts that is said
        # plainly rather than typed hopefully.
        real = self.gui._refresh_keymap

        def churn():
            real()
            self.gui._keymap_generation += 1

        self.gui._refresh_keymap = churn
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.gui._resolve_char("a")
        self.assertIn("keymap changed during", str(caught.exception))

    def test_a_refusal_against_a_changed_map_is_retried_not_propagated(self):
        """A refusal reached against a map since replaced is not the answer.

        The staleness recheck covered a successful resolution but not a
        refusal: `_resolve_char_once` can raise CapabilityUnsupported after
        the map moved out from under it -- a `us`->`de` swap dropping the
        keysym from the row the attempt read -- and that refusal is against a
        map that is already gone. It must rerun against the new map, not stop
        typing a character the new map can type.
        """
        calls = []

        def once(_char):
            calls.append("once")
            if len(calls) == 1:
                # The map moves during the first attempt, then the attempt
                # refuses against the row it had already read.
                self.gui._keymap_generation += 1
                raise CapabilityUnsupported(
                    Capability.TEXT_ENTRY, self.gui.name, "gone with the old map"
                )
            return (38, [])

        with mock.patch.object(self.gui, "_resolve_char_once", side_effect=once):
            keycode, _mods = self.gui._resolve_char("z")
        self.assertEqual(keycode, 38)
        self.assertEqual(len(calls), 2, "the stale refusal was not retried")

    def test_a_refusal_under_a_stable_map_keeps_its_own_diagnosis(self):
        # A genuine refusal -- the map never moved -- propagates unchanged,
        # not rewritten into the "keymap changed" churn message.
        def once(_char):
            raise CapabilityUnsupported(
                Capability.TEXT_ENTRY, self.gui.name, "no key carries this character"
            )

        with mock.patch.object(self.gui, "_resolve_char_once", side_effect=once):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui._resolve_char("☃")
        self.assertIn("no key carries this character", str(caught.exception))
        self.assertNotIn("keymap changed during", str(caught.exception))

    def test_a_map_change_mid_resolution_re_reads_the_pinned_group(self):
        """A replacement can move the active group out from under the pin.

        The group pin holds one reading for the whole call. A keymap
        replacement mid-call can also reset the active group (setxkbmap drops
        it to 0); a rerun must read the group the server moved to, or it
        resolves the retry against the wrong group's levels -- the silently
        wrong character the recheck exists to prevent.
        """
        self.gui._pinned_group = (1, self.module.time.monotonic())
        self.gui._read_active_group = lambda: 0  # the server moved to group 0
        calls = []

        def once(_char):
            calls.append("once")
            if len(calls) == 1:
                # First result is reached against a map that then changes,
                # so it is discarded and the group must be re-read.
                self.gui._keymap_generation += 1
            return (38, [])

        with mock.patch.object(self.gui, "_resolve_char_once", side_effect=once):
            self.gui._resolve_char("z")
        self.assertEqual(
            self.gui._pinned_group[0], 0, "the pin kept the stale group across a rerun"
        )

    def test_a_map_change_in_the_initial_drain_repins_the_group(self):
        # A keymap replacement seen by `_resolve_char`'s FIRST drain -- before
        # the loop's generation baseline -- can reset the active group out from
        # under the pin the public call set. It must be re-read then too, not
        # only on a change observed mid-attempt. A queued MappingNotify is
        # drained by that first `_refresh_keymap`, which bumps the generation.
        self.gui._pinned_group = (1, self.module.time.monotonic())
        self.gui._read_active_group = lambda: 0  # the replacement moved it to 0
        self.gui._display.switch_layout({24: [0x71, 0x51]})  # queue the notify
        self.gui._resolve_char("q")
        self.assertEqual(
            self.gui._pinned_group[0], 0, "the initial-drain map change did not repin"
        )

    def test_a_transient_width_fetch_failure_is_not_cached_for_the_generation(self):
        # A transient server width-fetch drop (extension NOT confirmed absent)
        # must not poison the generation: the next character retries rather than
        # typing width-blind until the layout changes.
        self.gui._xkb_connection_unavailable = False
        self.gui._rule_names = lambda: None  # no RMLVO -> libxkbcommon gives None too
        with mock.patch.object(
            self.gui, "_server_level_counts", return_value=None
        ) as fetch:
            self.assertIsNone(self.gui._level_counts())
            self.assertNotEqual(
                self.gui._level_counts_generation,
                self.gui._keymap_generation,
                "a transient failure was committed for the generation",
            )
            self.gui._level_counts()  # next character
            self.assertEqual(fetch.call_count, 2, "transient failure was not retried")

    def test_a_confirmed_absent_extension_is_cached_for_the_generation(self):
        # A confirmed-absent extension is definitive: the fallback answer is
        # committed for the generation and not re-fetched per character.
        self.gui._xkb_connection_unavailable = True
        self.gui._rule_names = lambda: None
        with mock.patch.object(
            self.gui, "_server_level_counts", return_value=None
        ) as fetch:
            self.gui._level_counts()
            self.assertEqual(
                self.gui._level_counts_generation,
                self.gui._keymap_generation,
                "a confirmed-absent extension was not cached for the generation",
            )
            self.gui._level_counts()  # same generation
            self.assertEqual(
                fetch.call_count, 1, "confirmed-absent re-fetched per char"
            )

    def test_altgr_width_source_names_the_live_source(self):
        # The diagnostic `debug`/`doctor` read: server widths present -> server;
        # absent but libxkbcommon present -> libxkbcommon; neither -> the
        # reduced-guarantee flattened-core-map fallback.
        with mock.patch.object(
            self.gui, "_server_level_counts", return_value={(24, 0): 4}
        ):
            got = self.gui.altgr_width_source()
        self.assertEqual(got["source"], "server XkbGetMap")
        self.assertTrue(got["server_xkbgetmap"])
        self.assertFalse(got["reduced_guarantee"])

        with mock.patch.object(self.gui, "_server_level_counts", return_value=None):
            with mock.patch("pyguitest.xkb.available", return_value=True):
                got = self.gui.altgr_width_source()
            self.assertIn("libxkbcommon", got["source"])
            self.assertFalse(got["reduced_guarantee"])

            with mock.patch("pyguitest.xkb.available", return_value=False):
                got = self.gui.altgr_width_source()
            self.assertTrue(got["reduced_guarantee"])
            self.assertIn("reduced guarantee", got["source"])

    def test_the_xkb_map_wire_parse_reads_the_measured_layout(self):
        """The byte layout from XKBproto.h, pinned entry for entry.

        A types section of two types -- two levels with one map entry, four
        levels with two map entries *and* a preserve block, which is the
        variable part that would silently skew every later offset if the
        stride were wrong -- then a syms section of two keys whose type
        indices cross-reference them. Validated against the live wire on
        Fedora 45 and GhostBSD 26.1 (us, us(intl), us,de, us,ru): the parse
        consumed the real replies to the exact byte and agreed with
        libxkbcommon everywhere both had an answer.
        """
        types = b"".join(
            [
                # type 0: numLevels=2, 1 map entry, no preserve
                struct.pack("=BBHBBBB", 0, 0, 0, 2, 1, 0, 0) + b"\0" * 8,
                # type 1: numLevels=4, 2 map entries, preserve -> 2 mods descs
                struct.pack("=BBHBBBB", 0, 0, 0, 4, 2, 1, 0) + b"\0" * 16 + b"\0" * 8,
            ]
        )
        syms = b"".join(
            [
                # keycode 10: groups [type1, type0], 2 groups. Xorg pads the
                # sym array to width x groups -- 4 x 2 = 8 slots here, not
                # the 4 + 2 the two types actually hold -- so the fixture
                # carries the padded count a real reply does, and a parser
                # skipping by anything but nSyms lands mid-structure.
                struct.pack("=BBBBBBH", 1, 0, 0, 0, 2, 4, 8) + b"\0" * 32,
                # keycode 11: group [type0], 1 group, 2 syms
                struct.pack("=BBBBBBH", 0, 7, 7, 7, 1, 2, 2) + b"\0" * 8,
            ]
        )
        widths = self.module._parse_xkb_map_widths(
            types + syms, n_types=2, first_key_sym=10, n_key_syms=2
        )
        self.assertEqual(widths, {(10, 0): 4, (10, 1): 2, (11, 0): 2})

    def test_the_xkb_map_wire_parse_skips_an_unknown_type_index(self):
        # One two-level type, and a key whose second group names type 5 --
        # not in the reply. That group gets no width (unknown, so the
        # resolver's fallback applies) rather than a wrong one or a crash.
        types = struct.pack("=BBHBBBB", 0, 0, 0, 2, 0, 0, 0)
        syms = struct.pack("=BBBBBBH", 0, 5, 0, 0, 2, 2, 2) + b"\0" * 8
        widths = self.module._parse_xkb_map_widths(
            types + syms, n_types=1, first_key_sym=24, n_key_syms=1
        )
        self.assertEqual(widths, {(24, 0): 2})

    def test_a_character_in_another_keyboard_group_is_refused_by_name(self):
        # The other half of the same flattening. Index 2 and 3 are keyboard
        # *group 2* on an XKB server -- the second layout the user has
        # configured -- and reaching it means engaging a group toggle,
        # which is a modifier combination chosen in the desktop's keyboard
        # settings (`grp:alt_shift_toggle` and a dozen others), not a key
        # with a keysym this backend can press. The old code pressed
        # ISO_Level3_Shift for it, which on this very map selects index 4
        # instead and types adiaeresis where Cyrillic was asked for. There
        # is no correct keystroke to send, so the honest answer is a typed
        # refusal that says which group and which layout.
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x6CA):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui.type_text("й")
        message = str(caught.exception)
        self.assertIn("keyboard group 2", message)
        self.assertIn("ru", message)  # from _XKB_RULES_NAMES' layout field
        self.assertEqual(self.gui._display.events, [])

    def test_the_group_refusal_still_names_the_group_with_no_rules_property(self):
        # The layout names are a courtesy, not the finding: a root with no
        # `_XKB_RULES_NAMES` on it still gets a refusal rather than a
        # wrongly typed character.
        self.gui._display.root.xkb_rules_names = None
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x6CA):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui.type_text("й")
        self.assertIn("keyboard group 2", str(caught.exception))

    # `us(intl),de` over the keycodes that matter, measured as the shape
    # python-xlib's cache takes on a two-layout desktop. Group 1 is us-intl,
    # whose AltGr+q is adiaeresis (index 4 of keycode 24); group 2 is de,
    # which carries adiaeresis on AC11's own first level (index 2 of keycode
    # 48). So one keysym sits at an addressable index on one keycode and an
    # unreachable one on another -- and the library offers the unreachable
    # one first, because its tie-break is the lowest index.
    _TWO_LAYOUT_LEVELS = {
        24: [0x71, 0x51, 0x71, 0x51, 0xE4, 0xC4],  # q Q | q Q (de) | ä Ä (AltGr)
        48: [0x27, 0x22, 0xE4, 0xC4],  # ' " | ä Ä (de, group 2)
        50: [0xFFE1],  # Shift_L
        92: [0xFE03],  # ISO_Level3_Shift
    }

    def _two_layout_server(self):
        """Put the `us(intl),de` keymap in place, cache refreshed."""
        display = self.gui._display
        display.switch_layout(self._TWO_LAYOUT_LEVELS)
        self.gui._refresh_keymap()  # the MappingNotify, as type_text drains it
        return display

    def test_a_character_reachable_on_a_second_keycode_is_typed_not_refused(self):
        # The wrong refusal. `keysym_to_keycode` answers with the LOWEST
        # index a keysym sits at -- python-xlib's own documented tie-break,
        # `_keymap_syms[keysym][0][1]` -- and group 2's indices (2 and 3)
        # are below the active group's AltGr pair (4 and 5). So on
        # `us(intl),de` the keycode offered for adiaeresis is the de one,
        # where it is group 2 and unreachable, and reading only that one
        # keycode refused a character the *active* layout types with
        # AltGr+q. Refusing is not as bad as typing the wrong character,
        # but there is a correct keystroke here and it has to be found.
        display = self._two_layout_server()
        # The premise: the library offers the unreachable keycode first.
        self.assertEqual(display.keysym_to_keycode(0xE4), 48)
        self.assertEqual(display._keycode_levels[48][2], 0xE4)  # group 2
        self.assertEqual(display._keycode_levels[24][4], 0xE4)  # AltGr
        self.gui.type_text("ä")
        level3 = self.gui._group_switch_keycode()
        self.assertEqual(
            [detail for _etype, detail, _kw in display.events],
            [level3, 24, 24, level3],
        )

    def test_every_position_on_a_keycode_is_considered_not_just_the_first(self):
        # The same bias inside one keycode: `.index` stops at the first
        # position, so a keysym the layout puts at both an unreachable and
        # an addressable level on the SAME key was refused too. One keycode
        # here, adiaeresis at index 2 and again at index 4.
        display = self.gui._display
        display.switch_layout(
            {
                24: [0x71, 0x51, 0xE4, 0xC4, 0xE4, 0xC4],
                50: [0xFFE1],
                92: [0xFE03],
            }
        )
        self.gui.type_text("ä")
        level3 = self.gui._group_switch_keycode()
        self.assertEqual(
            [detail for _etype, detail, _kw in display.events],
            [level3, 24, 24, level3],
        )

    def test_a_display_without_the_plural_call_still_resolves_one_keycode(self):
        # `keysym_to_keycodes` is what offers the candidates, and a display
        # that does not have it falls back to the single answer
        # `keysym_to_keycode` gives -- which is what this did before the
        # search went in, so such a display is no worse off than it was.
        # Covered rather than merely written: an untested fallback is a
        # guess about a library this package does not pin.
        display = self.gui._display

        def gone(_keysym):
            raise AttributeError("no keysym_to_keycodes on this display")

        display.keysym_to_keycodes = gone
        self.gui.type_text("a")
        self.assertEqual(
            [detail for _etype, detail, _kw in display.events],
            [38, 38],  # keycode 38 is 'a' at index 0: no modifiers
        )

    def test_group_levels_at_group_one_is_the_measured_table_entry_for_entry(self):
        # The claim that keeps every single-layout desktop answering exactly
        # as before: the generalization has to reduce to the measured table
        # at group 0, or this change is a behaviour change everywhere rather
        # than only where a second layout is active.
        self.assertEqual(self.gui._group_levels(0), dict(self.gui._CORE_GROUP1_LEVELS))

    def test_group_levels_at_group_two_is_the_base_pair_alone(self):
        """Group 2 owns 2 and 3, and nothing this list can place above them.

        This asserted 6 and 7 as group 2's AltGr pair until PR #91's fourth
        round, on the reading that the interleaving continued. `XkbGetCoreMap`
        puts group 2's levels 3+ at `width(group 1) + 2`, so those two indices
        are group 2's AltGr only where group 1 is four levels wide; where it
        is two they are group 2's at **4 and 5**, and on a three-layout map 6
        and 7 are group 3's base levels -- `us(intl),ru,de` measured as
        `q Q shorti SHORTI adiaeresis Adiaeresis q Q at Greek_OMEGA`. One
        index, three meanings, and the flattened list distinguishes none of
        them, which is why only the fixed pair is claimed.
        """
        self.assertEqual(
            self.gui._group_levels(1),
            {2: (False, False), 3: (True, False)},
        )

    def test_group_levels_past_group_two_claims_nothing(self):
        """A third or fourth group cannot be placed at all, so it is refused.

        Where the old interleaving put group 3's unmodified level at index 4,
        the server puts group 1's AltGr -- so with a German third layout
        active, asking for `adiaeresis` found it at index 4, called it group
        3 level 1, pressed the bare keycode and typed a German `q`. A
        silently wrong character is the one outcome this resolver exists to
        prevent, so an index it cannot place is refused by name instead.
        """
        for group in (2, 3):
            with self.subTest(group=group):
                self.assertEqual(self.gui._group_levels(group), {})

    def test_with_a_third_group_active_a_character_is_refused_not_mistyped(self):
        """The bug CodeRabbit found on PR #91, end to end.

        The measured `us(intl),ru,de` row for keycode 24, with the German
        third layout active: `adiaeresis` is at index 4, which is group 1's
        AltGr pair and not group 3's base level. Nothing may be typed.
        """
        display = self.gui._display
        # q Q shorti SHORTI adiaeresis Adiaeresis | q Q at Greek_OMEGA
        display.switch_layout(
            {24: [0x71, 0x51, 0x6CA, 0x6EA, 0xE4, 0xC4, 0x71, 0x51, 0x40, 0x7D9]}
        )
        with mock.patch.object(self.gui, "_active_group", return_value=2):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui.type_text("ä")
        message = str(caught.exception)
        self.assertIn("keyboard group 1", message)
        self.assertIn("not the active group", message)
        self.assertEqual(display.events, [], "a wrong character was typed")

    def test_with_group_two_active_its_character_types_with_no_modifiers(self):
        # The fix, from the side that should now work. On `us(intl),ru` the
        # Cyrillic letter sits at index 2, which is group 2's *unmodified*
        # level -- so with group 2 active it is simply the key, pressed
        # bare. Before this, index 2 was unconditionally "not the active
        # group" and the character was refused outright.
        display = self.gui._display
        display.switch_layout({24: [0x71, 0x51, 0x6CA, 0x6EA, 0xE4, 0xC4]})
        with mock.patch.object(self.gui, "_active_group", return_value=1):
            with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x6CA):
                self.gui.type_text("й")
        self.assertEqual(
            [detail for _etype, detail, _kw in display.events],
            [24, 24],  # the keycode alone: no Shift, no Level3
        )

    def test_with_group_two_active_a_group_one_character_is_refused_by_name(self):
        """The bug this closes, in the shape it actually bit.

        Measured on FreeBSD 15.1 / Xorg with `us,ru` configured and the
        group toggled to ru: `type_text("q")` found keysym 0x71 at index 0,
        asked for no modifiers, pressed that keycode -- and the application
        received the Cyrillic **й**, because the server resolves in the
        active group and index 0 is group 1's. A silently wrong character is
        the one outcome the typing path promises to avoid, so with group 2
        active a group-1 character must refuse by name instead.
        """
        display = self.gui._display
        display.switch_layout({24: [0x71, 0x51, 0x6CA, 0x6EA, 0xE4, 0xC4]})
        with mock.patch.object(self.gui, "_active_group", return_value=1):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui.type_text("q")
        message = str(caught.exception)
        self.assertIn("keyboard group 1", message)
        self.assertIn("not the active group", message)
        self.assertEqual(display.events, [], "nothing may be typed")

    def test_the_group_is_read_once_per_call_not_once_per_character(self):
        """A performance contract, and it was measured rather than assumed.

        Reading the group per character doubled typing: on FreeBSD 15.1,
        220 characters took 50.6 ms with no read and 100.3 ms with one per
        character, because the group read is a server round trip (an
        `XkbGetState` when measured at 186 us, a core `XQueryPointer` now)
        against the ~230 us a whole character otherwise takes. The first
        version of this change read per character and claimed in its own
        docstring that the cost was negligible; it was not.
        """
        from pyguitest.backends import x11 as x11_module

        reads = []
        self.gui._read_active_group = lambda: (reads.append(1), 0)[1]
        # The clock is frozen, so the pin cannot age out under this test and
        # the count is a statement about *per character* alone. The pin is
        # 50 ms of real time, and ten characters through a fake keymap
        # normally take a fraction of that -- but under a loaded machine or
        # a slower interpreter they need not, and this then read twice and
        # failed for a reason that had nothing to do with its subject. How
        # long the pin lasts is the next two tests' business.
        with mock.patch.object(x11_module.time, "monotonic", return_value=1000.0):
            self.gui.type_text("aaaaaaaaaa")  # 10 chars the fake keymap carries
        self.assertEqual(
            len(reads), 1, f"read the group {len(reads)} times for 10 characters"
        )

    def test_a_pinned_group_ages_out_within_a_long_call(self):
        """From PR #91 review: a zero-delay string still spans many trips.

        Pinning for the whole call left a layout switched mid-string
        resolving the rest under the group that was active when the call
        began -- the silently wrong character the group read exists to
        prevent, in a narrower window. The reading is reused for a bounded
        *time* instead, so a long string re-reads a few times rather than
        once or per character.
        """
        from pyguitest.backends import x11 as x11_module

        reads = []
        self.gui._read_active_group = lambda: (reads.append(1), 0)[1]
        # The clock is driven rather than the host's taken on trust. Four
        # characters through a fake keymap finish well inside one tick of
        # Windows' `time.monotonic`, whose resolution is 15.6 ms against
        # Linux's 1 ns -- so every reading in the call came back *equal*,
        # a pin shortened to nothing still looked unexpired, and this
        # failed on Windows alone for the clock's reasons and not the
        # pin's. A step per reading ages the pin out wherever it runs.
        ticks = itertools.count(1000.0, 1.0)
        with mock.patch.object(x11_module, "_GROUP_PIN_SECONDS", 0.0):
            with mock.patch.object(x11_module.time, "monotonic", lambda: next(ticks)):
                self.gui.type_text("aaaa")
        self.assertGreater(
            len(reads), 1, "an aged-out pin was reused for the whole string"
        )

    def test_a_short_call_still_reads_the_group_once(self):
        from pyguitest.backends import x11 as x11_module

        # The cost the pin is there for: within the bound, one reading serves
        # the whole string.
        reads = []
        self.gui._read_active_group = lambda: (reads.append(1), 0)[1]
        with mock.patch.object(x11_module, "_GROUP_PIN_SECONDS", 60.0):
            self.gui.type_text("aaaaaaaaaa")
        self.assertEqual(len(reads), 1)

    def test_a_paced_run_rereads_the_group_between_characters(self):
        """CodeRabbit caught this: the pin must not span a delay.

        `type_text(..., delay=...)` can run for seconds, so a layout switch
        can land between two characters -- and resolving the rest against
        the group that was active when the call started types the wrong ones
        silently, which is the defect the group read exists to prevent. The
        round trip is free here anyway, next to the sleep.
        """
        reads = []
        self.gui._read_active_group = lambda: (reads.append(1), 0)[1]
        self.gui.type_text("aaa", delay=0.001)
        self.assertEqual(len(reads), 3, "a paced run must re-read per character")

    def test_a_nested_pin_keeps_the_outer_reading(self):
        # Re-entrant by the outermost caller winning, so a path that types
        # through another typing call does not start re-reading per piece.
        reads = []
        self.gui._read_active_group = lambda: (reads.append(1), 0)[1]
        with self.gui._pin_group():
            with self.gui._pin_group():
                self.gui.type_text("aa")
            self.gui.type_text("aa")
        self.assertEqual(len(reads), 1)

    def test_the_pin_is_released_even_when_typing_raises(self):
        # A left-over pin would freeze the group for the rest of the
        # session, which is the same class of bug as the stuck modifier.
        with mock.patch.object(
            self.gui, "_resolve_char", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                self.gui.type_text("a")
        self.assertIsNone(self.gui._pinned_group)

    def test_the_active_group_is_read_from_the_pointer_mask(self):
        # The group is bits 13-14 of the core state `XQueryPointer` reports,
        # read with a core request so the connection never becomes XKB-aware
        # (which would stop its MappingNotify -- see `_read_active_group`).
        # mask 0x4000 is group 2.
        root = self.gui._display.root
        with mock.patch.object(
            root, "query_pointer", return_value=types.SimpleNamespace(mask=0x4000)
        ):
            self.assertEqual(self.gui._read_active_group(), 2)

    def test_the_active_group_is_zero_where_the_pointer_cannot_be_queried(self):
        # Every way the read fails answers group 0 -- the group-1-only
        # behaviour this backend had before the group read existed, rather
        # than a guess. A server with no XKB groups also answers 0 in these
        # bits, so the fallback and the ordinary answer coincide.
        root = self.gui._display.root
        with mock.patch.object(
            root, "query_pointer", side_effect=RuntimeError("no pointer")
        ):
            self.assertEqual(self.gui._read_active_group(), 0)

    def test_a_character_unreachable_on_every_keycode_is_still_refused(self):
        # The invariant the search must not cost: where no candidate sits at
        # an index whose meaning is known, the refusal stands. Cyrillic here
        # at group 2 on one keycode and index 6 on another -- two
        # unreachable positions, no reachable one, and nothing typed.
        display = self.gui._display
        display.switch_layout(
            {
                24: [0x71, 0x51, 0x6CA, 0x6EA, 0xE4, 0xC4],
                48: [0x27, 0x22, 0x5B, 0x7B, 0x5D, 0x7D, 0x6CA],
                50: [0xFFE1],
                92: [0xFE03],
            }
        )
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x6CA):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui.type_text("й")
        # Reported as the best of the unreachable positions -- the group-2
        # one, which is the diagnosis a caller can act on (make that layout
        # active) rather than "index 6, and the map does not say what that
        # is".
        self.assertIn("keyboard group 2", str(caught.exception))
        self.assertEqual(display.events, [])

    def test_the_missing_modifier_outranks_the_wrong_group_in_the_refusal(self):
        # Both failures at once: adiaeresis is in group 2 on one keycode and
        # at an AltGr level on another, and this server has no key for that
        # level. The second is the more precise diagnosis -- the active
        # layout really does have the character, the server just cannot
        # reach the level -- so it is the one reported.
        self._two_layout_server()
        with mock.patch.object(self.gui, "_group_switch_keycode", return_value=None):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.gui.type_text("ä")
        self.assertIn("third shift level", str(caught.exception))
        self.assertEqual(self.gui._display.events, [])

    def test_a_level_this_backend_cannot_address_is_refused(self):
        # Index 6 and up is a third or fourth keyboard group on one map and
        # group 2's own AltGr levels on another -- measured both ways, and
        # not distinguishable from the core list alone. "Cannot be trusted"
        # is the honest reading, and a refusal is the only safe answer.
        display = self.gui._display
        display._keycode_levels[24] = [0x71, 0x51, 0x6CA, 0x6EA, 0xE4, 0xC4, 0x7A]
        display.switch_layout(display._keycode_levels)
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.gui.type_text("z")  # 0x7a, now at index 6
        self.assertIn("index 6", str(caught.exception))
        self.assertEqual(display.events, [])

    def test_a_core_protocol_server_still_reaches_group_2_by_mode_switch(self):
        # Without XKEYBOARD there is no XKB group structure to misread: the
        # core protocol defines index 2 and 3 as group 2, selected by
        # Mode_switch, which is what this backend has always pressed and
        # what X11::GUITest's own era of server did. python-xlib runs
        # against those too (it assumes no kernel and no extension), so the
        # legacy reading stays for a server that really is legacy.
        self._core_protocol_server()
        self.gui.type_text("e")  # keycode 40, index 2
        events = list(self.gui._display.events)
        group_switch, e = self.gui._group_switch_keycode(), self.gui._keycode("e")
        self.assertEqual(
            [detail for _etype, detail, _kw in events],
            [group_switch, e, e, group_switch],
        )
        shift = self.gui._keycode("Shift_L")
        self.assertNotIn(shift, [detail for _etype, detail, _kw in events])

    def test_a_core_protocol_group_2_shifted_character_holds_both(self):
        # 'E' is index 3: group 2 *and* shifted, so both keys are held,
        # Shift first (outermost), and released in the reverse order.
        self._core_protocol_server()
        self.gui.type_text("E")
        events = list(self.gui._display.events)
        shift = self.gui._keycode("Shift_L")
        group_switch = self.gui._group_switch_keycode()
        e = self.gui._keycode("E")
        self.assertEqual(
            [detail for _etype, detail, _kw in events],
            [shift, group_switch, e, e, group_switch, shift],
        )

    def test_a_group_2_character_with_no_group_switch_key_raises(self):
        # Rather than silently dropping the modifier and typing the wrong,
        # group-1 character -- the exact failure mode being fixed, just
        # moved one level rather than eliminated -- a server with no
        # ISO_Level3_Shift or Mode_switch key at all refuses the character.
        self._core_protocol_server()
        with mock.patch.object(self.gui, "_group_switch_keycode", return_value=None):
            with self.assertRaises(CapabilityUnsupported):
                self.gui.type_text("e")

    def test_an_xkb_server_refuses_what_a_core_server_would_type(self):
        # The two readings side by side on one keycode, which is the whole
        # of the finding: the same map index means different things on the
        # two kinds of server, and only one of them can be typed.
        self._core_protocol_server()
        self.gui.type_text("e")
        self.assertTrue(self.gui._display.events)
        # A second server rather than the same one changing its mind: an
        # extension cannot appear on an open connection, which is exactly
        # why `_has_xkb` is asked once and cached for its life.
        xkb_server = self.module.X11Backend()
        self.addCleanup(xkb_server.close)
        with self.assertRaises(CapabilityUnsupported):
            xkb_server.type_text("e")
        self.assertEqual(xkb_server._display.events, [])

    def test_a_keysym_that_left_the_keycode_between_the_two_reads_is_refused(self):
        # `keysym_to_keycode` answers from the library's cache and
        # `get_keyboard_mapping` is a round trip, so a layout switched
        # between them can name a keycode that no longer carries the
        # keysym. That used to fall through to level 0 -- typing whatever
        # the key carries now -- and is the same silent-wrong-character
        # shape as the rest of this finding.
        display = self.gui._display
        display.get_keyboard_mapping = lambda first, count: [[0x7A]] * count
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.gui.type_text("a")
        self.assertIn("no longer", str(caught.exception))
        self.assertEqual(display.events, [])

    def test_the_older_mode_switch_keysym_is_a_fallback(self):
        # Some servers have no ISO_Level3_Shift key at all and expose only
        # the core-protocol Mode_switch for the same role. Shadows the
        # table with an instance copy -- it is a class attribute shared by
        # every FakeDisplay, and mutating it in place would leak into
        # every other test.
        table = dict(self.gui._display._KEYSYM_TO_KEYCODE)
        del table[0xFE03]  # no ISO_Level3_Shift
        table[0xFF7E] = 92  # Mode_switch instead
        self.gui._display._KEYSYM_TO_KEYCODE = table
        self.assertEqual(self.gui._group_switch_keycode(), 92)

    # A `de` keymap over the same three keycodes the fake's `us` one uses:
    # 'a' has moved from 38 to 56, which is the shape of the live
    # measurement below (on a real `us` -> `de` switch, y and z swap).
    _SWITCHED_LAYOUT = {
        38: [0x62, 0x42],  # b, B -- where 'a' used to be
        56: [0x61, 0x41],  # a, A -- where 'b' used to be
        50: [0xFFE1],  # Shift_L, unmoved
        36: [0xFF0D],  # Return, unmoved
    }

    def test_a_layout_switch_mid_session_is_picked_up_by_type_text(self):
        # python-xlib builds its keysym->keycode cache when the display is
        # opened and never revises it. The server announces a keymap change
        # with a MappingNotify to every client, and
        # `Display.refresh_keyboard_mapping` is the only thing that acts on
        # one -- so with nothing on this connection reading events (XTEST
        # needs none, and no other code in this package reads any), the
        # announcement sat in the queue and this backend went on typing the
        # *old* layout's keycodes for the rest of the session. Measured
        # live: connect under `us`, `setxkbmap de`, then `type_text("z")`
        # pressed the keycode `us` has for z, which on `de` is y.
        display = self.gui._display
        self.assertEqual(self.gui._resolve_char("a")[0], 38)
        display.switch_layout(self._SWITCHED_LAYOUT)
        self.gui.type_text("a")
        keycodes = [detail for _etype, detail, _kw in display.events]
        self.assertEqual(keycodes, [56, 56])
        self.assertEqual(display.refreshed, 1)

    def test_a_layout_switch_is_picked_up_by_the_keycode_lookup_too(self):
        # `_keycode` is the other door to the same cache: press_key,
        # release_key and is_key_pressed all resolve a name through it.
        # Named for what it measures -- the lookup, twice, across the
        # switch. `press_key` itself is covered by
        # test_a_new_press_after_the_switch_still_uses_the_new_keycode.
        display = self.gui._display
        self.assertEqual(self.gui._keycode("a"), 38)
        display.switch_layout(self._SWITCHED_LAYOUT)
        self.assertEqual(self.gui._keycode("a"), 56)

    def test_a_release_goes_to_the_keycode_its_press_went_to(self):
        # The refresh above has a sharp edge the release path had to be
        # taught: `_keycode` answers the keymap as it is NOW, so resolving
        # the name again at release time can pick a keycode the press never
        # touched and leave the real one down. `send_keys` builds every
        # chord out of press/release pairs through this backend, so the key
        # left down would routinely be a modifier -- a stuck Control on the
        # caller's own desktop, which no later call would clear.
        display = self.gui._display
        self.gui.press_key("a")
        display.switch_layout(self._SWITCHED_LAYOUT)
        self.gui.release_key("a")
        pressed = [d for e, d, _ in display.events if e == self.gui._X.KeyPress]
        released = [d for e, d, _ in display.events if e == self.gui._X.KeyRelease]
        self.assertEqual(pressed, [38])
        self.assertEqual(released, [38], "the release must undo the press")
        # And the bookkeeping does not leak: the name is forgotten once its
        # last press has been released.
        self.assertEqual(self.gui._held, {})

    def test_a_new_press_after_the_switch_still_uses_the_new_keycode(self):
        # The recorded keycode is for undoing a press, not a second cache:
        # a press made after the switch must go to the switched keycode.
        display = self.gui._display
        display.switch_layout(self._SWITCHED_LAYOUT)
        self.gui.press_key("a")
        self.gui.release_key("a")
        self.assertEqual([d for _e, d, _ in display.events], [56, 56])

    def test_the_same_key_pressed_twice_is_released_twice(self):
        # A stack rather than a single slot, so a caller that nests presses
        # unwinds them in order instead of losing one.
        display = self.gui._display
        self.gui.press_key("a")
        display.switch_layout(self._SWITCHED_LAYOUT)
        self.gui.press_key("a")
        self.gui.release_key("a")
        self.gui.release_key("a")
        self.assertEqual([d for _e, d, _ in display.events], [38, 56, 56, 38])
        self.assertEqual(self.gui._held, {})

    def test_a_release_with_no_recorded_press_resolves_by_name(self):
        # Unwinding state this backend did not set -- a key the desktop
        # left down, a caller clearing up -- has nothing better to go on,
        # and is better served than refused.
        display = self.gui._display
        self.gui.release_key("a")
        self.assertEqual([d for _e, d, _ in display.events], [38])

    def test_an_event_that_is_not_a_mapping_notify_is_discarded_quietly(self):
        # The drain is this connection's only event reader, so anything else
        # the server has sent is of no interest to anyone -- but it must not
        # be handed to `refresh_keyboard_mapping`, which raises TypeError
        # for anything but a MappingNotify, and must not stop the drain
        # before the MappingNotify queued behind it.
        display = self.gui._display
        display.events_queued.append(types.SimpleNamespace(type=28))  # PropertyNotify
        display.switch_layout(self._SWITCHED_LAYOUT)
        self.assertEqual(self.gui._keycode("a"), 56)
        self.assertEqual(display.events_queued, [])

    def test_a_connection_that_cannot_be_drained_still_resolves(self):
        # The drain is an optimisation on correctness, not a precondition:
        # if reading the queue fails, the cached keymap is still the best
        # answer available and refusing to type at all would be worse.
        def boom():
            raise RuntimeError("connection reset")

        self.gui._display.pending_events = boom
        self.assertEqual(self.gui._keycode("a"), 38)

    def test_control_characters_resolve_by_name_not_codepoint(self):
        # string_to_keysym("\n") finds no keysym named "\n" and returns
        # NoSymbol; the fix routes control characters through their proper
        # keysym name ("Return") before falling through to that lookup.
        self.assertEqual(self.gui._char_keysym("\n"), 0xFF0D)
        self.gui.type_text("\n")
        keycodes = [detail for _etype, detail, _kw in self.gui._display.events]
        self.assertEqual(keycodes, [self.gui._keycode("Return")] * 2)

    def test_a_codepoint_with_a_legacy_keysym_resolves_to_it(self):
        # The keysym a *layout* binds, not the one Unicode computes. Above
        # U+00FF this used to return `0x01000000 | codepoint`
        # unconditionally, and `keysym_to_keycode` is an exact match -- so
        # on a layout whose own symbol files name the legacy keysym, and
        # that is every non-Latin-1 layout, every one of that layout's
        # characters had no keycode and `type_text` refused it. Measured
        # live under `setxkbmap pl`: the server maps `sacute` (0x1b6) and
        # nothing at all for 0x100015b, so typing "ś" on a Polish layout
        # raised CapabilityUnsupported. libxkbcommon ships the table that
        # says which keysym a codepoint really is, and this is the whole of
        # using it.
        with mock.patch(
            "pyguitest.xkb.keysym_for_codepoint", return_value=0x1B6
        ) as resolve:
            self.assertEqual(self.gui._char_keysym("ś"), 0x1B6)
        resolve.assert_called_once_with(ord("ś"))

    def test_a_codepoint_with_no_legacy_keysym_keeps_the_unicode_form(self):
        # U+4E2D has no legacy keysym, and libxkbcommon answers with the
        # arithmetic form itself -- which is also what the fallback below
        # computes, so the two agree.
        form = 0x01004E2D
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=form):
            self.assertEqual(self.gui._char_keysym("中"), form)

    def test_the_unicode_form_is_the_fallback_with_no_libxkbcommon(self):
        # The library is not a dependency of this backend and a machine
        # without it must still type what it can: `0x01000000 | codepoint`
        # is the arithmetic every X client used before the table existed,
        # and is right for any character with no legacy keysym at all.
        codepoint = ord("€")
        self.assertGreater(codepoint, 0xFF)
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0):
            self.assertEqual(self.gui._char_keysym("€"), 0x01000000 | codepoint)

    def test_a_latin1_codepoint_does_not_consult_the_library(self):
        # U+0020-U+00FF keysyms equal their codepoint *by definition*, so
        # there is nothing to look up and no round trip to spend.
        with mock.patch("pyguitest.xkb.keysym_for_codepoint") as resolve:
            self.assertEqual(self.gui._char_keysym("ä"), 0xE4)
        resolve.assert_not_called()

    def test_char_keysyms_offers_the_legacy_form_then_the_unicode_form(self):
        # Both spellings a map might bind, legacy first. `_char_keysym` is
        # the first of these; the list is what `_resolve_char` tries in turn.
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x1B6):
            self.assertEqual(self.gui._char_keysyms("ś"), [0x1B6, 0x0100015B])

    def test_char_keysyms_is_one_entry_when_the_two_forms_coincide(self):
        # A codepoint with no distinct legacy keysym: libxkbcommon answers
        # the arithmetic value itself, so the list must not carry it twice.
        form = 0x01004E2D
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=form):
            self.assertEqual(self.gui._char_keysyms("中"), [form])

    def test_char_keysyms_is_the_unicode_form_alone_with_no_library(self):
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0):
            self.assertEqual(self.gui._char_keysyms("€"), [0x01000000 | ord("€")])

    def test_a_map_binding_only_the_unicode_form_still_types_the_character(self):
        """CodeRabbit, PR #91: preferring the legacy keysym must not refuse one.

        libxkbcommon answers `ś` with the legacy `sacute` (0x1b6), which is
        right for the layouts that bind it. A map that instead binds only the
        Unicode form (0x0100015b) has no keycode for the legacy one, so
        offering only the legacy keysym would refuse a character the old
        arithmetic lookup could type. Both are tried; the Unicode form is the
        one this map holds, and `type_text` presses its key.
        """
        display = self.gui._display
        # Only the Unicode form is on the map, on keycode 24 at level 0.
        display.switch_layout({24: [0x0100015B]})
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x1B6):
            self.gui.type_text("ś")
        self.assertEqual(display.keysym_to_keycode(0x1B6), 0, "legacy form unbound")
        self.assertEqual(display.keysym_to_keycode(0x0100015B), 24)
        self.assertEqual(
            [detail for _etype, detail, _kw in display.events],
            [24, 24],  # press then release, no modifiers
        )

    def test_a_candidate_needing_an_absent_shift_falls_through_to_the_next(self):
        """CodeRabbit, PR #91: a missing Shift_L must not abort the search.

        A map binds `ś` as shifted `sacute` on one key and as the bare Unicode
        form on another, and has no `Shift_L` at all. The shifted candidate is
        tried first; pressing it needs a Shift the keyboard lacks, so the
        resolver records that and continues to the bare binding rather than
        raising `KEY_EVENT` -- which the bare binding could type. Symmetric
        with the Level3 branch, which already records-and-continues.
        """
        display = self.gui._display
        # switch_layout replaces the whole map, so no Shift_L is bound.
        display.switch_layout({10: [0x71, 0x1B6], 11: [0x0100015B]})
        with mock.patch("pyguitest.xkb.keysym_for_codepoint", return_value=0x1B6):
            self.gui.type_text("ś")
        self.assertEqual(
            [detail for _etype, detail, _kw in display.events],
            [11, 11],  # the bare Unicode key, no modifiers
        )

    def test_the_real_library_answers_the_measured_legacy_keysyms(self):
        # The one test here that is not a stand-in: the values above are
        # only right if libxkbcommon really answers them, and this is the
        # claim the mocks are standing in for.
        from pyguitest import xkb

        if not xkb.available():
            self.skipTest("libxkbcommon is not available")
        for char, keysym in (
            ("ś", 0x1B6),  # sacute, a Polish layout's own keysym
            ("ф", 0x6C6),  # Cyrillic_ef
            ("€", 0x20AC),  # EuroSign
            ("中", 0x01004E2D),  # no legacy keysym: the arithmetic form
        ):
            with self.subTest(char=char):
                self.assertEqual(xkb.keysym_for_codepoint(ord(char)), keysym)

    def test_latin1_character_uses_its_codepoint_directly(self):
        self.assertEqual(self.gui._char_keysym("a"), ord("a"))

    def test_unmapped_keysym_raises_rather_than_pressing_keycode_zero(self):
        # 'z' has a keysym (0x7a) but no entry in the fake keymap, so
        # keysym_to_keycode returns 0 -- press_key already refuses this;
        # type_text must too, rather than silently pressing keycode 0.
        from pyguitest.errors import CapabilityUnsupported

        with self.assertRaises(CapabilityUnsupported):
            self.gui.type_text("z")

    def test_scroll_uses_buttons_four_and_five(self):
        self.gui.scroll(dy=1)
        details = [e[1] for e in self.gui._display.events]
        self.assertIn(4, details)

    def test_scroll_honours_magnitude_on_both_axes(self):
        dx, dy = 2, 3
        self.gui.scroll(dx=dx, dy=dy)
        details = [e[1] for e in self.gui._display.events]
        # Each step is a press + release pair sharing the button's detail, so
        # the count is double the requested magnitude on each axis.
        self.assertEqual(details.count(4), 2 * dy)
        self.assertEqual(details.count(7), 2 * dx)
        self.assertNotIn(5, details)  # no downward clicks for a dy>0 request
        self.assertNotIn(6, details)  # no leftward clicks for a dx>0 request

    def test_pure_horizontal_scroll_touches_no_vertical_button(self):
        self.gui.scroll(dx=-1)
        details = [e[1] for e in self.gui._display.events]
        self.assertTrue(details and set(details) == {6})  # left button only
        self.assertNotIn(4, details)
        self.assertNotIn(5, details)

    def test_unknown_key_name_is_rejected(self):
        with self.assertRaises(ValueError):
            self.gui.press_key("")


class TestLifecycle(X11TestCase):
    def test_close_closes_the_display(self):
        self.gui.close()
        self.assertTrue(self.gui._display.closed)


class TestUnavailable(unittest.TestCase):
    def test_missing_python_xlib_refuses_with_an_install_hint(self):
        from pyguitest.backends import x11

        with mock.patch.object(x11, "_xlib", return_value=None):
            self.assertFalse(x11.available())
            with self.assertRaises(BackendUnavailable) as ctx:
                x11.X11Backend()
            self.assertIn("pyguitest[x11]", str(ctx.exception))

    def test_display_is_closed_when_xtest_is_missing(self):
        # Regression: the display connection was left open when the XTEST
        # check failed -- the one branch after a successful Display() call
        # that raised without calling close().
        patcher = install_fake_xlib()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import x11

        created = []
        real_init = FakeDisplay.__init__

        def recording_init(self, *a, **kw):
            real_init(self, *a, **kw)
            created.append(self)

        with mock.patch.object(FakeDisplay, "__init__", recording_init):
            with mock.patch.object(FakeDisplay, "query_extension", return_value=False):
                with self.assertRaises(BackendUnavailable):
                    x11.X11Backend()

        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)


class TestCapture(X11TestCase):
    """The only capture path that needs neither a tool nor an image library.

    X11 is also the only backend that can capture a *window* rather than a
    rectangle of screen: GetImage takes any drawable, so pointing it at the
    window asks the server for that window's own pixels instead of whatever
    is stacked over those coordinates.
    """

    def _decode(self, path):
        """Read back the PNG this wrote, as (width, height, rows)."""
        import struct
        import zlib

        with open(path, "rb") as handle:
            data = handle.read()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        offset, found = 8, {}
        while offset < len(data):
            (length,) = struct.unpack(">I", data[offset : offset + 4])
            kind = data[offset + 4 : offset + 8]
            found[kind] = data[offset + 8 : offset + 8 + length]
            offset += 12 + length
        width, height = struct.unpack(">II", found[b"IHDR"][:8])
        raw = zlib.decompress(found[b"IDAT"])
        stride = width * 3 + 1
        rows = [raw[i * stride + 1 : (i + 1) * stride] for i in range(height)]
        return width, height, rows

    def _capture(self, **kwargs):
        path = self.gui.capture(**kwargs)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        return path

    def test_both_capture_capabilities_are_declared(self):
        self.assertIn(Capability.SCREEN_CAPTURE, self.gui.capabilities)
        self.assertIn(Capability.WINDOW_CAPTURE, self.gui.capabilities)

    def test_whole_screen_uses_the_screen_size(self):
        width, height, _ = self._decode(self._capture())
        self.assertEqual((width, height), (1920, 1080))

    def test_a_region_captures_exactly_that_rectangle(self):
        width, height, rows = self._decode(self._capture(region=(10, 20, 4, 3)))
        self.assertEqual((width, height), (4, 3))
        # The fake encodes the source coordinate into each pixel, so the
        # offset is checked, not just the size: the top-left pixel must be
        # the one at (10, 20), not the one at (0, 0).
        self.assertEqual(rows[0][0:3], bytes([10, 20, 0x40]))
        self.assertEqual(rows[2][9:12], bytes([13, 22, 0x40]))

    def test_a_window_reads_the_window_drawable_not_the_screen(self):
        window = self.gui.windows()[0]
        path = self._capture(window=window)
        width, height, _ = self._decode(path)
        # The editor is 800x600 and the request goes to the window itself
        # at its own origin -- not to the root at the window's screen
        # position, which is what cropping a full-screen shot would do.
        self.assertEqual((width, height), (800, 600))
        self.assertEqual(self.gui._display.editor.image_requests[0][:2], (0, 0))
        self.assertEqual(self.gui._display.root.image_requests, [])

    def test_window_and_region_together_are_refused(self):
        window = self.gui.windows()[0]
        with self.assertRaises(ValueError):
            self.gui.capture(window=window, region=(0, 0, 5, 5))

    def test_a_window_that_has_gone_away_raises_window_not_found(self):
        window = self.gui.windows()[0]
        self.gui._display.editor.image_fails = True
        with self.assertRaises(WindowNotFound):
            self.gui.capture(window=window)

    def _cover_the_editor(self):
        """Put the browser, stacked above, over the editor's right half."""
        browser = self.gui._display.browser
        browser._geom = (400, 0, 400, 600)
        browser._root_pos = (400, 0)

    def test_a_covered_window_without_compositing_is_refused_not_black(self):
        # Measured live with compositing off: two thirds of the image came
        # back solid black, with no error.
        self._cover_the_editor()
        window = self.gui.windows()[0]
        with self.assertRaises(CaptureRegionUnsupported) as raised:
            self.gui.capture(window=window)
        self.assertIn("covered", str(raised.exception))
        self.assertEqual(self.gui._display.editor.image_requests, [])

    def test_a_covered_window_is_read_when_a_compositing_manager_runs(self):
        self._cover_the_editor()
        self.gui._display.selection_owners["_NET_WM_CM_S0"] = 77
        window = self.gui.windows()[0]
        self.assertEqual(self._decode(self._capture(window=window))[:2], (800, 600))

    def test_a_covered_window_is_read_under_xwayland(self):
        # XWayland redirects every toplevel itself, whoever owns the
        # compositing-manager selection.
        from pyguitest.session import SessionType

        self._cover_the_editor()
        window = self.gui.windows()[0]
        self.gui.environment = types.SimpleNamespace(session_type=SessionType.XWAYLAND)
        self.assertEqual(self._decode(self._capture(window=window))[:2], (800, 600))

    def test_a_window_under_a_hidden_sibling_is_not_covered(self):
        self._cover_the_editor()
        self.gui._display.browser.mapped = False
        window = self.gui.windows()[0]
        self.assertEqual(self._decode(self._capture(window=window))[:2], (800, 600))

    def test_a_window_stacked_above_its_neighbour_is_not_covered(self):
        # The browser is the upper of the two; the editor under it covers
        # nothing of it.
        browser = self.gui._display.browser
        browser._geom = (400, 0, 400, 600)
        browser._root_pos = (400, 0)
        window = self.gui.windows()[1]
        self.assertEqual(self._decode(self._capture(window=window))[:2], (400, 600))

    def test_a_window_off_the_screen_edge_without_compositing_is_refused(self):
        # Measured live: this raised "cannot read pixels: BadMatch" typed
        # as a window that had gone.
        editor = self.gui._display.editor
        editor._geom = (-50, 0, 800, 600)
        editor._root_pos = (-50, 0)
        window = self.gui.windows()[0]
        with self.assertRaises(CaptureRegionUnsupported) as raised:
            self.gui.capture(window=window)
        self.assertIn("edge of the screen", str(raised.exception))
        self.assertNotIsInstance(raised.exception, WindowNotFound)

    def test_a_read_the_server_refuses_is_not_a_window_that_has_gone(self):
        from Xlib import error

        editor = self.gui._display.editor

        def refuse(*args):
            raise error.BadMatch("BadMatch")

        editor.get_image = refuse
        window = self.gui.windows()[0]
        with self.assertRaises(CaptureRegionUnsupported):
            self.gui.capture(window=window)

    def test_a_named_path_is_honoured_and_returned(self):
        descriptor, path = tempfile.mkstemp(suffix=".png")
        os.close(descriptor)
        self.addCleanup(os.unlink, path)
        self.assertEqual(self.gui.capture(path=path, region=(0, 0, 2, 2)), path)
        self.assertEqual(self._decode(path)[0], 2)

    def test_the_read_is_banded_so_one_request_cannot_overflow_the_reply(self):
        # A 4K frame is ~33MB, well past a typical X server's maximum reply
        # length; python-xlib raises rather than splitting, so the read has
        # to be banded here.
        self._capture(region=(0, 0, 8, 200))
        requests = self.gui._display.root.image_requests
        self.assertGreater(len(requests), 1)
        self.assertEqual(sum(r[3] for r in requests), 200)
        self.assertEqual([r[1] for r in requests][:2], [0, 64])

    def test_channel_masks_come_from_the_root_visual_not_the_first_one(self):
        # The fake advertises a decoy visual with red and blue swapped
        # ahead of the real one. Taking the first visual on the depth would
        # produce an image that looks fine and has its colours reversed.
        _, _, rows = self._decode(self._capture(region=(1, 0, 1, 1)))
        self.assertEqual(rows[0], bytes([1, 0, 0x40]))

    def test_msb_first_servers_decode_the_other_way_round(self):
        # image_byte_order is read from the connection rather than assumed,
        # because a big-endian server sends the same pixel reversed.
        self.gui._display.image_byte_order = 1
        _, _, rows = self._decode(self._capture(region=(5, 7, 1, 1)))
        # Same four bytes (0x40, green, red, 0), read most-significant
        # first: the channels land in different bits entirely.
        self.assertEqual(rows[0], bytes([7, 5, 0]))

    def test_the_fast_and_general_decoders_agree(self):
        # The whole risk of a special case: it is fast and it is wrong, and
        # nothing notices because the general path never runs on the
        # machine that would catch it. Same buffer through both.
        data = self.gui._display.root.get_image(3, 4, 6, 5, 2, 0xFFFFFFFF).data
        fast = self.gui._to_rgb_rows(data, 6, 5)
        with mock.patch.object(self.module.X11Backend, "_DIRECT_MASKS", (0, 0, 0)):
            general = self.gui._to_rgb_rows(data, 6, 5)
        self.assertEqual(fast, general)
        self.assertEqual(fast[0][0:3], bytes([3, 4, 0x40]))

    def test_a_narrow_channel_is_scaled_up_to_a_full_byte(self):
        # A 16-bit 5-6-5 visual: 5-bit red at full scale must decode to 255,
        # not 248, or every screenshot on such a server comes back dim.
        screen = self.gui._display.screen()
        visual = types.SimpleNamespace(
            visual_id=screen.root_visual,
            red_mask=0xF800,
            green_mask=0x07E0,
            blue_mask=0x001F,
        )
        self.gui._display.screen = lambda n=0: types.SimpleNamespace(
            width_in_pixels=32,
            height_in_pixels=32,
            root=self.gui._display.root,
            root_visual=visual.visual_id,
            allowed_depths=[types.SimpleNamespace(depth=16, visuals=[visual])],
        )
        # One white pixel, 16 bits: all channels at maximum.
        rows = self.gui._to_rgb_rows(b"\xff\xff", 1, 1)
        self.assertEqual(rows[0], bytes([255, 255, 255]))
        # And as a server really sends it, padded to a whole word.
        rows = self.gui._to_rgb_rows(b"\xff\xff\x00\x00", 1, 1)
        self.assertEqual(rows[0], bytes([255, 255, 255]))

    def test_an_unsupported_pixel_size_is_refused(self):
        with self.assertRaises(CapabilityUnsupported):
            self.gui._to_rgb_rows(b"\x00" * 8, 1, 1)  # 8 bytes per pixel

    def test_a_visual_the_screen_never_advertised_is_refused(self):
        self.gui._display.screen = lambda n=0: types.SimpleNamespace(
            width_in_pixels=32,
            height_in_pixels=32,
            root=self.gui._display.root,
            root_visual=0xDEAD,
            allowed_depths=[],
        )
        with self.assertRaises(CapabilityUnsupported):
            self.gui.capture(region=(0, 0, 2, 2))

    def test_the_live_root_size_wins_over_the_connection_setup_record(self):
        # The bug this pins, hit the first time X11 capture ran against a
        # real server: screen.width_in_pixels comes from the connection
        # *setup*, which the server sends once and never revises, so after
        # a RandR resize it reports the size the screen used to be. In a
        # VM whose guest resolution follows the host window that is stale
        # immediately -- and asking GetImage for the old, larger rectangle
        # is BadMatch, not a soft failure.
        self.gui._display.root._geom = (0, 0, 1280, 720)
        width, height, _ = self._decode(self._capture())
        self.assertEqual((width, height), (1280, 720))
        # And the read was actually bounded by it.
        self.assertEqual(
            max(r[0] + r[2] for r in self.gui._display.root.image_requests), 1280
        )

    def test_a_region_outside_the_screen_says_so_instead_of_badmatch(self):
        # X answers BadMatch and names none of the numbers involved, so it
        # cannot tell you which side was wrong. ValueError rather than a
        # typed capability error, deliberately: a bad region is the
        # caller's geometry, not this installation's mechanism, and the
        # composite caches mechanism failures for the whole session.
        with self.assertRaises(ValueError) as caught:
            self.gui.capture(region=(1900, 0, 200, 100))
        message = str(caught.exception)
        self.assertIn("200x100", message)
        self.assertIn("(1900, 0)", message)
        self.assertIn("1920x1080", message)
        self.assertEqual(self.gui._display.root.image_requests, [])

    def test_a_negative_origin_is_refused_too(self):
        with self.assertRaises(ValueError):
            self.gui.capture(region=(-10, 0, 100, 100))

    def test_one_pixel_of_covering_overhang_is_fitted(self):
        # check_region covers fractional coordinates outward, so an
        # edge-flush region legitimately lands one pixel past the drawable;
        # the shared fit reads the rectangle that exists instead of
        # refusing the capture the covering exists to serve.
        width, height, _ = self._decode(self._capture(region=(1820, 0, 101, 100)))
        self.assertEqual((width, height), (100, 100))

    def test_a_region_exactly_filling_the_screen_is_allowed(self):
        # The boundary must not be off by one.
        width, height, _ = self._decode(self._capture(region=(0, 0, 1920, 1080)))
        self.assertEqual((width, height), (1920, 1080))

    def test_an_unreadable_root_is_not_reported_as_a_missing_window(self):
        # WindowNotFound would be actively misleading with no window in play.
        def boom():
            raise RuntimeError("connection reset")

        self.gui._display.root.get_geometry = boom
        with self.assertRaises(CapabilityUnsupported):
            self.gui.capture()

    def test_screen_capture_is_withdrawn_under_xwayland(self):
        # The trap tools.py already encodes as `x11_only`: the X connection
        # works, and cannot see the Wayland session around it. Native
        # Wayland surfaces are never composited into the X root window, so
        # a root GetImage cannot return the desktop -- seen live on GNOME
        # 50 as BadMatch, but success would have been worse, since an empty
        # X root is a valid image of entirely the wrong thing.
        from pyguitest.session import SessionType

        gui = self.module.X11Backend(
            environment=types.SimpleNamespace(session_type=SessionType.XWAYLAND)
        )
        self.assertNotIn(Capability.SCREEN_CAPTURE, gui.capabilities)

    def test_window_capture_survives_under_xwayland(self):
        # An XWayland-backed X11 client does have its own drawable with its
        # own content, and the composite only ever hands this backend
        # windows it issued itself.
        from pyguitest.session import SessionType

        gui = self.module.X11Backend(
            environment=types.SimpleNamespace(session_type=SessionType.XWAYLAND)
        )
        self.assertIn(Capability.WINDOW_CAPTURE, gui.capabilities)
        # And the rest of the backend is untouched.
        self.assertIn(Capability.POINTER_MOVE, gui.capabilities)
        self.assertIn(Capability.WINDOW_CURSOR_QUERY, gui.capabilities)

    def test_a_real_x_session_keeps_screen_capture(self):
        from pyguitest.session import SessionType

        gui = self.module.X11Backend(
            environment=types.SimpleNamespace(session_type=SessionType.X11)
        )
        self.assertIn(Capability.SCREEN_CAPTURE, gui.capabilities)

    def test_manager_dependent_capabilities_go_with_no_window_manager(self):
        # The four operations this backend can only ask a manager to carry
        # out, as EWMH client messages to the root. With nothing listening the
        # message goes nowhere and nothing errors -- `_moveresize` measured
        # that on a bare Xvfb -- so a declared capability would promise an
        # operation whose failure is indistinguishable from success.
        self.gui._display.root.supporting_wm = None
        for cap in (
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_MAXIMIZE,
            Capability.WINDOW_CLOSE,
        ):
            with self.subTest(capability=cap):
                self.assertNotIn(cap, self.gui.capabilities)

    def test_directly_served_window_operations_survive_with_no_manager(self):
        # The guard against the opposite error. An X server with no manager is
        # a working X server: activate, lower, minimize and title-set go
        # through configure/set_input_focus/unmap/set_wm_name, which need no
        # manager, and withholding them would under-report the session.
        self.gui._display.root.supporting_wm = None
        for cap in (
            Capability.WINDOW_ACTIVATE,
            Capability.WINDOW_LOWER,
            Capability.WINDOW_MINIMIZE,
            Capability.WINDOW_TITLE_SET,
            Capability.WINDOW_LIST,
            Capability.WINDOW_GEOMETRY,
            Capability.POINTER_MOVE,
        ):
            with self.subTest(capability=cap):
                self.assertIn(cap, self.gui.capabilities)

    def test_a_managed_session_keeps_all_four(self):
        # The control: the same reads against a root that owns
        # _NET_SUPPORTING_WM_CHECK, so the withholding above is known to come
        # from the probe rather than from the capabilities never being there.
        for cap in (
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_MAXIMIZE,
            Capability.WINDOW_CLOSE,
        ):
            with self.subTest(capability=cap):
                self.assertIn(cap, self.gui.capabilities)

    def test_a_stale_root_property_is_not_a_live_manager(self):
        # A manager that exited without tidying up leaves the root property
        # behind. Reading only the root reports a manager that is gone, which
        # puts the four back to succeeding while doing nothing -- the exact
        # failure the probe exists to prevent. EWMH's second half is what
        # tells the two apart: the check window must name itself.
        self.gui._display.wm_check.supporting_wm = None
        self.assertFalse(self.gui._has_window_manager)
        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_a_check_window_naming_someone_else_is_not_a_live_manager(self):
        # The reference has to point back at itself. Anything else is not the
        # handshake, so it is not a manager this can rely on.
        self.gui._display.wm_check.supporting_wm = 101
        self.assertFalse(self.gui._has_window_manager)

    def test_a_vanished_check_window_is_not_a_live_manager(self):
        # The id outlives the window: create_resource_object on a dead id
        # raises, which is BadWindow in the real thing.
        del self.gui._display._by_id[_WM_CHECK_ID]
        self.assertFalse(self.gui._has_window_manager)

    def test_an_unreadable_root_is_treated_as_unmanaged(self):
        # capabilities feeds supports(), which may not throw; and of the two
        # possible wrong answers, claiming the silent operations is the one
        # that cannot be recovered from at the call site.
        def boom(atom, kind):
            raise RuntimeError("connection reset")

        self.gui._display.root.get_full_property = boom
        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_a_manager_that_advertises_no_moveresize_loses_placement(self):
        # The question after "is there a manager". Measured live on COSMIC
        # (`Smithay X WM`) and niri (`xwayland-satellite`): both own
        # _NET_SUPPORTING_WM_CHECK, so the handshake passes, and neither
        # lists _NET_MOVERESIZE_WINDOW or _NET_CLOSE_WINDOW in
        # _NET_SUPPORTED. A move against an Xwayland window there returned
        # success and left the window where it was.
        self.gui._display.root.net_supported = (
            "_NET_WM_STATE",
            "_NET_WM_STATE_MAXIMIZED_VERT",
            "_NET_WM_STATE_MAXIMIZED_HORZ",
        )
        self.assertTrue(self.gui._has_window_manager)
        caps = self.gui.capabilities
        self.assertNotIn(Capability.WINDOW_PLACEMENT, caps)
        self.assertNotIn(Capability.WINDOW_RESIZE, caps)
        self.assertNotIn(Capability.WINDOW_CLOSE, caps)
        # What it does advertise is kept: withholding that would be the
        # opposite error.
        self.assertIn(Capability.WINDOW_MAXIMIZE, caps)

    def test_maximize_needs_the_two_maximized_states_not_just_wm_state(self):
        # `_NET_WM_STATE` alone says the manager has a state mechanism, not
        # that maximize is one of its states.
        self.gui._display.root.net_supported = ("_NET_WM_STATE",)
        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_a_compliant_manager_keeps_all_four(self):
        # The control: Mutter/Muffin on a real X11 session advertises all of
        # these among its 84 hints, so a session with a real manager is
        # unaffected by the check.
        for cap in (
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_MAXIMIZE,
            Capability.WINDOW_CLOSE,
        ):
            with self.subTest(capability=cap):
                self.assertIn(cap, self.gui.capabilities)

    def test_an_absent_net_supported_withholds(self):
        # Read the way the handshake reads a failure, and for the same
        # reason: of the two wrong answers, claiming an operation that
        # silently does nothing is the one a caller cannot recover from.
        # EWMH requires a compliant manager to list what it supports, so an
        # absent property is the manager's own statement.
        self.gui._display.root.net_supported = None
        self.assertNotIn(Capability.WINDOW_PLACEMENT, self.gui.capabilities)

    def test_an_unreadable_net_supported_withholds(self):
        # Its own test rather than a second assertion in the one above: the
        # read is cached for a second, so a second answer inside that window
        # would come from the cache and prove nothing.
        def boom(atom, kind):
            raise RuntimeError("connection reset")

        self.gui._display.root.get_full_property = boom
        self.assertNotIn(Capability.WINDOW_CLOSE, self.gui.capabilities)

    def test_the_advertised_read_is_reused_rather_than_repeated(self):
        # `capabilities` is read on every dispatched call, so three property
        # reads and five interned names per read landed on every click: 0.79
        # ms against a live X server where the whole of `capabilities` cost
        # 0.12 ms. Counted here rather than timed, which is the part a test
        # can hold.
        reads = []
        root = self.gui._display.root
        original = root.get_full_property

        def counting(atom, kind):
            if atom == "_NET_SUPPORTED":
                reads.append(atom)
            return original(atom, kind)

        root.get_full_property = counting
        # The clock is frozen rather than trusted: against the real one, a
        # scheduling delay between the first read and the last would expire
        # the window and refresh legitimately, failing this on timing rather
        # than on behaviour. The expiry test below moves `_advertised_at`
        # back instead, so it needs no patch.
        with mock.patch("pyguitest.backends.x11.time.monotonic", return_value=1000.0):
            for _ in range(5):
                self.gui.capabilities
        self.assertEqual(len(reads), 1, "one read should serve the whole second")

    def test_a_replaced_manager_is_picked_up_after_the_window(self):
        # The cache is why the read is cheap; it must not be why a changed
        # answer is missed. A manager being *replaced* is the only thing that
        # changes this property, and the next read after the window sees it.
        self.assertIn(Capability.WINDOW_PLACEMENT, self.gui.capabilities)
        self.gui._display.root.net_supported = ("_NET_WM_STATE",)
        # Keyed by screen number since the third round; the default screen is
        # the one `capabilities` read.
        default = self.gui._display.get_default_screen()
        self.gui._advertised_at[default] -= self.gui._ADVERTISED_TTL + 0.01
        self.assertNotIn(Capability.WINDOW_PLACEMENT, self.gui.capabilities)

    def test_no_environment_is_assumed_to_be_a_real_x_server(self):
        # A directly-constructed backend has always assumed this.
        self.assertIn(Capability.SCREEN_CAPTURE, self.gui.capabilities)

    def test_screens_report_the_live_root_size_not_the_setup_record(self):
        # Same staleness that cost a BadMatch in capture(), but quieter and
        # worse: a caller centring a click on these numbers gets no error,
        # just a click in the wrong place.
        self.gui._display.root._geom = (0, 0, 1280, 720)
        screen = self.gui.screens()[0]
        self.assertEqual((screen.width, screen.height), (1280, 720))

    def test_screens_report_each_randr_monitor_not_the_x_screen_holding_them(self):
        # The defect this closes: two monitors are one X screen with two
        # outputs inside it, so iterating screen_count() answered "one
        # screen" of their combined size -- true about the protocol and
        # useless about the desk.
        monitors = [
            Screen(index=0, width=1280, height=1024, name="DP-1"),
            Screen(index=1, width=1280, height=1024, name="DP-2"),
        ]
        self.gui._randr_monitors = lambda root, start: [
            Screen(index=start + i, width=m.width, height=m.height, name=m.name)
            for i, m in enumerate(monitors)
        ]
        screens = self.gui.screens()
        self.assertEqual([(s.width, s.height) for s in screens], [(1280, 1024)] * 2)
        self.assertEqual([s.name for s in screens], ["DP-1", "DP-2"])
        self.assertEqual([s.index for s in screens], [0, 1])

    def test_screens_fall_back_to_the_x_screen_when_randr_cannot_answer(self):
        # No extension, a python-xlib without get_monitors, or a server that
        # errors on the request: the X screen is still an answer, and a
        # purely informational call should not raise over it.
        self.gui._randr_monitors = lambda root, start: []
        screens = self.gui.screens()
        self.assertEqual([s.name for s in screens], ["screen0"])
        self.assertEqual((screens[0].width, screens[0].height), (1920, 1080))

    def test_every_root_is_asked_and_the_indexes_stay_contiguous(self):
        # A `:0.1` second X screen has a root of its own: asking RandR about
        # only the default one would drop it from the list. Here the first
        # root reports two monitors and the second reports none, so the
        # fallback entry has to continue the numbering rather than restart.
        self.gui._display.extra_roots = [self.gui._display.root]

        def monitors(root, start):
            if start == 0:
                return [
                    Screen(index=0, width=800, height=600, name="HDMI-1"),
                    Screen(index=1, width=800, height=600, name="HDMI-2"),
                ]
            return []

        self.gui._randr_monitors = monitors
        screens = self.gui.screens()
        self.assertEqual([s.name for s in screens], ["HDMI-1", "HDMI-2", "screen1"])
        self.assertEqual([s.index for s in screens], [0, 1, 2])

    def test_screens_fall_back_to_the_setup_size_if_the_root_is_unreadable(self):
        # A stale size still beats no answer for a purely informational call.
        def boom():
            raise RuntimeError("connection reset")

        self.gui._display.root.get_geometry = boom
        screen = self.gui.screens()[0]
        self.assertEqual((screen.width, screen.height), (1920, 1080))

    def test_a_window_capture_does_not_require_screen_capture(self):
        # The live failure: under XWayland this backend keeps
        # WINDOW_CAPTURE and drops SCREEN_CAPTURE, and capture(window=...)
        # was refused with "SCREEN_CAPTURE is unsupported on x11" -- a
        # capability the per-window path never uses. Reproduced by
        # capturing with SCREEN_CAPTURE withdrawn exactly as XWayland does.
        from pyguitest.session import SessionType

        self.gui.environment = types.SimpleNamespace(session_type=SessionType.XWAYLAND)
        self.assertNotIn(Capability.SCREEN_CAPTURE, self.gui.capabilities)

        window = self.gui.windows()[0]
        path = self.gui.capture(window=window)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        width, height, _ = self._decode(path)
        self.assertEqual((width, height), (800, 600))

    def test_a_whole_screen_capture_still_requires_screen_capture(self):
        from pyguitest.session import SessionType

        self.gui.environment = types.SimpleNamespace(session_type=SessionType.XWAYLAND)
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.gui.capture()
        self.assertIn("SCREEN_CAPTURE", str(caught.exception))

    def test_a_region_capture_also_requires_screen_capture(self):
        from pyguitest.session import SessionType

        self.gui.environment = types.SimpleNamespace(session_type=SessionType.XWAYLAND)
        with self.assertRaises(CapabilityUnsupported):
            self.gui.capture(region=(0, 0, 10, 10))


class TestGeometryDirection(X11TestCase):
    """geometry() translated through the root in the wrong direction.

    `w.translate_coords(src, x, y)` sends `src_wid=src, dst_wid=w`, so asking
    the *handle* to translate the root's origin returns where the root is in
    the window's coordinates -- the negation of the position wanted. Invisible
    for as long as every window under test sat at (0, 0), and caught on a bare
    Xvfb with a second window at (600, 400), which read back as (-600, -400).
    """

    def test_a_window_away_from_the_origin_reads_back_where_it_is(self):
        away = FakeWindow("Away", geom=(0, 0, 320, 200), root_pos=(600, 400))
        self.assertEqual(self.gui.geometry(away), (600, 400, 320, 200))

    def test_the_origin_is_not_negated(self):
        away = FakeWindow("Away", geom=(0, 0, 10, 10), root_pos=(600, 400))
        x, y, _, _ = self.gui.geometry(away)
        self.assertGreater(x, 0)
        self.assertGreater(y, 0)

    def test_a_window_at_the_origin_is_where_the_bug_hid(self):
        # Negation is invisible at (0, 0), which is why every existing test
        # agreed with a backend that had this backwards.
        origin = FakeWindow("Origin", geom=(0, 0, 310, 263), root_pos=(0, 0))
        self.assertEqual(self.gui.geometry(origin), (0, 0, 310, 263))


class TestDisplayNameReachesTheBackend(unittest.TestCase):
    """`backend_options={"display_name": ...}` had nowhere to go.

    `X11Backend.__init__` has always taken `display_name`, but the factory
    `connect()` builds it through accepted no options, so asking for a display
    by argument raised TypeError and `$DISPLAY` was the only route.
    """

    def test_the_factory_forwards_a_display_name(self):
        patcher = install_fake_xlib()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import _x11_factory
        from pyguitest.session import Compositor, Environment, SessionType

        environment = Environment(SessionType.X11, Compositor.NONE)
        self.assertIsNotNone(_x11_factory(environment, display_name=":99"))

    def test_the_factory_still_builds_with_no_options(self):
        patcher = install_fake_xlib()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import _x11_factory
        from pyguitest.session import Compositor, Environment, SessionType

        environment = Environment(SessionType.X11, Compositor.NONE)
        self.assertIsNotNone(_x11_factory(environment))


class TestKeysymGroupsAreLoaded(unittest.TestCase):
    """Every keysym family `press_key` is expected to name has to be loaded.

    `load_keysym_group` is what puts a family's names where
    `string_to_keysym` can find them, and python-xlib auto-loads only
    'miscellany' and 'latin1'. Anything else answered NoSymbol -- an honest
    refusal for a key the server actually has.

    Both cases here were measured against a live X11 session. The recorder
    names a `ru` layout's keys `Cyrillic_ef` (it fell back to the hex
    `0x6c6` until its own group list grew), and a chord over one generates
    `send_keys('^({Cyrillic_ef})')`, which this side has to resolve or the
    fix merely moves the failure. `XF86_AudioMute` is the older case: the
    recorder's docstring has claimed `press_key` resolves media keys since
    that naming went in, and it did not here.
    """

    REPRESENTATIVE = {
        "Cyrillic_ef": "cyrillic",
        "Greek_alpha": "greek",
        "Lcaron": "latin2",
        "hebrew_aleph": "hebrew",
        "Thai_kokai": "thai",
        "XF86_AudioMute": "xf86",
        "ISO_Level3_Shift": "xkb",
        "Return": "miscellany",
    }

    def test_one_name_from_each_loaded_group_resolves(self):
        from pyguitest.backends.x11 import _xlib

        parts = _xlib()
        if parts is None:
            self.skipTest("python-xlib is not installed")
        XK = parts[1]
        for name, group in sorted(self.REPRESENTATIVE.items()):
            with self.subTest(name=name, group=group):
                self.assertTrue(
                    XK.string_to_keysym(name),
                    f"{name!r} answers NoSymbol, so the {group!r} group is "
                    "not loaded and press_key cannot name that family",
                )


if __name__ == "__main__":
    unittest.main()
