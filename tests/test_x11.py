"""X11 backend tests against a stand-in python-xlib.

The architectural point under test: X11 serves the tier-6 capabilities that no
Wayland compositor can. The tier scale is a Wayland ceiling, not an absolute
one, and the capability set is how a caller discovers the difference.
"""

import os
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

from pyguitest.capabilities import Capability, Tier
from pyguitest.errors import (
    BackendUnavailable,
    CapabilityUnsupported,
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
        if self.async_error is not None and onerror is not None:
            onerror(self.async_error, None)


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
    """

    def __init__(self, window=None, client_type=None, data=None):
        # An Xlib window resource or a bare integer id, which is what the
        # library's own Window field packs. Anything else -- a KWin UUID
        # string, a GNOME Shell sequence wrapped in the wrong type -- is what
        # raises there, and what the backend has to have refused already.
        if window is not None and not isinstance(window, (int, FakeWindow)):
            # python-xlib's own message, from struct.pack.
            raise struct.error("required argument is not an integer")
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
        # default) means an EWMH-unaware WM -- windows() falls back to a
        # tree walk. A test sets this to the ids create_resource_object
        # should resolve, to exercise the EWMH path instead.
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

    def query_pointer(self):
        return types.SimpleNamespace(root_x=640, root_y=480, mask=0x100)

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
        self.synced = 0
        self.events = []
        self.closed = False
        self.image_byte_order = 0

    def query_extension(self, name):
        return True

    def screen_count(self):
        return 1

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
            root=self.root,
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
    # four -- 'd'/'D' in group 1, 'e'/'E' in group 2, the AltGr-only shape
    # -- and the rest are single-level. Keysyms outside this table have no
    # keycode, exercising the "unmapped" rejection path.
    _KEYCODE_LEVELS = {
        38: [0x61, 0x41],  # a, A
        56: [0x62, 0x42],  # b, B
        40: [0x64, 0x44, 0x65, 0x45],  # d, D, e, E
        50: [0xFFE1],  # Shift_L
        92: [0xFE03],  # ISO_Level3_Shift
        36: [0xFF0D],  # Return
        23: [0xFF09],  # Tab
    }
    _KEYSYM_TO_KEYCODE = {
        keysym: keycode
        for keycode, levels in _KEYCODE_LEVELS.items()
        for keysym in levels
    }

    def keysym_to_keycode(self, keysym):
        return self._KEYSYM_TO_KEYCODE.get(keysym, 0)

    def get_keyboard_mapping(self, first_keycode, count):
        return [self._KEYCODE_LEVELS.get(first_keycode + i, []) for i in range(count)]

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

    def xtest_fake_input(self, event_type, detail=0, **kw):
        self.events.append((event_type, detail, kw))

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
    # Real GetImage format values: XYBitmap=0, XYPixmap=1, ZPixmap=2.
    X.XYBitmap, X.XYPixmap, X.ZPixmap = 0, 1, 2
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
    return mock.patch.dict(
        sys.modules,
        {
            "Xlib": xlib,
            "Xlib.X": X,
            "Xlib.XK": XK,
            "Xlib.display": display,
            "Xlib.ext": ext,
            "Xlib.ext.xtest": xtest,
            "Xlib.protocol": protocol,
            "Xlib.protocol.event": event,
        },
    )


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
    def test_the_root_is_walked_but_not_reported(self):
        # Mapped, not override-redirect and nameless, the root would
        # otherwise pass the tree walk's filter and list as a screen-sized
        # untitled window under every point.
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
        # of its own. A window manager never manages an InputOnly window.
        focus_child = FakeWindow("", geom=(-1, -1, 1, 1))
        focus_child.win_class = 2  # InputOnly
        self.gui._display.editor._children.append(focus_child)
        focus_child._parent = self.gui._display.editor
        self.assertEqual([w.title for w in self.gui.windows()], ["Editor", "Browser"])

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
        # unmaps the client -- so applying the tree-walk filter to the EWMH
        # list would hide a window a caller can still restore.
        minimized = FakeWindow("Minimized", geom=(0, 0, 300, 200))
        minimized.unmap()
        self.gui._display._by_id[102] = minimized
        self.gui._display.root.client_list_ids = [100, 101, 102]
        self.assertEqual(
            [w.title for w in self.gui.windows()],
            ["Editor", "Browser", "Minimized"],
        )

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
        flags, x, y, width, height = values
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
        flags, x, y, width, height = message.data[1]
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

    def test_falls_back_to_the_tree_walk_without_net_client_list(self):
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

    def test_minimize_unmaps(self):
        window = self.gui.windows()[0]
        self.gui.minimize_window(window)
        self.assertFalse(window.handle.mapped)
        self.gui.minimize_window(window, minimized=False)
        self.assertTrue(window.handle.mapped)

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
        self.gui.minimize_window(window)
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
        flags, x, y, width, height = message.data[1]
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
        flags, x, y, width, height = message.data[1]
        self.assertEqual((width, height), (560, 465))
        self.assertFalse(flags & (1 << 8) or flags & (1 << 9))
        self.assertTrue(flags & (1 << 10) and flags & (1 << 11))
        window._geom = window._geom[:2] + (width, height)
        self.assertEqual(self.gui.geometry(window)[2:], (500, 400))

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

    def test_a_group_2_character_holds_the_group_switch_key_not_shift(self):
        # The bug: 'e' lives at level 2 (keyboard group 2, an AltGr-only
        # symbol on a real layout), and the old code held Shift for any
        # non-zero level, which types the *group-1* character at that same
        # keycode instead -- wrong output with no error raised.
        self.gui.type_text("e")
        events = list(self.gui._display.events)
        group_switch, e = (
            self.gui._group_switch_keycode(),
            self.gui._keycode("e"),
        )
        self.assertEqual(
            [detail for _etype, detail, _kw in events],
            [group_switch, e, e, group_switch],
        )
        shift = self.gui._keycode("Shift_L")
        self.assertNotIn(shift, [detail for _etype, detail, _kw in events])

    def test_a_group_2_shifted_character_holds_both_modifiers(self):
        # 'E' is level 3: group 2 *and* shifted, so both keys are held,
        # Shift first (outermost), and released in the reverse order.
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
        from pyguitest.errors import CapabilityUnsupported

        with mock.patch.object(self.gui, "_group_switch_keycode", return_value=None):
            with self.assertRaises(CapabilityUnsupported):
                self.gui.type_text("e")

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

    def test_control_characters_resolve_by_name_not_codepoint(self):
        # string_to_keysym("\n") finds no keysym named "\n" and returns
        # NoSymbol; the fix routes control characters through their proper
        # keysym name ("Return") before falling through to that lookup.
        self.assertEqual(self.gui._char_keysym("\n"), 0xFF0D)
        self.gui.type_text("\n")
        keycodes = [detail for _etype, detail, _kw in self.gui._display.events]
        self.assertEqual(keycodes, [self.gui._keycode("Return")] * 2)

    def test_non_latin1_character_uses_the_unicode_keysym_form(self):
        # Codepoints above U+00FF need 0x01000000 | codepoint; the bare
        # ordinal (what `ord(char)` alone produces) is not a valid keysym.
        codepoint = ord("€")
        self.assertGreater(codepoint, 0xFF)
        self.assertEqual(self.gui._char_keysym("€"), 0x01000000 | codepoint)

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


if __name__ == "__main__":
    unittest.main()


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
        self.gui._advertised_at -= self.gui._ADVERTISED_TTL + 0.01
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
