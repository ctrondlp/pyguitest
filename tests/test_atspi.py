"""AT-SPI adapter tests against a stand-in dogtail.

dogtail needs a live accessibility bus, so these fake the module to check the
adapter's own logic: capability gating, the Wayland coordinate refusal, and
frame filtering.
"""

import dataclasses
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import pyguitest
from pyguitest import Window
from pyguitest.capabilities import Capability
from pyguitest.errors import (
    BackendCallTimeout,
    BackendUnavailable,
    CapabilityUnsupported,
    ElementGone,
    ElementNotActionable,
    ElementNotFound,
    PyGUITestError,
    WindowNotFound,
)
from pyguitest.roles import Role, spellings
from pyguitest.session import SessionType, detect

try:
    import gi as _gi_probe

    _gi_probe.require_version("Atspi", "2.0")
    from gi.repository import Atspi as _RealAtspi

    _HAVE_ATSPI = True
except Exception:  # noqa: BLE001 - the failure is the test's own concern
    _HAVE_ATSPI = False

_FAKE_SCREEN_COORDS = 0
"""`Atspi.CoordType.SCREEN`'s value, as a plain int: the fakes compare it
numerically and never need the real enum."""

_FAKE_WINDOW_COORDS = 1
"""`Atspi.CoordType.WINDOW`'s value, likewise -- what `fake_pyatspi` names
`WINDOW_COORDS`, and what `FakeNode.window_position` answers to."""


class FakeState:
    """Stands in for a pyatspi StateSet."""

    def __init__(self, states=()):
        self._states = set(states)

    def contains(self, state):
        return state in self._states


class FakeRect:
    """Stands in for the BoundingBox pyatspi's getExtents returns."""

    def __init__(self, x, y, width, height):
        self.x = x
        self.y = y
        self.width = width
        self.height = height


class FakeComponent:
    """Stands in for pyatspi's Component interface on one node.

    getAccessibleAtPoint answers about the node's own children and returns
    None for a point outside the node, which is what the real one does and
    what lets element_at walk frames until one claims the point.
    """

    def __init__(self, node):
        self.node = node

    def getExtents(self, coord_type):
        x, y = self.node.rect_origin(coord_type)
        width, height = self.node.size
        return FakeRect(x, y, width, height)

    def getAccessibleAtPoint(self, x, y, coord_type):
        if not self.node.covers(x, y, coord_type):
            return None
        for child in self.node.children:
            if child.covers(x, y, coord_type):
                return child
        return None


class FakeNode:
    def __init__(
        self,
        name="",
        role="filler",
        children=(),
        position=(0, 0),
        size=(0, 0),
        active=False,
        sensitive=True,
        description="",
        pid=0,
        component=True,
        dead=False,
        actions=None,
        click_raises=None,
        state_set=(),
        value=False,
        window_position=None,
    ):
        self.name = name
        self.text = None
        self.value = value
        self._combovalue = None
        self.roleName = role
        self.children = list(children)
        self.position = position
        self.window_position = window_position
        """Where the node says it is in WINDOW coordinates -- relative to its
        own toplevel -- where that differs from `position`, its SCREEN
        answer. None models the common case, WINDOW == SCREEN: every
        native Wayland client (never told where it is, so both are
        window-relative), and an X11 toolkit for a window at the screen's
        origin. The two differ for GTK4 everywhere (SCREEN is (0, 0) for
        every node, WINDOW real) and for GTK3 and Qt under X11 (SCREEN real,
        WINDOW relative to the client window); see
        `atspi._gi_window_coords`."""
        self.size = size
        self.parent = None
        self.showing = True
        self.clicked = False
        self.focused = False
        self._active = active
        # Whether this toolkit/manager pair lets grabFocus make the window
        # active. True by default so every existing test keeps describing a
        # desktop where activation works; the refusal test flips it.
        self.activates_on_grab = True
        self.sensitive = sensitive
        self.description = description
        self._pid = pid
        self.state_set = list(state_set)
        """Fake AT-SPI states, as plain names -- `Element._state_names` reads
        each real state's `.name`, so a bare string here stands in for one
        just as well as a real `Atspi.StateType` member does."""
        self._component = component
        self.dead = dead
        self.actions = actions or {}
        self.actions_performed = []
        self._click_raises = click_raises
        for child in self.children:
            child.parent = self

    def rect_origin(self, coord_type=_FAKE_SCREEN_COORDS):
        """`position`, or `window_position` asked in WINDOW coordinates."""
        if coord_type == _FAKE_WINDOW_COORDS and self.window_position is not None:
            return self.window_position
        return self.position

    def covers(self, x, y, coord_type=_FAKE_SCREEN_COORDS):
        left, top = self.rect_origin(coord_type)
        width, height = self.size
        return left <= x < left + width and top <= y < top + height

    def queryComponent(self):
        if not self._component:
            raise NotImplementedError("no Component interface")
        return FakeComponent(self)

    def get_process_id(self):
        return self._pid

    def click(self):
        if self._click_raises is not None:
            raise self._click_raises
        self.clicked = True

    def doActionNamed(self, name):
        self.actions_performed.append(name)

    @property
    def combovalue(self):
        """Stands in for dogtail's combovalue: the last value written to it."""
        return self._combovalue

    @combovalue.setter
    def combovalue(self, value):
        self._combovalue = value

    def grabFocus(self):
        # Two things, because a real toolkit may do either: focus the
        # accessible, and -- only where the manager honours it -- make the
        # window active. `activates_on_grab` is how a test picks which
        # desktop it is standing in; the measured ones (Debian GNOME and
        # GhostBSD MATE) do the first and not the second.
        self.focused = True
        if self.activates_on_grab:
            # `state_set`, not just the `_active` flag: `active_window`
            # reads the state *names* off `state_set` (see
            # `_node_state_names`), which is the path a real dogtail node
            # answers on, so a fake that sets only the flag models a
            # window that never became active.
            self._active = True
            if "ACTIVE" not in self.state_set:
                self.state_set = [*self.state_set, "ACTIVE"]

    def getState(self):
        return FakeState({"STATE_ACTIVE"} if self._active else set())

    def findChildren(self, pred):
        # Real dogtail accepts a GenericPredicate (has .matches) or a plain
        # node -> bool function -- see AccessibleObject.find_all_descendants.
        # find_elements now builds the latter, so this fake needs to accept
        # both, exactly like the real thing.
        test = pred.matches if hasattr(pred, "matches") else pred
        out = []
        for child in self.children:
            if test(child):
                out.append(child)
            out.extend(child.findChildren(pred))
        return out

    def applications(self):
        return self.children

    def __len__(self):
        """Child count, as dogtail's `Node` answers it.

        dogtail makes a node a *sequence of its own children* -- `__len__`
        and `__getitem__`, no `__iter__` -- which is how `_past_a_container`
        reads them: `list(node)` walks `node[0]`, `node[1]`, ... until
        `IndexError`. A fake without the pair made that step see a node with
        no children, which is exactly the shape the code around it is written
        to treat as a dead node, so the one toolkit case that step exists for
        answered the tab list and looked like a passing negative control.
        """
        return len(self.children)

    def __getitem__(self, index):
        return self.children[index]

    def __bool__(self):
        # dogtail answers `self is not None`, deliberately not "has
        # children" -- so `if node:` is not a question about the tree, and
        # defining `__len__` above must not quietly turn it into one here.
        return True


class _PageTab(FakeNode):
    """A GtkNotebook page tab: a rectangle only as wide as its label.

    The one shape that breaks the geometric nesting `_descend` rests on. A
    notebook publishes a page's *contents* as children of the `page tab`,
    whose own rectangle is the little label at the top -- so the tab does not
    contain its own children, which every other node here does. The real
    `getAccessibleAtPoint` answers for a point in the page body anyway (Gtk's
    accessible hands that question on to the page), where the plain
    `FakeComponent` above refuses any point its own node does not cover --
    the check that makes it a stand-in for the ordinary case and not for this
    one, so the tab gets a component without it.
    """

    def queryComponent(self):
        if not self._component:
            raise NotImplementedError("no Component interface")
        return _PageTabComponent(self)


class _PageTabComponent(FakeComponent):
    def getAccessibleAtPoint(self, x, y, coord_type):
        for child in self.node.children:
            if child.covers(x, y):
                return child
        return None


class _WindowCoordsNode(FakeNode):
    """A node that answers a point it is nowhere near.

    What a toolkit reporting widgets in *window* coordinates does: a native
    Wayland client is never told where it sits, so its elements answer for a
    point hundreds of pixels away -- seen live as a terminal's "New Terminal"
    button, extents (0, 0, 34, 34), returned for a point at (49, 83).

    `_descend` refuses that by requiring every answer to contain the point,
    and the page-tab step beside it asks children directly, where the
    ordinary descent asks the parent for the child at the point -- so that is
    the one place the guard could be lost.
    """

    def queryComponent(self):
        if not self._component:
            raise NotImplementedError("no Component interface")
        return _WindowCoordsComponent(self)


class _WindowCoordsComponent(FakeComponent):
    def getAccessibleAtPoint(self, x, y, coord_type):
        return self.node.children[0] if self.node.children else None


class _DeepHitNode(FakeNode):
    """A window whose toolkit names the deepest control, gaps included.

    Qt answers `getAccessibleAtPoint` with the deepest node rather than the
    next one down, and gives the pixel between two cells of a grid to the cell
    before it, whose own rectangle stops short of that pixel. `answers` is what
    the window names for every point.
    """

    answers = None

    def queryComponent(self):
        return _DeepHitComponent(self)


class _DeepHitComponent(FakeComponent):
    def getAccessibleAtPoint(self, x, y, coord_type):
        return self.node.answers


class _ReapedStates(FakeNode):
    """A node gone from the bus: reading its state set raises."""

    @property
    def state_set(self):
        raise RuntimeError("the node is gone")

    @state_set.setter
    def state_set(self, value):
        pass


class _DeadApplication:
    """An application that has exited: reading its children raises."""

    @property
    def children(self):
        raise RuntimeError("the application is gone")


class _RaisingSize:
    """Stands in for a node whose Component.size raises, like a dead ponytail.

    It answers `name`, because that is what tells this case apart from a
    stale handle: a live accessible whose *reader* is broken is the
    ponytail condition and withdraws the capability, while a node that has
    gone answers nothing and must not. See
    `AtspiBackend._node_still_answers`.
    """

    def __init__(self, position, error, name="Document - Editor"):
        self.position = position
        self._error = error
        self.name = name

    @property
    def size(self):
        raise self._error


class _GoneNode:
    """A node that has gone: neither its extents nor its name answer.

    The stale-handle case, as distinct from `_RaisingSize` -- which is a
    live accessible whose reader is broken. `AtspiBackend.geometry` latches
    its withdrawal on the second and not the first.
    """

    def __init__(self, error):
        self._error = error

    @property
    def position(self):
        raise self._error

    @property
    def size(self):
        raise self._error

    @property
    def name(self):
        raise self._error


class _RaisesOnDead:
    """A node fully reaped from the bus: even asking if it is dead fails."""

    @property
    def dead(self):
        raise RuntimeError("no accessibility bus for this node")


class FakePredicate:
    def __init__(self, roleName=None, name=None):
        self.roleName = roleName
        self.name = name

    def matches(self, node):
        return self.roleName in (None, node.roleName) and self.name in (None, node.name)


def fake_pyatspi():
    """The pieces of pyatspi this backend reads, as a stand-in module.

    pyatspi is not installed in this environment and is declared in no
    dependency list -- it is meant to come from the distro -- so every test
    that reaches a call needing it supplies this instead.
    """
    module = types.ModuleType("pyatspi")
    module.STATE_ACTIVE = "STATE_ACTIVE"
    module.DESKTOP_COORDS = _FAKE_SCREEN_COORDS
    module.WINDOW_COORDS = _FAKE_WINDOW_COORDS
    return module


def build_tree():
    button = FakeNode("OK", "push button", position=(10, 20), size=(80, 30), pid=4242)
    # Additional children of `frame`, not of `app` -- windows() only counts
    # an application's direct children, so these cannot change window counts
    # or geometry in tests that only look at gui.windows().
    cancel = FakeNode(
        "Cancel", "push button", sensitive=False, position=(110, 20), size=(80, 30)
    )
    notifications = FakeNode(
        "Enable notifications",
        "check box",
        description="Turn notifications on or off",
        position=(10, 70),
        size=(200, 24),
    )
    frame = FakeNode(
        "Document - Editor",
        "frame",
        [button, cancel, notifications],
        (0, 0),
        (800, 600),
    )
    palette = FakeNode("Tools", "tool bar", [])
    app = FakeNode("gedit", "application", [frame, palette])
    return FakeNode("desktop", "desktop frame", [app]), frame, button


def install_fake_dogtail():
    root, frame, button = build_tree()
    dogtail = types.ModuleType("dogtail")
    tree = types.ModuleType("dogtail.tree")
    predicate = types.ModuleType("dogtail.predicate")
    tree.root = root
    predicate.GenericPredicate = FakePredicate
    dogtail.tree = tree
    dogtail.predicate = predicate
    modules = {
        "dogtail": dogtail,
        "dogtail.tree": tree,
        "dogtail.predicate": predicate,
    }
    return mock.patch.dict(sys.modules, modules), frame, button


class AtspiTestCase(unittest.TestCase):
    def setUp(self):
        patcher, self.frame, self.button = install_fake_dogtail()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import atspi

        self.atspi = atspi
        # The fake dogtail needs no accessibility bus, but _dogtail() now
        # probes for one before importing anything (see
        # a11y_bus_reachable). Left unpatched, every test here would go on
        # to ask the real session bus and answer False on any machine
        # without a desktop -- CI included.
        self.set_a11y_bus(True)

    def set_a11y_bus(self, reachable):
        """Pin the a11y-bus answer for one test, spawning nothing."""
        patcher = mock.patch.object(
            self.atspi, "a11y_bus_reachable", return_value=reachable
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def backend(self, session_type=SessionType.X11, **kwargs):
        env = detect({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"})

        return self.atspi.AtspiBackend(
            dataclasses.replace(env, session_type=session_type), **kwargs
        )

    def _open_a_dialog_over_the_main_window(self):
        """One process, two placed toplevels overlapping at (150, 150).

        The fixture's main frame (800x600, listed at the screen origin) gets a
        20x20 button at (140, 140); a 300x200 "Save As" frame, listed at
        (100, 100), carries a 280x180 panel from (10, 10). Screen (150, 150)
        is inside both: the main window's tiny button and the dialog's big
        panel. The size filter in `_source_listings` pairs each frame with
        its own listing (each is hundreds of pixels from the other's), so
        the stacking question is the only one left open. Both frames answer
        (0, 0) for SCREEN and WINDOW alike -- the GTK4 shape -- so on X11
        too they are placed, not believed. Returns the offsets and sizes the
        source lists, main window first.
        """
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        hidden = FakeNode("Hidden", "push button", position=(140, 140), size=(20, 20))
        hidden.parent = self.frame
        self.frame.children.append(hidden)
        panel = FakeNode("Files", "panel", position=(10, 10), size=(280, 180))
        dialog = FakeNode("Save As", "frame", [panel], (0, 0), (300, 200), pid=4242)
        dialog.parent = self.frame.parent
        self.frame.parent.children.append(dialog)
        return [(0, 0), (100, 100)], [(800, 600), (300, 200)]

    def _open_a_qt_dialog_over_the_main_window(self):
        """Two Qt-shaped (trustworthy) toplevels of one process, overlapping.

        Both cover (150, 150). The Qt-shaped counterpart of
        `_open_a_dialog_over_the_main_window`:
        both toplevels report a real SCREEN position with a *different*
        WINDOW one (Qt's own X11 convention: WINDOW is relative to the
        client window, SCREEN is where it really is) -- which is what
        `_app_coords_trustworthy` verifies as trustworthy, so `_hits_in`
        never calls `_placement` for either and `placed_by` stays None for
        both without `_resolve_placements`. The main window's 20x20
        "Hidden" button sits at screen (140, 140); the dialog's 90x60
        "Files" panel sits at screen (110, 110) -- both cover (150, 150),
        and the button is the smaller rectangle, so specificity alone
        picks it even where the dialog is the one actually on top.
        Returns the offsets and sizes the source lists, main window first.
        """
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        button = FakeNode(
            "Hidden",
            "push button",
            position=(140, 140),
            size=(20, 20),
            window_position=(140, 110),
        )
        button.parent = self.frame
        self.frame.children.append(button)
        panel = FakeNode(
            "Files",
            "panel",
            position=(110, 110),
            size=(90, 60),
            window_position=(10, 10),
        )
        dialog = FakeNode(
            "Save As",
            "frame",
            [panel],
            position=(100, 100),
            size=(200, 300),
            window_position=(0, 0),
            pid=4242,
        )
        dialog.parent = self.frame.parent
        self.frame.parent.children.append(dialog)
        return [(0, 0), (100, 100)], [(800, 600), (200, 300)]


class TestAvailability(AtspiTestCase):
    def test_available_when_dogtail_imports(self):
        self.assertTrue(self.atspi.available())

    def test_unreachable_accessibility_bus_declines_before_importing(self):
        # The import is what has to be avoided, not merely reported:
        # dogtail.tree builds its root from pyatspi at import time and
        # libatspi answers an unreachable bus with g_error(), which aborts
        # the process. Seen for real inside scripts/headless-session.sh.
        self.set_a11y_bus(False)
        self.assertFalse(self.atspi.available())

    def test_the_refusal_names_the_bus_rather_than_dogtail(self):
        self.set_a11y_bus(False)
        with self.assertRaises(BackendUnavailable) as caught:
            self.atspi.AtspiBackend()
        message = str(caught.exception)
        self.assertIn("org.a11y.Bus", message)
        self.assertNotIn("pip install", message)


_ACCESSIBILITY_ENV = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "AT_SPI_DISPLAY",
    "AT_SPI_BUS_ADDRESS",
)
"""Everything the accessibility-bus probe reads out of the environment."""


def _environment(**values):
    """`os.environ` with the probe's own names replaced wholesale.

    A test that says which session it is testing cannot drift when the
    machine running it is a different one -- and the two sessions ask
    different questions of different tools: `WAYLAND_DISPLAY` being set is
    the whole of the difference between asking the session bus and reading
    the X11 root window.
    """
    scoped = {
        name: value
        for name, value in os.environ.items()
        if name not in _ACCESSIBILITY_ENV
    }
    scoped.update(values)
    return mock.patch.dict(os.environ, scoped, clear=True)


needs_af_unix = unittest.skipUnless(
    hasattr(socket, "AF_UNIX"), "no AF_UNIX on this platform"
)
"""For the few tests whose subject really is the unix socket layer.

Everything else states reachability with `_connectability` instead of staging
it, so the probe's *logic* is testable on a platform that has no unix sockets
at all -- which is the whole of why those tests are not simply skipped here.
"""


def _connectability(test, live=()):
    """Answer "can this address be connected to" from a set, not from a socket.

    The seam these tests were missing. Most of them are about the probe's
    decision logic -- which of libatspi's three sources gets consulted, what a
    refusal means, what is memoized -- and reachability is only the scaffolding
    that provokes the decision. Expressing "dead" as a real
    `unix:path=/nonexistent/...` handed that question to the host's socket
    stack, so on a machine with no `AF_UNIX` the logic could not be tested at
    all: `_address_connectable` rightly answers None ("cannot check") there,
    the verdict came back True, and seven tests failed on Windows CI for a
    reason that had nothing to do with what any of them assert.

    Stated as a fact instead, the same tests run everywhere and assert the
    same thing. `_live_bus` and `needs_af_unix` stay for the handful whose
    point *is* that a real connect happens.
    """
    live = set(live)

    def answer(address):
        if not address:
            return None
        return address in live

    patcher = mock.patch.object(test.atspi, "_address_connectable", side_effect=answer)
    patcher.start()
    test.addCleanup(patcher.stop)


def _live_bus(test):
    """A unix socket that accepts connections, as an address to connect to.

    Skips on a platform with no `AF_UNIX` -- Windows, where CPython does not
    define it (see `ipc._AF_UNIX`). Only for tests that need a *listening*
    socket; a test that merely needs an address to be reachable should say so
    with `_connectability` and stay portable.
    """
    if not hasattr(socket, "AF_UNIX"):
        test.skipTest("no AF_UNIX on this platform; nothing can listen")
    directory = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    path = os.path.join(directory, "bus")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    test.addCleanup(listener.close)
    listener.bind(path)
    listener.listen(1)
    return f"unix:path={path}"


_DEAD_BUS = "unix:path=/nonexistent/at-spi/bus"
"""An address nothing is listening on, which is what a bus that has gone
leaves behind: the socket file outlives its listener and a connect to it is
refused. That refusal is the state the probe exists to catch."""

_LIVE_BUS = "unix:path=/run/user/1000/at-spi/bus"
"""A plausible address that `_connectability` is told is reachable.

Deliberately never connected to: naming a path that happens to exist on the
machine running the suite is exactly the coupling this pair of constants
exists to remove."""


def _gdbus_answering(address):
    """A `gdbus call` result, in the tuple syntax gdbus prints."""
    return subprocess.CompletedProcess([], 0, f"('{address}',)\n".encode(), b"")


def _xprop_answering(address):
    """An `xprop -root AT_SPI_BUS` result, as xprop prints one."""
    return subprocess.CompletedProcess(
        [], 0, f'AT_SPI_BUS(STRING) = "{address}"\n'.encode(), b""
    )


_XPROP_NOTHING_SET = subprocess.CompletedProcess(
    [], 0, b"AT_SPI_BUS:  no such atom on any window.\n", b""
)
"""What `xprop` prints when nobody ever set the property, exiting 0 to say
it -- a session whose root window has no `AT_SPI_BUS` on it."""

_XPROP_NO_DISPLAY = subprocess.CompletedProcess(
    [], 1, b"", b"xprop:  unable to open display ':99'"
)
"""What it does for a display it cannot open, which is `XOpenDisplay`
returning NULL in libatspi -- also no address from X11."""


class TestTheAccessibilityBusProbe(unittest.TestCase):
    """The probe itself: a subprocess, and what each way it can fail means.

    Two functions, on purpose. `a11y_bus_probe` keeps the third answer --
    "could not ask" -- for `pyguitest debug` to print, and
    `a11y_bus_reachable` folds it into yes for the decision, because
    refusing AT-SPI on a box whose bus may be fine is the worse error.
    """

    def setUp(self):
        from pyguitest.backends import atspi

        self.atspi = atspi
        previous = atspi._A11Y_BUS_ANSWERED
        atspi._A11Y_BUS_ANSWERED = False
        self.addCleanup(setattr, atspi, "_A11Y_BUS_ANSWERED", previous)
        # These are about the session-bus half, so the session they run on
        # has to be one that asks it: `WAYLAND_DISPLAY` set is what makes
        # libatspi skip the X11 root-window property. Pinned rather than
        # inherited, so the answers below do not depend on the machine.
        patcher = _environment(DISPLAY=":0", WAYLAND_DISPLAY="wayland-0")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, **kwargs):
        with (
            mock.patch.object(
                self.atspi.shutil, "which", return_value="/usr/bin/gdbus"
            ),
            mock.patch.object(self.atspi.subprocess, "run", **kwargs) as run,
        ):
            return self.atspi.a11y_bus_probe(), run

    def test_a_successful_call_means_reachable(self):
        answer, run = self._run(
            return_value=subprocess.CompletedProcess([], 0, b"", b"")
        )
        self.assertIs(answer, True)
        self.assertIn("org.a11y.Bus.GetAddress", run.call_args[0][0])

    def test_a_failed_call_means_unreachable(self):
        answer, _ = self._run(
            return_value=subprocess.CompletedProcess([], 1, b"", b"error")
        )
        self.assertIs(answer, False)

    def test_a_timeout_answers_no(self):
        # The two ways of being wrong are not symmetric: a wrong "no" skips
        # a backend, a wrong "yes" core-dumps the caller's process.
        answer, _ = self._run(
            side_effect=subprocess.TimeoutExpired(cmd="gdbus", timeout=5)
        )
        self.assertIs(answer, False)

    def test_gdbus_that_cannot_be_spawned_was_never_asked(self):
        answer, _ = self._run(side_effect=OSError("boom"))
        self.assertIsNone(answer)

    def test_no_gdbus_at_all_answers_none_without_spawning(self):
        with mock.patch.object(self.atspi.shutil, "which", return_value=None):
            self.assertIsNone(self.atspi.a11y_bus_probe())

    def test_an_unasked_question_still_lets_the_backend_be_tried(self):
        # Restores the behaviour this probe replaced rather than disabling
        # AT-SPI on a box whose bus may be perfectly fine.
        with mock.patch.object(self.atspi, "a11y_bus_probe", return_value=None):
            self.assertTrue(self.atspi.a11y_bus_reachable())

    def test_only_a_definite_no_declines(self):
        for answer, expected in ((True, True), (None, True), (False, False)):
            with self.subTest(probe=answer):
                with mock.patch.object(
                    self.atspi, "a11y_bus_probe", return_value=answer
                ):
                    self.assertIs(self.atspi.a11y_bus_reachable(), expected)

    def test_a_no_is_not_memoized(self):
        # Asymmetric on purpose: a process that starts before its desktop
        # is ready would otherwise have AT-SPI permanently unavailable for
        # a reason nothing reports, and the failing probe is immediate.
        with (
            mock.patch.object(
                self.atspi.shutil, "which", return_value="/usr/bin/gdbus"
            ),
            mock.patch.object(self.atspi.subprocess, "run") as run,
        ):
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            self.assertIs(self.atspi.a11y_bus_probe(), False)
            run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            self.assertIs(self.atspi.a11y_bus_probe(), True)
            self.assertEqual(run.call_count, 2)

    def test_the_answer_is_memoized(self):
        answer, run = self._run(
            return_value=subprocess.CompletedProcess([], 0, b"", b"")
        )
        self.assertIs(answer, True)
        self.assertEqual(run.call_count, 1)
        # A composite asks available() once per member build; a probe that
        # spawned a process each time would be paid for repeatedly.
        self.assertIs(self.atspi.a11y_bus_probe(), True)

    def test_an_address_nothing_is_listening_on_answers_no(self):
        # The bug this probe had. at-spi-bus-launcher outlives the bus it
        # launched and goes on answering GetAddress with that bus's address,
        # so "the launcher replied" and "libatspi can connect" are different
        # questions -- and libatspi dies on the second. Measured on a real
        # machine in that state: GetAddress answered, connecting was refused,
        # and `import dogtail.tree` aborted the process with SIGABRT.
        _connectability(self)  # nothing is reachable
        answer, _ = self._run(return_value=_gdbus_answering(_DEAD_BUS))
        self.assertIs(answer, False)

    def test_a_dead_address_is_not_memoized_as_reachable(self):
        _connectability(self)  # nothing is reachable
        with (
            mock.patch.object(
                self.atspi.shutil, "which", return_value="/usr/bin/gdbus"
            ),
            mock.patch.object(self.atspi.subprocess, "run") as run,
        ):
            run.return_value = _gdbus_answering(_DEAD_BUS)
            self.assertIs(self.atspi.a11y_bus_probe(), False)
            self.assertIs(self.atspi.a11y_bus_probe(), False)

    def test_an_address_that_accepts_a_connection_answers_yes(self):
        # A real listening socket rather than a patched helper: the thing
        # being asserted is that a connect actually happens.
        address = _live_bus(self)
        answer, _ = self._run(
            return_value=subprocess.CompletedProcess(
                [], 0, f"('{address}',)\n".encode(), b""
            )
        )
        self.assertIs(answer, True)

    def test_an_address_this_cannot_check_is_not_a_no(self):
        # "Could not ask" must not become "no" here any more than anywhere
        # else in this probe: a tcp address is one this has no cheap way to
        # test, and refusing AT-SPI over it would be the worse error.
        answer, _ = self._run(
            return_value=subprocess.CompletedProcess(
                [], 0, b"('tcp:host=localhost,port=12345',)\n", b""
            )
        )
        self.assertIs(answer, True)

    def test_the_address_is_parsed_out_of_gdbus_tuple_syntax(self):
        self.assertEqual(
            self.atspi._address_from("('unix:path=/run/user/1000/at-spi/bus',)\n"),
            "unix:path=/run/user/1000/at-spi/bus",
        )
        self.assertEqual(
            self.atspi._address_from(b"('unix:path=/tmp/bus',)\n"),
            "unix:path=/tmp/bus",
        )
        for unparseable in (None, "", b"", "no quotes here"):
            with self.subTest(reply=unparseable):
                self.assertIsNone(self.atspi._address_from(unparseable))

    @needs_af_unix
    def test_a_guid_suffix_does_not_hide_the_socket_path(self):
        # The form a real daemon hands out. Unpatched on purpose: this one is
        # about `_address_connectable` itself picking the path out of the
        # address, so it needs the real socket layer to answer -- and where
        # there is none, the honest answer is None ("cannot check"), not
        # False, which is why this skips rather than asserting.
        self.assertIs(
            self.atspi._address_connectable("unix:path=/nonexistent/bus,guid=abc123"),
            False,
        )

    @needs_af_unix
    def test_a_dead_first_alternative_does_not_condemn_the_list(self):
        # A D-Bus address is semicolon-separated alternatives and libdbus
        # walks them until one connects. Judging the list by its first entry
        # reported a reachable bus as unavailable and refused AT-SPI over a
        # bus that works.
        live = _live_bus(self)
        self.assertIs(
            self.atspi._address_connectable(f"unix:path=/nonexistent/bus;{live}"),
            True,
        )

    @needs_af_unix
    def test_a_list_with_nothing_alive_is_still_a_no(self):
        self.assertIs(
            self.atspi._address_connectable(
                "unix:path=/nonexistent/bus;unix:path=/also/nonexistent"
            ),
            False,
        )

    def test_a_platform_without_unix_sockets_cannot_answer(self):
        """Windows defines no `socket.AF_UNIX`, so a unix address is unaskable.

        "Could not ask" has to stay the None the caller reads as "let libatspi
        decide" rather than a False that would refuse AT-SPI on a machine
        whose bus may well be there. Staged on the backend's own family
        rather than by deleting `socket.AF_UNIX`, so this covers the platform
        Windows compiles to and runs on every platform.
        """
        self.addCleanup(setattr, self.atspi, "_AF_UNIX", self.atspi._AF_UNIX)
        self.atspi._AF_UNIX = None
        self.assertIs(
            self.atspi._address_connectable("unix:path=/run/user/1000/at-spi/bus"),
            None,
        )


def _against_canned_tools(atspi, fn, env, replies):
    """Run `fn()` under `env` against canned replies, one per tool it may spawn.

    `which` reports exactly the tools given a reply, so leaving one out is
    how a test says a tool is not installed; `run` refuses anything nothing
    was arranged for, so a tool the function should not have asked fails
    the test rather than getting a Mock. Returns `fn`'s answer and the
    commands actually run.
    """
    commands = []

    def fake_run(command, **_kwargs):
        commands.append(command)
        for tool, reply in replies.items():
            if os.path.basename(command[0]) == tool:
                # An exception is a reply too: subprocess.run raises for a
                # timeout rather than returning one, and how each half of
                # the probe treats that is its own rule worth testing.
                if isinstance(reply, BaseException):
                    raise reply
                return reply
        raise AssertionError(f"nothing arranged for {command}")

    def fake_which(tool):
        return f"/usr/bin/{tool}" if tool in replies else None

    with (
        _environment(**env),
        mock.patch.object(atspi.shutil, "which", side_effect=fake_which),
        mock.patch.object(atspi.subprocess, "run", side_effect=fake_run),
    ):
        return fn(), commands


class TestTheAddressLibatspiWouldConnectTo(unittest.TestCase):
    """Which of libatspi's three sources the probe asks, and in what order.

    `atspi_get_a11y_bus` reads `$AT_SPI_BUS_ADDRESS`, then the `AT_SPI_BUS`
    property on the root window of the display when `WAYLAND_DISPLAY` is
    unset, then `org.a11y.Bus.GetAddress` on the session bus, stopping at
    the first that yields an address. A probe that asks a source libatspi
    stops before is answering about a bus it never touches -- measured on
    this machine on 2026-09-22, and how the abort got through.

    Every test here asserts *which source was consulted*; whether an address
    answers is only what provokes the probe to move on. So reachability is
    stated once in setUp rather than staged with real sockets -- which keeps
    these runnable on a platform that has no unix sockets, and stops them
    depending on whether `_LIVE_BUS`'s path happens to exist on the machine
    running the suite.
    """

    def setUp(self):
        from pyguitest.backends import atspi

        self.atspi = atspi
        previous = atspi._A11Y_BUS_ANSWERED
        atspi._A11Y_BUS_ANSWERED = False
        self.addCleanup(setattr, atspi, "_A11Y_BUS_ANSWERED", previous)
        _connectability(self, live={_LIVE_BUS})

    def _probe(self, env, **replies):
        """Run the probe against canned replies; see `_against_canned_tools`."""
        return _against_canned_tools(
            self.atspi, self.atspi.a11y_bus_probe, env, replies
        )

    def _asked(self, commands):
        """The tools a probe run consulted, by name."""
        return [os.path.basename(command[0]) for command in commands]

    def _display(self, command):
        """The display an `xprop` command was pointed at."""
        return command[command.index("-display") + 1]

    def test_a_wayland_session_never_reads_the_property(self):
        # XWayland on this desktop: both names set, so libatspi goes
        # straight to the session bus and whatever is on the root window is
        # not consulted -- the case that answered correctly before the fix.
        answer, commands = self._probe(
            {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
            gdbus=_gdbus_answering(_LIVE_BUS),
            xprop=_xprop_answering(_DEAD_BUS),  # arranged for, never asked
        )
        self.assertIs(answer, True)
        self.assertEqual(self._asked(commands), ["gdbus"])

    def test_a_dead_property_is_the_answer_libatspi_dies_on(self):
        # The recording's environment, `scoped_environment` having stripped
        # WAYLAND_DISPLAY: libatspi never asks the session bus here, so an
        # answer from one -- this test's live bus included -- is not the
        # bus it would connect to.
        answer, commands = self._probe(
            {"DISPLAY": ":0"},
            xprop=_xprop_answering(_DEAD_BUS),
            gdbus=_gdbus_answering(_LIVE_BUS),
        )
        self.assertIs(answer, False)
        self.assertEqual(self._asked(commands), ["xprop"])

    def test_a_live_property_is_reachable_without_the_session_bus(self):
        answer, commands = self._probe(
            {"DISPLAY": ":0"}, xprop=_xprop_answering(_LIVE_BUS)
        )
        self.assertIs(answer, True)
        self.assertEqual(self._asked(commands), ["xprop"])

    def test_the_display_is_read_the_way_libatspi_reads_it(self):
        # `spi_display_name` strips the screen suffix: the property lives
        # on the root window of the display, not of the screen.
        _, commands = self._probe(
            {"DISPLAY": ":0.1"}, xprop=_xprop_answering(_DEAD_BUS)
        )
        self.assertEqual(self._display(commands[0]), ":0")

    def test_at_spi_display_wins_over_display(self):
        _, commands = self._probe(
            {"DISPLAY": ":0", "AT_SPI_DISPLAY": ":7"},
            xprop=_xprop_answering(_DEAD_BUS),
        )
        self.assertEqual(self._display(commands[0]), ":7")

    def test_at_spi_display_alone_still_reads_the_property(self):
        # AT_SPI_DISPLAY set and DISPLAY unset. libatspi gates the X11
        # source on WAYLAND_DISPLAY alone and takes its display from
        # `spi_display_name`, which prefers AT_SPI_DISPLAY -- so it reads
        # the property here. Gating this probe on DISPLAY instead made it
        # skip the property, answer from the session bus, and call a bus
        # reachable while libatspi connected to the stale one and aborted:
        # the precise failure the probe exists to prevent, so it is asserted
        # by which tool gets asked rather than only by the verdict.
        answer, commands = self._probe(
            {"AT_SPI_DISPLAY": ":7"},
            xprop=_xprop_answering(_DEAD_BUS),
            gdbus=_gdbus_answering(_LIVE_BUS),
        )
        self.assertEqual(self._asked(commands), ["xprop"])
        self.assertEqual(self._display(commands[0]), ":7")
        self.assertIs(answer, False)

    def test_an_xprop_that_times_out_answers_no_rather_than_asking_elsewhere(self):
        # A slow X server is not an absent property: libatspi will still read
        # the address off that root window. Falling through to the session bus
        # would answer True about a bus it is never going to touch -- and
        # memoize it -- which is the failure this probe exists to prevent. The
        # session-bus half already answers a timeout with no; this is the
        # matching rule for the X11 half.
        answer, commands = self._probe(
            {"DISPLAY": ":0"},
            xprop=subprocess.TimeoutExpired("xprop", 5),
            gdbus=_gdbus_answering(_LIVE_BUS),  # arranged for, must not be asked
        )
        self.assertIs(answer, False)
        self.assertEqual(self._asked(commands), ["xprop"])

    def test_no_display_at_all_falls_through_to_the_session_bus(self):
        # The other half of that gate: with neither name set there is no
        # root window to read, so the property is skipped the way libatspi
        # skips it when XOpenDisplay fails, and the session bus answers.
        answer, commands = self._probe({}, gdbus=_gdbus_answering(_LIVE_BUS))
        self.assertEqual(self._asked(commands), ["gdbus"])
        self.assertIs(answer, True)

    def test_an_environment_address_ends_the_search(self):
        # libatspi's first source, taken as given: DISPLAY set and
        # WAYLAND_DISPLAY unset both ways, because neither is reached. The
        # address is still *checked*, by connecting -- that is the step
        # libatspi aborts on, whichever source named the address.
        answer, commands = self._probe(
            {"DISPLAY": ":0", "AT_SPI_BUS_ADDRESS": _DEAD_BUS},
            xprop=_xprop_answering(_LIVE_BUS),
            gdbus=_gdbus_answering(_LIVE_BUS),
        )
        self.assertIs(answer, False)
        self.assertEqual(commands, [])

    def test_an_empty_environment_address_is_not_an_address(self):
        # `address_env != NULL && *address_env != 0` in libatspi, which is
        # this: an empty name falls through to X11 rather than being
        # connected to.
        answer, commands = self._probe(
            {"DISPLAY": ":0", "AT_SPI_BUS_ADDRESS": ""},
            xprop=_xprop_answering(_LIVE_BUS),
        )
        self.assertIs(answer, True)
        self.assertEqual(self._asked(commands), ["xprop"])

    def test_a_property_nobody_set_sends_libatspi_on_to_the_session_bus(self):
        answer, commands = self._probe(
            {"DISPLAY": ":0"},
            xprop=_XPROP_NOTHING_SET,
            gdbus=_gdbus_answering(_DEAD_BUS),
        )
        self.assertIs(answer, False)
        self.assertEqual(self._asked(commands), ["xprop", "gdbus"])

    def test_a_display_that_cannot_be_opened_does_the_same(self):
        answer, commands = self._probe(
            {"DISPLAY": ":99"},
            xprop=_XPROP_NO_DISPLAY,
            gdbus=_gdbus_answering(_DEAD_BUS),
        )
        self.assertIs(answer, False)
        self.assertEqual(self._asked(commands), ["xprop", "gdbus"])

    def test_no_xprop_leaves_the_session_bus_to_answer(self):
        # An X11 session without x11-utils still has a bus, so that half is
        # asked -- and either answer has to be the bus's own, rather than a
        # no because a tool is missing.
        dead, commands = self._probe(
            {"DISPLAY": ":0"}, gdbus=_gdbus_answering(_DEAD_BUS)
        )
        self.assertIs(dead, False)
        self.assertEqual(self._asked(commands), ["gdbus"])
        live, commands = self._probe(
            {"DISPLAY": ":0"}, gdbus=_gdbus_answering(_LIVE_BUS)
        )
        self.assertIs(live, True)
        self.assertEqual(self._asked(commands), ["gdbus"])

    def test_no_tools_at_all_was_never_asked(self):
        # Neither installed, on a session that invokes both: still the
        # third answer, which `a11y_bus_reachable` reads as "try AT-SPI
        # anyway" rather than as a no.
        answer, commands = self._probe({"DISPLAY": ":0"})
        self.assertIsNone(answer)
        self.assertEqual(commands, [])


class TestTheAddressTheDispatcherDials(unittest.TestCase):
    """`_a11y_bus_address` walks the same sources, for a string to dial.

    It is not the probe -- it answers an address or None, never a verdict --
    but it shares the probe's one rule about a timed-out `xprop`: the
    property was not *absent*, libatspi connected to whatever it names, and
    the session bus might name a different bus. A node's unique name and
    object path are only meaningful on the bus its application is on, so
    the asynchronous route must dial that bus or none.
    """

    def setUp(self):
        from pyguitest.backends import atspi

        self.atspi = atspi

    def _address(self, env, **replies):
        return _against_canned_tools(
            self.atspi, self.atspi._a11y_bus_address, env, replies
        )

    def _asked(self, commands):
        return [os.path.basename(command[0]) for command in commands]

    def test_the_environment_address_comes_first(self):
        address, commands = self._address(
            {"DISPLAY": ":0", "AT_SPI_BUS_ADDRESS": _LIVE_BUS},
            xprop=_xprop_answering(_DEAD_BUS),
        )
        self.assertEqual(address, _LIVE_BUS)
        self.assertEqual(commands, [])

    def test_the_x11_property_is_read_where_libatspi_reads_it(self):
        address, commands = self._address(
            {"DISPLAY": ":0"},
            xprop=_xprop_answering(_LIVE_BUS),
            gdbus=_gdbus_answering(_DEAD_BUS),  # arranged for, must not be asked
        )
        self.assertEqual(address, _LIVE_BUS)
        self.assertEqual(self._asked(commands), ["xprop"])

    def test_a_property_nobody_set_goes_on_to_the_session_bus(self):
        address, commands = self._address(
            {"DISPLAY": ":0"},
            xprop=_XPROP_NOTHING_SET,
            gdbus=_gdbus_answering(_LIVE_BUS),
        )
        self.assertEqual(address, _LIVE_BUS)
        self.assertEqual(self._asked(commands), ["xprop", "gdbus"])

    def test_a_property_that_could_not_be_read_dials_nothing(self):
        # The rule this class exists for. A timed-out xprop is not an absent
        # property; falling through to GetAddress could dial a bus other
        # than the one libatspi is on, and dispatch the node's bus-local
        # name there. None keeps the action on libatspi's own connection.
        address, commands = self._address(
            {"DISPLAY": ":0"},
            xprop=subprocess.TimeoutExpired("xprop", 5),
            gdbus=_gdbus_answering(_LIVE_BUS),  # arranged for, must not be asked
        )
        self.assertIsNone(address)
        self.assertEqual(self._asked(commands), ["xprop"])


class TestWaylandCoordinateHonesty(AtspiTestCase):
    def test_geometry_declared_under_x11(self):
        gui = self.backend(SessionType.X11)
        self.assertIn(Capability.WINDOW_GEOMETRY, gui.capabilities)

    def test_geometry_withheld_under_pure_wayland(self):
        # A Wayland client is never told its position on screen, so the extents
        # it reports through AT-SPI cannot be trusted as screen coordinates.
        gui = self.backend(SessionType.WAYLAND)
        self.assertNotIn(Capability.WINDOW_GEOMETRY, gui.capabilities)

    def test_geometry_call_explains_the_refusal(self):
        gui = self.backend(SessionType.WAYLAND)
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.geometry(gui.windows()[0])
        self.assertIn("where it is on screen", str(ctx.exception))

    def test_geometry_returns_extents_under_x11(self):
        gui = self.backend(SessionType.X11)
        self.assertEqual(gui.geometry(gui.windows()[0]), (0, 0, 800, 600))

    def test_missing_ponytail_daemon_raises_typed_not_a_bare_runtime_error(self):
        # Live regression: dogtail's Component.get_size/get_position route
        # through its own gnome-ponytail-daemon on GNOME, even under X11/
        # XWayland where pyguitest already trusts the coordinates -- the
        # daemon being absent is a missing system dependency, not a Wayland
        # honesty problem, and must not leak dogtail's bare RuntimeError.
        gui = self.backend(SessionType.X11)
        window = gui.windows()[0]
        window.handle = _RaisingSize(
            self.frame.position,
            RuntimeError(
                "Error in ponytail initiation might be caused by several reasons"
            ),
        )
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.geometry(window)
        self.assertIn("gnome-ponytail-daemon", str(ctx.exception))

    def test_a_failed_reader_withdraws_the_capability_rather_than_keeping_it(self):
        # The declaration rests on `_screen_coords_trustworthy`, which is the
        # X11-versus-Wayland question and says nothing about whether
        # dogtail's reader runs. A composite routes on the declaration, so
        # while it stood this backend kept winning WINDOW_GEOMETRY (priority
        # 90) from an `x11` sibling (40) that could actually answer -- found
        # on a private Xvfb inside a GNOME session, where ponytail is
        # reached and has nothing to talk to. It cannot be probed before the
        # first call, so the first failure is the probe.
        gui = self.backend(SessionType.X11)
        window = gui.windows()[0]
        self.assertIn(Capability.WINDOW_GEOMETRY, gui.capabilities)
        window.handle = _RaisingSize(
            self.frame.position,
            RuntimeError("Error in ponytail initiation"),
        )
        with self.assertRaises(CapabilityUnsupported):
            gui.geometry(window)
        self.assertNotIn(Capability.WINDOW_GEOMETRY, gui.capabilities)

    def test_a_window_that_closed_does_not_withdraw_the_capability(self):
        """A stale handle is not a broken reader, and the latch has no reset.

        The `except` around the extents read covers every exception, a
        window that closed between the listing and the read included. One
        such handle must not take WINDOW_GEOMETRY down for the session --
        which is what it did until the latch asked whether the node was
        still answering at all.
        """
        gui = self.backend(SessionType.X11)
        window = gui.windows()[0]
        window.handle = _GoneNode(RuntimeError("node is defunct"))
        with self.assertRaises(CapabilityUnsupported):
            gui.geometry(window)
        self.assertIn(Capability.WINDOW_GEOMETRY, gui.capabilities)

    def test_a_working_reader_leaves_the_capability_declared(self):
        # The other direction, so the withdrawal cannot be mistaken for
        # "atspi never offers window geometry": a session whose reader works
        # keeps it, which is every X11 desktop with no ponytail in the way.
        gui = self.backend(SessionType.X11)
        self.assertEqual(gui.geometry(gui.windows()[0]), (0, 0, 800, 600))
        self.assertIn(Capability.WINDOW_GEOMETRY, gui.capabilities)

    def test_a_different_ponytail_failure_mode_is_also_wrapped(self):
        # Second live regression, on the same machine: once the daemon was
        # installed, get_size() failed a completely different way --
        # dbus.exceptions.DBusException("GetWindows is not allowed"), not a
        # RuntimeError at all. There is no closed list of ponytail's failure
        # types to match against, so geometry() must wrap *any* exception
        # from this pair of calls, not just RuntimeError -- while still
        # keeping the original message visible for diagnosis.
        class DBusLikeError(Exception):
            pass

        gui = self.backend(SessionType.X11)
        window = gui.windows()[0]
        window.handle = _RaisingSize(
            self.frame.position,
            DBusLikeError(
                "org.freedesktop.DBus.Error.AccessDenied: GetWindows is not allowed"
            ),
        )
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.geometry(window)
        self.assertIn("GetWindows is not allowed", str(ctx.exception))


class TestWindows(AtspiTestCase):
    def test_only_frames_count_as_windows(self):
        # The application also owns a tool bar; it is not a window.
        gui = self.backend()
        windows = gui.windows()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].title, "Document - Editor")
        self.assertEqual(windows[0].app_id, "gedit")

    def test_a_message_box_and_a_file_dialog_are_windows(self):
        # Measured live on seven desktops: GTK3's GtkMessageDialog and Qt's
        # QMessageBox publish `alert`, GtkFileChooserDialog (and so Qt's
        # QFileDialog on a GTK platform theme) `file chooser` -- neither
        # `dialog`. Before the two were in WINDOW_ROLES, windows() left
        # them out and a driver waiting for a Save dialog to appear never
        # saw it.
        app = self.frame.parent
        for role, title in (("alert", "Unsaved changes"), ("file chooser", "Save")):
            toplevel = FakeNode(title, role, [], (0, 0), (400, 300))
            toplevel.parent = app
            app.children.append(toplevel)
        gui = self.backend()
        self.assertEqual(
            [w.title for w in gui.windows()],
            ["Document - Editor", "Unsaved changes", "Save"],
        )

    def test_a_toplevel_published_as_filler_is_a_window(self):
        # GTK 4.22.1 (Fedora 44) gives Gtk.Window the role of a layout box, so
        # windows() left every GTK 4 application there out of the list.
        self.frame.roleName = "filler"
        gui = self.backend()
        self.assertEqual([w.title for w in gui.windows()], ["Document - Editor"])

    def test_a_window_carries_its_process_id(self):
        # Confirmed live (Debian 13, GNOME Wayland, no gnomeshell extension
        # installed): windows() built every Window with pid=None, the
        # base.Window default, because the constructor call here never
        # passed one. A driver matching find_windows(title=...) against a
        # known pid got None back every time and silently matched nothing
        # -- not because the window was not found, but because nothing
        # had ever read its pid off the frame node in the first place.
        self.frame._pid = 4343
        gui = self.backend()
        self.assertEqual(gui.windows()[0].pid, 4343)

    def test_window_list_works_where_no_wayland_protocol_does(self):
        # The practical reason this backend leads on GNOME: the accessibility
        # bus knows the frames even though Mutter exposes no foreign-toplevel.
        gui = self.backend(SessionType.WAYLAND)
        self.assertIn(Capability.WINDOW_LIST, gui.capabilities)
        self.assertEqual(len(gui.windows()), 1)

    def test_activate_grabs_focus(self):
        gui = self.backend()
        gui.activate_window(gui.windows()[0])
        self.assertTrue(self.frame.focused)

    def test_a_grab_that_does_not_activate_refuses_instead_of_passing(self):
        """The measured desktops: grabFocus returns, nothing becomes active.

        Debian 13 GNOME/Mutter and GhostBSD MATE/X11 both answered this way
        -- the call raised nothing and the active window did not move -- so
        the silent success was the bug. A frame is not a focusable widget
        and AT-SPI has no window-manager authority to raise one with.
        """
        gui = self.backend()
        self.frame.activates_on_grab = False
        with self.assertRaises(PyGUITestError) as raised:
            gui.activate_window(gui.windows()[0])
        self.assertIn("did not become active", str(raised.exception))
        # A plain PyGUITestError and NOT CapabilityUnsupported, because
        # `Session.focus_window` reads that type as "asking is impossible"
        # and abandons its remaining attempts, while it retries anything
        # else -- which is right for a request that may have been dropped.
        self.assertNotIsInstance(raised.exception, CapabilityUnsupported)
        # ...and it was really asked, rather than refused up front.
        self.assertTrue(self.frame.focused)

    def test_a_grab_that_does_not_activate_withdraws_on_an_independent_miss(self):
        # So a composite re-routes to a member that can carry it out, which
        # in the fleet's matrix is the compositor backend or x11. The
        # second *independent* miss and not the first: a slow manager, or
        # focus-stealing prevention refusing once, must not take the
        # capability down for the session off a single one-second read.
        # Independent means the same window after the retry burst has gone
        # quiet (forced here by zeroing the burst) or another window --
        # see the burst test below for the same-window retries that must
        # NOT count.
        from pyguitest.backends import atspi

        gui = self.backend()
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)
        self.frame.activates_on_grab = False
        with self.assertRaises(PyGUITestError) as first:
            gui.activate_window(gui.windows()[0])
        self.assertIn("independent attempt", str(first.exception))
        self.assertNotIsInstance(first.exception, CapabilityUnsupported)
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)
        with mock.patch.object(atspi, "_ACTIVATION_BURST", 0.0):
            with self.assertRaises(CapabilityUnsupported):
                gui.activate_window(gui.windows()[0])
        self.assertNotIn(Capability.WINDOW_ACTIVATE, gui.capabilities)

    def test_same_window_retries_inside_the_burst_never_withdraw(self):
        # `Session.focus_window` re-asks the same window up to five times,
        # ~1.1s apart, inside a single call -- deliberately, to out-wait a
        # manager that grants focus late. Each retry used to consume one of
        # the grace's two strikes, so one transiently refused window
        # (focus-stealing prevention while another window held a grab)
        # burned both ~2.2s into one call and withdrew WINDOW_ACTIVATE for
        # the whole session, with no reset.
        from pyguitest.backends import atspi

        gui = self.backend()
        self.frame.activates_on_grab = False
        window = gui.windows()[0]
        with mock.patch.object(atspi, "_ACTIVATION_SETTLE", 0.0):
            for _ in range(4):
                with self.assertRaises(PyGUITestError) as raised:
                    gui.activate_window(window)
                self.assertNotIsInstance(raised.exception, CapabilityUnsupported)
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)

    def test_a_verified_activation_resets_the_miss_on_record(self):
        # A success between misses proves the mechanism works, so the miss
        # on record described a window that refused, not a broken lever --
        # the grace starts over rather than carrying the old strike.

        gui = self.backend()
        window = gui.windows()[0]
        self.frame.activates_on_grab = False
        with self.assertRaises(PyGUITestError):
            gui.activate_window(window)
        self.frame.activates_on_grab = True
        gui.activate_window(window)  # verifies, and clears the record
        self.assertIsNone(gui._activation_first_miss)
        self.frame.activates_on_grab = False
        self.frame.state_set = []
        gui.activate_window(window)
        # Verified once, the read-back is skipped from then on -- so no
        # new miss can even be recorded; the capability stands.
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)

    def test_an_already_active_target_does_not_verify_the_mechanism(self):
        """A request that establishes no transition is not evidence.

        If the first target is already active, a grabFocus that does
        nothing passes the read-back exactly as a working one would -- and
        latching `_activation_verified` off that would stop every later
        activation being checked at all. So the active window is read
        *before* the request, and an already-active target succeeds without
        marking the mechanism verified.
        """
        gui = self.backend()
        self.frame.activates_on_grab = False
        self.frame.state_set = ["ACTIVE"]
        window = gui.windows()[0]
        gui.activate_window(window)  # already active: succeeds, proves nothing
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)
        # The next request, for a window that is *not* already active, is
        # still checked -- which is the whole point.
        self.frame.state_set = []
        with self.assertRaises(PyGUITestError):
            gui.activate_window(window)

    def test_a_timed_out_read_back_leaves_the_verification_pending(self):
        # A reader that stopped answering is not evidence that activation
        # works, and latching verified would skip the check for the rest of
        # the session even after it recovers.
        gui = self.backend()
        # The *post*-request read is the one under test: the pre-request read
        # answers normally (nothing is active), so the request does establish
        # a transition and the read-back is the thing that then hangs.
        calls = []

        def answer_then_hang(_self):
            calls.append(1)
            if len(calls) == 1:
                # Nothing is active, so the request does establish a
                # transition and the read-back below means something.
                return None  # noqa: RET501 - explicit: "no active window"
            raise BackendCallTimeout("active_window", 1.0)

        with mock.patch.object(type(gui), "active_window", answer_then_hang):
            with self.assertRaises(BackendCallTimeout):
                gui.activate_window(gui.windows()[0])
        self.assertFalse(gui._activation_verified)
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)

    def test_an_unknown_pre_request_state_leaves_verification_pending(self):
        """An unknown pre-state is not folded in with "was inactive".

        A target that *is* already active whose pre-request read timed out
        would, read as inactive, look like a transition -- and a recovered
        read-back would then latch the mechanism as verified on a grabFocus
        that changed nothing. So an unknown pre-state does the request and
        verifies nothing.
        """
        gui = self.backend()
        self.frame.activates_on_grab = False

        def hang_then_answer(_self):
            raise BackendCallTimeout("active_window", 1.0)

        with mock.patch.object(type(gui), "active_window", hang_then_answer):
            gui.activate_window(gui.windows()[0])  # no raise: nothing is known
        self.assertTrue(self.frame.focused)  # ...but it really was asked
        self.assertFalse(gui._activation_verified)
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)

    def test_a_same_titled_window_does_not_pass_the_activation_check(self):
        # Identity first: comparing titles alone marks the check verified
        # for an activation that moved focus to the other window of the
        # pair, which is the false pass this exists to prevent.
        gui = self.backend()
        self.frame.activates_on_grab = False
        # A second frame with the identical title, already active -- the
        # shape that makes a title comparison pass for the wrong window.
        app = self.frame.parent
        twin = FakeNode(self.frame.name, "frame", [], (0, 0), (400, 300))
        twin.state_set = ["ACTIVE"]
        twin.parent = app
        app.children.append(twin)
        with self.assertRaises(PyGUITestError):
            gui.activate_window(gui.windows()[0])

    def test_a_working_grab_is_verified_once_and_not_again(self):
        # The cost is one read per session, not one per activation: a
        # desktop where this works should not pay for the measurement that
        # found the desktops where it does not.
        gui = self.backend()
        reads = []
        original = type(gui).active_window

        def counting(self_):
            reads.append(1)
            return original(self_)

        with mock.patch.object(type(gui), "active_window", counting):
            for _ in range(3):
                gui.activate_window(gui.windows()[0])
        # Two reads on the first activation -- one before the request, to
        # see whether it establishes a transition at all, and one after to
        # witness it -- then none, because the mechanism is verified.
        self.assertEqual(len(reads), 2)
        self.assertIn(Capability.WINDOW_ACTIVATE, gui.capabilities)

    def test_is_window_viewable_reads_the_showing_state(self):
        gui = self.backend()
        window = gui.windows()[0]
        self.assertTrue(gui.is_window_viewable(window))
        self.frame.showing = False
        self.assertFalse(gui.is_window_viewable(window))

    def test_a_window_that_has_closed_is_window_not_found(self):
        gui = self.backend()
        window = gui.windows()[0]
        closed = types.SimpleNamespace()  # answers nothing, as a dead node does
        window = Window(handle=closed, backend=gui, title="Gone")
        with self.assertRaises(WindowNotFound):
            gui.is_window_viewable(window)
        with self.assertRaises(WindowNotFound):
            gui.activate_window(window)

    def test_an_application_that_exited_is_skipped_not_fatal(self):
        # Mirrors element_at's own _DeadApplication test: an app closing
        # between the application list and reading its children is
        # ordinary, and every window this call is still able to answer
        # about is still answerable.
        gui = self.backend()
        gui._tree.root.children.insert(0, _DeadApplication())
        windows = gui.windows()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].app_id, "gedit")


class _HangingNameNode(FakeNode):
    """A frame whose `name` read never returns.

    The `.name` half of the live-confirmed GhostBSD hang `_run_bounded`
    exists for, one level up from `find_elements`'s `findChildren` (see
    `_HangingFindChildrenNode`): construction still works (only the getter
    hangs, and `__init__` only ever *sets* the name), so `windows()` reaches
    the read and must bound it.
    """

    @property
    def name(self):
        import time

        time.sleep(999)
        return ""  # pragma: no cover - never reached within the test timeout

    @name.setter
    def name(self, value):
        self._name = value


class _HangingRoleNode(FakeNode):
    """A frame whose `roleName` read never returns -- the role half."""

    @property
    def roleName(self):
        import time

        time.sleep(999)
        return ""  # pragma: no cover - never reached within the test timeout

    @roleName.setter
    def roleName(self, value):
        self._rolename = value


class _RaisingNameNode(FakeNode):
    """A frame whose `name` read fails outright (RuntimeError, not a hang).

    A frame dying mid-enumeration: `windows()` degrades it to an empty title
    rather than crashing, the same way the app-children read degrades a dead
    application.
    """

    @property
    def name(self):
        raise RuntimeError("name read failed")

    @name.setter
    def name(self, value):
        self._name = value


class _GoneRoleNode(FakeNode):
    """A node whose application died between the find and this read.

    What libatspi hands back then is a GLib.GError whose message carries
    GDBus's dead-peer wording -- the exact text measured live on Linux
    Mint when the Qt fixture died mid-walk. A plain Exception stands in
    for the GError: the translation matches on the message on purpose
    (see `_GONE_SIGNATURES`), so the test must not depend on gi either.
    """

    @property
    def roleName(self):
        raise Exception(  # the raw, untyped shape GLib hands back
            "atspi_error: Message recipient disconnected from message bus "
            "without replying (1)"
        )

    @roleName.setter
    def roleName(self, value):
        self._role_name = value


class _DefunctNameNode(FakeNode):
    """The libatspi flavor: a defunct accessible's read fails typed too."""

    @property
    def name(self):
        raise Exception(  # the raw, untyped shape GLib hands back
            "atspi_error: The application no longer exists"
        )

    @name.setter
    def name(self, value):
        self._name = value


class TestADeadApplicationRaisesTyped(AtspiTestCase):
    """An application leaving the bus mid-read surfaces as ElementGone.

    Measured live (Linux Mint, Qt fixture under host load): the raw
    GLib.GError escaped through `Element.role` untyped, so the caller
    could not tell a crashed application from a bug in its own harness
    without parsing D-Bus error text. Every simple property funnels
    through `_node_attr`, so the two flavors -- GDBus's disconnect and
    libatspi's defunct wording -- cover the surface.
    """

    def test_a_disconnected_peer_types_the_role_read(self):
        node = _GoneRoleNode("x", "push button")
        with self.assertRaises(ElementGone) as ctx:
            self.atspi.Element(node).role
        self.assertIn("left the accessibility bus", str(ctx.exception))
        self.assertIn("Message recipient disconnected", str(ctx.exception))

    def test_a_defunct_application_types_the_name_read(self):
        node = _DefunctNameNode("x", "push button")
        with self.assertRaises(ElementGone):
            self.atspi.Element(node).name

    def test_element_gone_is_a_pyguitest_error(self):
        # A harness already catching PyGUITestError keeps catching this.
        self.assertTrue(issubclass(ElementGone, PyGUITestError))

    def test_a_hung_application_types_the_read_without_the_abort_signal(self):
        # Not BackendCallTimeout: the walks abort on that one, and libatspi
        # gives up soon enough that a busy application can cause this.
        for text in (
            "atspi_error: timeout from dbind (1)",
            "atspi_error: The process appears to be hung. (1)",
        ):
            with self.subTest(text=text):
                node = FakeNode(name="Go", role="push button")
                with (
                    mock.patch.object(
                        self.atspi, "_run_bounded", side_effect=Exception(text)
                    ),
                    self.assertRaises(PyGUITestError) as ctx,
                ):
                    self.atspi.Element(node).role
                self.assertNotIsInstance(
                    ctx.exception, (ElementGone, pyguitest.BackendCallTimeout)
                )
                self.assertIn(text, str(ctx.exception))

    def test_a_hung_application_types_the_other_element_calls(self):
        for method, call in (
            ("set_text_contents", lambda element: element.set_text("x")),
            ("select", lambda element: element.select()),
        ):
            with self.subTest(method=method):
                node = FakeNode(name="Go", role="text")
                setattr(
                    node,
                    method,
                    mock.Mock(side_effect=Exception("timeout from dbind (1)")),
                )
                with self.assertRaises(PyGUITestError) as ctx:
                    call(self.atspi.Element(node))
                self.assertIn("did not answer", str(ctx.exception))

    def test_a_hung_application_types_the_action_route(self):
        node = FakeNode(name="Go", role="push button", actions={"Press": {}})
        node.doActionNamed = mock.Mock(
            side_effect=Exception("atspi_error: timeout from dbind (1)")
        )
        with self.assertRaises(PyGUITestError) as ctx:
            self.atspi.Element(node).click()
        self.assertIn("DoAction", str(ctx.exception))

    def test_an_unrelated_read_failure_still_passes_through_raw(self):
        # Only the dead-peer shapes are translated; anything else out of a
        # property read is a real error and must keep its type.
        node = _RaisingNameNode("x", "frame")
        with self.assertRaises(RuntimeError):
            self.atspi.Element(node).name

    def test_a_dead_peer_types_the_action_route(self):
        # The named-action route re-raised the raw GError too when the
        # liveness read said nobody was answering.
        node = FakeNode(name="Go", role="push button", actions={"Press": {}})

        def dead(_name):
            raise Exception(  # the raw, untyped shape GLib hands back
                "Message recipient disconnected from message bus without replying (1)"
            )

        node.doActionNamed = dead
        element = self.atspi.Element(node)
        with (
            mock.patch.object(
                self.atspi.Element, "_application_answers", return_value=False
            ),
            self.assertRaises(ElementGone) as ctx,
        ):
            element.click()
        self.assertIn("DoAction", str(ctx.exception))


class TestWindowsBoundedReads(AtspiTestCase):
    """windows()'s per-frame `roleName`/`name`/`app.name` reads are bounded.

    They are the same shape of AT-SPI round trip as every `Element` property
    and `_frame_pid`, and were the one set this method left unbounded: a hang
    in any of them wedged windows() -- and `active_window`, `find_windows`,
    `wait_for_window`, `is_window_open`, `refresh_window`, which all funnel
    through it -- with no timeout and no recovery. See atspi.py `windows()`
    and `_run_bounded`.
    """

    def test_a_hung_frame_name_is_reported_not_hung(self):
        gui = self.backend(call_timeout=0.05)
        app = self.frame.parent
        hung = _HangingNameNode("x", "frame", [], (0, 0), (400, 300))
        hung.parent = app
        app.children.append(hung)
        self.addCleanup(app.children.remove, hung)
        with self.assertRaises(pyguitest.BackendCallTimeout):
            gui.windows()

    def test_a_hung_role_read_is_reported_not_hung(self):
        gui = self.backend(call_timeout=0.05)
        app = self.frame.parent
        hung = _HangingRoleNode("x", "frame", [], (0, 0), (400, 300))
        hung.parent = app
        app.children.append(hung)
        self.addCleanup(app.children.remove, hung)
        with self.assertRaises(pyguitest.BackendCallTimeout):
            gui.windows()

    def test_a_hung_app_name_is_reported_not_hung(self):
        gui = self.backend(call_timeout=0.05)
        child = FakeNode("Second window", "frame", [], (0, 0), (400, 300))
        hung_app = _HangingNameNode("x", "application", [child])
        child.parent = hung_app
        gui._tree.root.children.append(hung_app)
        self.addCleanup(gui._tree.root.children.remove, hung_app)
        with self.assertRaises(pyguitest.BackendCallTimeout):
            gui.windows()

    def test_an_ordinary_name_failure_degrades_to_an_empty_title(self):
        # A non-timeout read failure (a frame dying mid-walk) is not fatal:
        # the good window is still listed, and the broken frame still becomes
        # a window -- just with an empty title rather than taking windows()
        # down with it.
        gui = self.backend(call_timeout=0.05)
        app = self.frame.parent
        broken = _RaisingNameNode("x", "frame", [], (0, 0), (400, 300))
        broken.parent = app
        broken._pid = 77
        app.children.append(broken)
        self.addCleanup(app.children.remove, broken)
        titles = {w.title for w in gui.windows()}
        self.assertIn("Document - Editor", titles)
        self.assertIn("", titles)


class TestActiveWindow(AtspiTestCase):
    """active_window() must not depend on pyatspi being importable.

    pyatspi is declared in no dependency list -- only dogtail comes from
    the atspi extra, with pyatspi meant to arrive from the distribution --
    so a box can have a perfectly working accessibility stack without it.
    Confirmed live on Debian 13 and Pop!_OS/COSMIC, where `import pyatspi`
    fails with AttributeError (a broken install, not a missing one) and
    this call used to raise CapabilityUnsupported from inside a capability
    the backend had already advertised as available. Reading the state set
    by name needs neither pyatspi nor a camelCase dogtail alias.
    """

    def test_active_window_works_without_pyatspi(self):
        with mock.patch.dict(sys.modules, {"pyatspi": None}):
            gui = self.backend()
            self.frame.state_set = ["ACTIVE"]
            self.assertEqual(gui.active_window().title, "Document - Editor")

    def test_a_window_closing_while_it_is_read_is_passed_over(self):
        gui = self.backend()
        self.frame.state_set = ["ACTIVE"]
        real = gui.windows()
        gone = Window(handle=types.SimpleNamespace(), backend=gui, title="Gone")
        with mock.patch.object(gui, "windows", return_value=[*real, gone]):
            self.assertEqual(gui.active_window().title, "Document - Editor")

    def test_returns_none_when_no_frame_is_active(self):
        with mock.patch.dict(sys.modules, {"pyatspi": None}):
            gui = self.backend()
            self.frame.state_set = []
            self.assertIsNone(gui.active_window())

    def test_a_pyatspi_dependent_call_still_raises_typed_not_bare(self):
        """The paths that *do* need pyatspi keep their typed failure.

        active_window no longer needs it, but element geometry still does.
        The guarantee under test is the one that mattered originally: a box
        with dogtail and no usable pyatspi gets CapabilityUnsupported
        naming pyatspi, not a bare ImportError escaping from inside a
        backend that otherwise looks fully constructed.
        """
        with mock.patch.dict(sys.modules, {"pyatspi": None}):
            gui = self.backend()
            with self.assertRaises(CapabilityUnsupported) as ctx:
                gui._pyatspi(Capability.ELEMENT_GEOMETRY)
            self.assertIn("pyatspi", str(ctx.exception))


class TestElements(AtspiTestCase):
    def test_find_elements_by_role(self):
        gui = self.backend()
        found = gui.find_elements(role="push button")
        self.assertEqual([e.name for e in found], ["OK", "Cancel"])

    def test_find_element_returns_none_when_absent(self):
        gui = self.backend()
        self.assertIsNone(gui.find_element(role="slider"))

    def test_find_elements_accepts_several_roles_at_once(self):
        # role=(...) matches the union of each role's own spellings in one
        # search, rather than needing one find_elements() call per role --
        # see roles.spellings for why that is not just convenience.
        gui = self.backend()
        found = gui.find_elements(role=("push button", "check box"))
        self.assertEqual(
            {e.name for e in found}, {"OK", "Cancel", "Enable notifications"}
        )


class _HangingFindChildrenNode(FakeNode):
    """A node whose `findChildren` never returns, within any test budget.

    Stands in for the real, live-confirmed AT-SPI hang `BackendCallTimeout`
    exists for (a `QTreeView`, GhostBSD): the call simply never comes back,
    no exception, nothing to catch. A `threading.Event` the test can set is
    not needed here -- the worker thread `_run_bounded` starts is
    `daemon=True` precisely so a thread that never finishes (this one)
    cannot block the test process either.
    """

    def findChildren(self, pred):
        import time

        time.sleep(999)
        return []  # pragma: no cover - never reached within the test timeout


class _HangingExtentsComponent(FakeComponent):
    def getExtents(self, coord_type):
        import time

        time.sleep(999)
        return FakeRect(0, 0, 0, 0)  # pragma: no cover - never reached


class _HangingExtentsNode(FakeNode):
    """A node whose Component interface answers, but `getExtents` hangs.

    The other half of the same live-confirmed hang, one level down
    (`_extents`'s own `getExtents` call rather than `find_elements`'s
    `findChildren`).
    """

    def queryComponent(self):
        if not self._component:
            raise NotImplementedError("no Component interface")
        return _HangingExtentsComponent(self)


class TestBackendCallTimeout(AtspiTestCase):
    """A worker-thread-bounded call that genuinely never returns is reported.

    Reported as hung rather than silently taking the whole session down
    with it -- see atspi.py's `_run_bounded` and errors.py's
    `BackendCallTimeout` for the live incident this guards against.
    """

    def test_find_elements_raises_on_a_genuinely_hung_call(self):
        gui = self.backend(call_timeout=0.05)
        hung = _HangingFindChildrenNode("Model Tree", "tree")
        self.frame.children.append(hung)
        self.addCleanup(self.frame.children.remove, hung)
        with self.assertRaises(pyguitest.BackendCallTimeout):
            gui.find_elements(role="tree", within=self.atspi.Element(self.frame))

    def test_extents_raises_on_a_genuinely_hung_call(self):
        gui = self.backend(call_timeout=0.05)
        hung = _HangingExtentsNode("Model Tree", "tree", position=(1, 2), size=(3, 4))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(pyguitest.BackendCallTimeout):
                gui.extents(self.atspi.Element(hung))

    def test_an_ordinary_fast_call_is_unaffected(self):
        # A short call_timeout must not misfire against a call that
        # actually returns promptly -- the guard is for a call that never
        # comes back at all, not a blanket slowdown.
        gui = self.backend(call_timeout=0.05)
        found = gui.find_elements(role="push button")
        self.assertEqual([e.name for e in found], ["OK", "Cancel"])

    def test_a_quick_ordinary_failure_still_degrades_to_none(self):
        # An element with no Component interface at all still answers None,
        # same as before this guard existed -- only a genuine hang becomes
        # BackendCallTimeout, not every other way extents() can fail.
        gui = self.backend(call_timeout=0.05)
        no_component = FakeNode("No Geometry", "label", component=False)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.extents(self.atspi.Element(no_component)))


class _FakeWindow:
    __slots__ = ("pid", "title")

    def __init__(self, pid, title=None):
        self.pid = pid
        self.title = title


_FIXTURE_FRAME_SIZE = (800, 600)
"""The fixture frame's size (see `build_tree`), which every fake geometry
source below reports for the window it lists: a compositor that agrees
with the toolkit about the window's size, so the only thing placement has
to add is the position. A source reporting some other size is modelling a
decoration, and `TestWaylandPlacement` does that on purpose."""


class _FakeWindowGeometrySource:
    """A sibling backend standing in for `gnomeshell`.

    Knows one window's real screen position, keyed by pid, and nothing
    else `atspi.py`'s `_source_rects` needs.
    """

    def __init__(self, pid, offset, size=_FIXTURE_FRAME_SIZE):
        self._pid = pid
        self._offset = offset
        self._size = size

    def windows(self):
        return [_FakeWindow(self._pid)]

    def geometry(self, window):
        return (*self._offset, *self._size)


class _FakeManyWindowsGeometrySource:
    """A sibling backend listing several toplevels for one application.

    What the `x11` backend really answers for an application with a main
    window and a dialog open: every toplevel, each carrying the same pid,
    in whatever order the window manager stacks them.
    """

    def __init__(self, pid, offsets, titles=None, sizes=None):
        titles = titles or [None] * len(offsets)
        sizes = sizes or [_FIXTURE_FRAME_SIZE] * len(offsets)
        self._listed = [
            (_FakeWindow(pid, title=title), (*offset, *size))
            for offset, title, size in zip(offsets, titles, sizes, strict=True)
        ]

    def windows(self):
        return [window for window, _ in self._listed]

    def geometry(self, window):
        return next(rect for w, rect in self._listed if w is window)


class _FakeStackingGeometrySource(_FakeManyWindowsGeometrySource):
    """`_FakeManyWindowsGeometrySource` that can also say which window is on top.

    What `gnomeshell` answers through `WindowAtPoint`: `top` is the index of
    the listing a pointer at any point would reach. The base class, with no
    `window_at` at all, models a source that cannot resolve stacking.
    """

    def __init__(self, pid, offsets, top, **kwargs):
        super().__init__(pid, offsets, **kwargs)
        self._top = top
        self.asked_at = []

    def supports(self, capability):
        return capability == Capability.WINDOW_AT_POINT

    def window_at(self, x, y, screen=0):
        self.asked_at.append((x, y))
        return None if self._top is None else self._listed[self._top][0]


class _FakeTitleOnlyGeometrySource:
    """A sibling backend standing in for `cosmic`.

    `pid` is always `None` on every `Window` this offers -- not a gap in
    this fake, but the real thing: confirmed against
    `zcosmic_toplevel_info_v1`'s own protocol XML (v3) that no pid-bearing
    event exists there at all, so `cosmic.py`'s real `windows()` can never
    populate it either. Keyed by title instead, the only identity this
    source can ever offer.
    """

    def __init__(self, title, offset, size=_FIXTURE_FRAME_SIZE):
        self._title = title
        self._offset = offset
        self._size = size

    def windows(self):
        return [_FakeWindow(None, title=self._title)]

    def geometry(self, window):
        return (*self._offset, *self._size)


class TestWaylandElementGeometry(AtspiTestCase):
    """The Wayland-only fix: a wired-in window-geometry source.

    AT-SPI's own coordinates are window-relative on Wayland -- see
    `_element_coords_trustworthy` -- so ELEMENT_GEOMETRY is withheld there
    unless a sibling backend's real window position is wired in.
    """

    def test_element_geometry_is_withheld_on_wayland_with_no_source(self):
        gui = self.backend(SessionType.WAYLAND)
        self.assertNotIn(Capability.ELEMENT_GEOMETRY, gui.capabilities)

    def test_a_window_geometry_source_restores_element_geometry(self):
        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        self.assertIn(Capability.ELEMENT_GEOMETRY, gui.capabilities)

    def test_extents_adds_the_real_window_offset(self):
        # The button's own fixture position is (10, 20) -- see build_tree --
        # which is window-relative on Wayland; with the window's real
        # screen position wired in as (0, 32), the true screen position is
        # the sum of the two, not either alone.
        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 52, 80, 30))

    def test_unscoped_element_at_stays_refused_on_wayland_with_a_source(self):
        # extents() places one element at a time and answers; element_at
        # unscoped would have to place every toplevel on the desktop and still
        # could not resolve stacking, so it stays refused even once a geometry
        # source is wired -- the scoped form below is the way in.
        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(CapabilityUnsupported):
                gui.element_at(50, 67)

    def test_element_at_scoped_to_a_pid_answers_on_wayland(self):
        # Scoped to one already-placed window's process, the sweep is that one
        # application's toplevels and the stacking was resolved by whoever
        # chose the pid, so the refusal lifts. The button is window-relative
        # (10, 20, 80, 30); the source puts its window at (0, 32), so it sits
        # at screen (10, 52)-(90, 82) and its centre resolves to it.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(50, 67, pid=4242).name, "OK")

    def test_scoped_element_at_follows_the_source_to_the_window_on_top(self):
        # Specificity alone would answer the rear window's 20x20 button, the
        # smaller of the two covering nodes -- a locator from a window the
        # pointer cannot reach. The source says the dialog is on top there,
        # so only the dialog's answer stands.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        source = _FakeStackingGeometrySource(4242, offsets, top=1, sizes=sizes)
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150, pid=4242).name, "Files")
        self.assertEqual(source.asked_at, [(150, 150)])

    def test_scoped_element_at_keeps_the_rear_window_when_it_is_on_top(self):
        # The same two windows with the main one raised: the source's answer
        # is followed, not the dialog assumed on top because it is smaller
        # or listed later.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        source = _FakeStackingGeometrySource(4242, offsets, top=0, sizes=sizes)
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150, pid=4242).name, "Hidden")

    def test_scoped_element_at_refuses_to_guess_between_two_placed_windows(self):
        # A source that lists and places both windows but cannot say which is
        # on top: the answer is None, not the smaller node, since the smaller
        # node is the wrong one exactly when a dialog is up over a busy main
        # window -- the common case this exists for.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(4242, offsets, sizes=sizes)
        )
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(150, 150, pid=4242))

    def test_scoped_element_at_answers_none_when_a_third_window_is_on_top(self):
        # The source names a window neither hit was placed by -- another
        # toplevel of the same process covering the point, say, one AT-SPI
        # never showed. Neither hit is the one a pointer would reach, so
        # neither is answered.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        source = _FakeStackingGeometrySource(
            4242, [*offsets, (120, 120)], top=2, sizes=[*sizes, (64, 64)]
        )
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(150, 150, pid=4242))

    def test_scoped_element_at_holds_even_one_window_against_the_source(self):
        # A single toplevel covering the point is still checked: the one
        # window that *could* be hit-tested is not thereby the one on top,
        # so a scoped lookup asks the source once even here. With the
        # fixture's own window on top, the answer stands.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        source = _FakeStackingGeometrySource(4242, [(0, 32)], top=0)
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(50, 67, pid=4242).name, "OK")
        self.assertEqual(source.asked_at, [(50, 67)])

    def test_scoped_element_at_answers_none_when_the_only_hit_is_under_the_top_window(
        self,
    ):
        # The dialog on top publishes no extents, so it cannot be hit-tested
        # and contributes no hit; the main window beneath is the only hit
        # there is. One hit is not proof of anything: the source says the
        # dialog is on top, and the main window's button is behind it, so
        # the answer is None rather than a widget the pointer cannot reach.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        dialog = self.frame.parent.children[-1]
        dialog._component = False
        source = _FakeStackingGeometrySource(4242, offsets, top=1, sizes=sizes)
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(150, 150, pid=4242))
        self.assertEqual(source.asked_at, [(150, 150)])

    def test_scoped_element_at_answers_none_where_the_source_lists_no_window(self):
        # The frame claims the point -- a client-side shadow margin does --
        # but the compositor says nothing is there. Input there reaches
        # whatever is beneath, so neither does this answer the frame.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        source = _FakeStackingGeometrySource(4242, [(0, 32)], top=None)
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(50, 67, pid=4242))

    def test_scoped_element_at_stands_on_one_window_the_source_cannot_rank(self):
        # A source with no `window_at` cannot say what is on top, and with
        # one placed window there is nothing to guess between, so the lone
        # hit stands -- the behaviour from before stacking was consulted.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(50, 67, pid=4242).name, "OK")

    def test_scoped_element_at_tells_two_windows_at_one_rectangle_apart(self):
        # A dialog sized and placed exactly over its parent: both listings
        # report the same rectangle, so comparing rectangles would let the
        # rear window's hit pass as the top one's and specificity would
        # pick its tiny button. The listing is the source's own Window, and
        # only the window that *is* the one on top gets through.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        hidden = FakeNode("Hidden", "push button", position=(140, 140), size=(20, 20))
        hidden.parent = self.frame
        self.frame.children.append(hidden)
        panel = FakeNode("Files", "panel", position=(10, 10), size=(780, 580))
        dialog = FakeNode("Save As", "frame", [panel], (0, 0), (800, 600), pid=4242)
        dialog.parent = self.frame.parent
        self.frame.parent.children.append(dialog)
        source = _FakeStackingGeometrySource(
            4242, [(0, 0), (0, 0)], top=1, titles=["Document - Editor", "Save As"]
        )
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150, pid=4242).name, "Files")

    def test_scoped_element_at_refuses_two_windows_it_cannot_tell_apart(self):
        # The other half of that pair: two windows of one process with the
        # same title *and* the same size, listed at different positions --
        # two documents of one editor. The ranking has nothing left to
        # separate them with, so each frame took the first listing, and the
        # twin -- really 500px to the right, nowhere near the point -- was
        # placed over the main window, where its 10x10 button beat the main
        # window's own 20x20 one on specificity. A locator from a window
        # the pointer is not even over. Neither frame is placed now, so the
        # lookup answers None.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        hidden = FakeNode("Hidden", "push button", position=(140, 140), size=(20, 20))
        hidden.parent = self.frame
        self.frame.children.append(hidden)
        phantom = FakeNode("Phantom", "push button", position=(145, 145), size=(10, 10))
        twin = FakeNode(
            "Document - Editor",
            "frame",
            [phantom],
            (0, 0),
            _FIXTURE_FRAME_SIZE,
            pid=4242,
        )
        phantom.parent = twin
        twin.parent = self.frame.parent
        self.frame.parent.children.append(twin)
        source = _FakeStackingGeometrySource(
            4242,
            [(0, 0), (500, 0)],
            top=0,
            titles=["Document - Editor", "Document - Editor"],
        )
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(150, 150, pid=4242))

    def test_scoped_element_at_does_not_borrow_another_processs_window(self):
        # The scoped process has no listing of its own -- the compositor
        # has not mapped its window yet, say -- but another process has a
        # same-sized window with the same title. Unscoped, the title
        # fallback pairs them; scoped, the caller was promised *this*
        # process, and a widget of it placed at another process's
        # coordinates is exactly the wrong locator, so nothing is placed.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(99, [(0, 32)], titles=["Document - Editor"])
        )
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(50, 67, pid=4242))
            # The unscoped fallback is deliberately left as wide as it was:
            # a sandboxed application answers the bus's pid query with its
            # proxy's pid while the compositor lists the real one, and the
            # title is what still pairs them for `extents()`.
            button = gui.find_element(name="OK")
            self.assertEqual(gui.extents(button), (10, 52, 80, 30))

    def test_scoped_element_at_still_places_by_title_where_the_source_has_no_pids(self):
        # COSMIC's listing carries no pid at all; a window the source cannot
        # attribute to anyone is not a window it attributes to someone else,
        # so the title fallback stays open to it under a scope.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(
            _FakeTitleOnlyGeometrySource("Document - Editor", (0, 32))
        )
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(50, 67, pid=4242).name, "OK")

    def test_scoped_element_at_on_wayland_places_without_trusting_the_frame(self):
        # A frame whose SCREEN and WINDOW rectangles differ is what
        # `_verify_app_coords` reads as a toolkit that knows where it is -- and
        # on X11 it would be right. On a pure Wayland session that verdict is
        # never consulted: the session-wide fact wins, as it does in
        # `_extents`, and the point is moved into WINDOW space through the
        # source. The frame's WINDOW rectangle starts at y=-37 and the source
        # puts that edge at screen y=32, so the WINDOW origin is at screen
        # y=69 and the button's window-relative (10, 20) is at screen (10, 89)
        # -- where extents() places it too. Hit-tested in screen space
        # instead, (50, 104) misses every child's window-relative rectangle
        # and the frame itself answers.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        self.frame.window_position = (0, -37)
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            button = gui.find_element(name="OK")
            self.assertEqual(gui.extents(button), (10, 89, 80, 30))
            self.assertEqual(gui.element_at(50, 104, pid=4242).name, "OK")

    def test_element_at_scoped_to_another_pid_skips_the_application(self):
        # The one application present runs as 4242; scoped to a different
        # process it is passed over, and the point stays unanswered rather
        # than being placed and named out of a window the scope excluded.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(50, 67, pid=9999))

    def test_a_wedged_pid_read_raises_rather_than_skipping_the_scope(self):
        # `_app_pid` folded BackendCallTimeout into None, so the very
        # process scoped for -- wedged on its pid read -- was silently
        # passed over, and element_at answered None as if nothing were at
        # the point. Every other reader of the same call (`_frame_pid`,
        # `Element.pid`) re-raises the timeout first: a timeout never makes
        # a wedged application look healthy.
        self.frame._pid = 4242
        app = self.frame.parent
        app._pid = 4242

        def _hang():
            import time

            time.sleep(999)
            return 4242  # pragma: no cover - never reached within the budget

        app.get_process_id = _hang
        gui = self.backend(SessionType.WAYLAND, call_timeout=0.05)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(pyguitest.BackendCallTimeout):
                gui.element_at(50, 67, pid=4242)

    def test_scoped_element_at_still_needs_a_geometry_source(self):
        # A pid narrows the sweep but places nothing: a window-relative
        # rectangle needs the window's screen offset added, and with no source
        # to give it even a scoped answer cannot be trusted, so it is refused.
        self.frame._pid = 4242
        self.frame.parent._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(CapabilityUnsupported):
                gui.element_at(50, 67, pid=4242)

    def test_no_matching_window_raises_capability_unsupported(self):
        # The source exists, but no window of its own has this pid. The
        # element's own rectangle is fine -- it is the *window* that has no
        # position to add -- so the answer is a typed refusal naming that,
        # not None: None means "this element has no rectangle", and a caller
        # unpacking it got `TypeError: cannot unpack non-iterable NoneType
        # object`, which names neither cause. Measured live on niri 26.04,
        # where tile_pos_in_workspace_view is null even for an on-screen
        # tiled window and every element in the tree hit this path.
        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(9999, (0, 32)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(CapabilityUnsupported) as caught:
                gui.extents(button)
        self.assertIn("window-relative", str(caught.exception))
        self.assertIn("is_window_viewable", str(caught.exception))

    def test_falls_back_to_title_when_the_source_never_has_a_pid(self):
        # COSMIC, confirmed live and against the protocol XML (see
        # _FakeTitleOnlyGeometrySource's own docstring): the geometry
        # source's windows() always answers pid=None, not just this one.
        # frame._pid is deliberately left unset here (defaults to 0 in
        # FakeNode) to assert this path does not depend on the frame side
        # having a pid either -- only a title.
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(
            _FakeTitleOnlyGeometrySource("Document - Editor", (0, 32))
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 52, 80, 30))

    def test_pid_match_is_tried_before_the_title_fallback(self):
        # A source offering both a correctly-pid-matched window and a
        # same-titled-but-wrong one must use the pid match, not stumble
        # into the title fallback by processing windows() in the wrong
        # order.
        class _MixedSource:
            def windows(self):
                return [
                    _FakeWindow(4242, title="Document - Editor"),
                    _FakeWindow(None, title="Document - Editor"),
                ]

            def geometry(self, window):
                return (0, 32, 800, 600) if window.pid == 4242 else (999, 999, 800, 600)

        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_MixedSource())
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 52, 80, 30))

    def test_no_title_match_either_raises_capability_unsupported(self):
        # Same refusal when the title route misses too -- see the pid test
        # above for why this is a typed error rather than None.
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(
            _FakeTitleOnlyGeometrySource("Some Other Window", (0, 32))
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(CapabilityUnsupported):
                gui.extents(button)

    def test_a_button_is_found_whichever_name_atspi_gives_it(self):
        # at-spi2 renamed ATSPI_ROLE_PUSH_BUTTON to ATSPI_ROLE_BUTTON without
        # changing the integer, so the string a desktop reports depends on its
        # version. Measured on at-spi2-core 2.61.1: gnome-calculator publishes
        # enum 43 for all thirty of its buttons and the bus names it "button",
        # so Session.button -- which asks for "push button" -- matched none.
        gui = self.backend()
        self.assertEqual(
            [e.name for e in gui.find_elements(role="button")], ["OK", "Cancel"]
        )

    def test_a_button_reported_by_the_new_name_answers_to_the_old_one(self):
        # The direction that actually broke: the desktop says "button" and
        # Role.PUSH_BUTTON is what every existing script and Session.button
        # asks with.
        self.button.roleName = "button"
        gui = self.backend()
        found = gui.find_element(role=Role.PUSH_BUTTON, name="OK")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "OK")

    def test_element_find_matches_whichever_name_atspi_gives_it(self):
        # The same rename, one layer down. Element.find built a dogtail
        # GenericPredicate, which compares the role asked for against the one
        # spelling this desktop reports -- so on an at-spi2 that says "button",
        # find(role=Role.PUSH_BUTTON) matched nothing and said so by returning
        # an empty list, which is not an error. Measured live on at-spi2-core
        # 2.62.1 (Fedora 45): elements(role="push button") found two buttons in
        # a window whose own frame.find(role="push button") found none.
        # Only OK's spelling is changed, so this also pins that one search
        # matches both names at once -- a tree mid-upgrade, or a toolkit that
        # publishes one and an at-spi2 that renames the other.
        self.button.roleName = "button"
        gui = self.backend()
        frame = gui.find_element(role=Role.FRAME)
        self.assertEqual(
            [e.name for e in frame.find(role=Role.PUSH_BUTTON)], ["OK", "Cancel"]
        )

    def test_a_button_that_opens_a_menu_is_found_as_a_button(self):
        # Fedora's Qt gives KWrite's "Open…" the role `push button menu`, and
        # gui.button("Open…") raised ElementNotFound with it on screen.
        self.button.roleName = "push button menu"
        gui = self.backend()
        found = gui.find_element(role=Role.PUSH_BUTTON, name="OK")
        self.assertIsNotNone(found)
        self.assertEqual(found.role, Role.PUSH_BUTTON)
        # A script written against the raw role keeps working.
        raw = gui.find_elements(role="push button menu", name="OK")
        self.assertEqual([e.name for e in raw], ["OK"])

    def test_a_toplevel_published_as_filler_is_a_frame(self):
        # GTK 4.22.1 (Fedora 44). Only an application's direct child is one:
        # a layout box, which is what `filler` is for, stays a filler.
        self.frame.roleName = "filler"
        box = FakeNode("Box", "filler", [FakeNode("Inner", "label")])
        box.parent = self.frame
        self.frame.children.append(box)
        gui = self.backend()
        self.assertEqual(
            [(e.name, e.role) for e in gui.find_elements(role=Role.FRAME)],
            [("Document - Editor", Role.FRAME)],
        )
        # The whole answer, not one looked-up entry: the mislabeled toplevel
        # reads back as `frame`, so a search FOR fillers must not return it
        # -- it did, handing the caller an element whose role is not the one
        # they filtered on.
        fillers = {e.name: e.role for e in gui.find_elements(role=Role.FILLER)}
        self.assertEqual(fillers, {"Box": Role.FILLER})

    def test_element_child_matches_whichever_name_atspi_gives_it(self):
        # child() is find()'s first result, and the spelling the recorder
        # emits into generated scripts -- root_element().child(role=...).
        self.button.roleName = "button"
        gui = self.backend()
        frame = gui.find_element(role=Role.FRAME)
        self.assertEqual(frame.child(role=Role.PUSH_BUTTON).name, "OK")

    def test_the_two_search_layers_agree_on_every_role_they_are_asked(self):
        # The invariant that would have caught the above, rather than one
        # assertion per role: a descendant search scoped to a window must
        # return what the same search unscoped returns, for every role in the
        # tree, whichever spelling the bus happens to use. Element.find and
        # find_elements had drifted onto two different matchers, and only one
        # of them knew about the rename.
        for spelling in ("push button", "button", "push button menu"):
            with self.subTest(spelling=spelling):
                self.button.roleName = spelling
                gui = self.backend()
                frame = gui.find_element(role=Role.FRAME)
                for role in (Role.PUSH_BUTTON, Role.CHECK_BOX, "button"):
                    scoped = sorted(e.name for e in frame.find(role=role))
                    unscoped = sorted(
                        e.name for e in gui.find_elements(role=role, within=frame)
                    )
                    self.assertEqual(scoped, unscoped, f"role={role!r}")

    def test_a_role_with_no_alias_still_has_to_match_exactly(self):
        # The aliasing is a fixed table of names at-spi2 itself moved, not
        # fuzzy matching: "check" must not find a "check box".
        gui = self.backend()
        self.assertEqual(gui.find_elements(role="check"), [])
        self.assertEqual(
            [e.name for e in gui.find_elements(role="check box")],
            ["Enable notifications"],
        )

    def test_click_needs_no_coordinates_or_injection(self):
        # The OK button fixture publishes no actions, so this exercises the
        # coordinate fallback -- see the action-preferring tests below for
        # the path that exists precisely because this one is not reliable.
        gui = self.backend()
        gui.find_element(name="OK").click()
        self.assertTrue(self.button.clicked)

    def test_click_prefers_a_published_action_over_coordinates(self):
        # GTK measured live (a checkbox and a radio button, both on the
        # probe window in pyguitest-recorder): each reports its whole row as
        # its rectangle rather than the small toggle the row reacts to, so a
        # coordinate click lands past it and changes nothing -- no
        # exception, just a click that silently did not work.
        # `click_raises` a plain Exception here, outside the tuple `click()`
        # catches, so if dogtail's coordinate path were touched at all this
        # test would fail with that error rather than pass.
        node = FakeNode(
            name="Enabled",
            role="check box",
            actions={"Press": {}, "SetFocus": {}},
            click_raises=Exception("coordinates were used"),
        )
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["Press"])
        self.assertFalse(node.clicked)

    def test_click_acts_through_toggle_on_an_element_that_offers_nothing_else(self):
        # A GtkSwitch publishes `toggle` alone. Measured live on GNOME: the
        # recorder called it clickable (UIA's click() accepts toggle), this
        # backend did not, and the replay fell to a coordinate click that needs
        # the ponytail daemon.
        node = FakeNode(
            name="Notifications",
            role="toggle button",
            actions={"toggle": {}},
            click_raises=Exception("coordinates were used"),
        )
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["toggle"])
        self.assertFalse(node.clicked)

    def test_click_prefers_click_or_press_to_toggle_whatever_the_order(self):
        for actions, expected in (
            ({"toggle": {}, "click": {}}, "click"),
            ({"toggle": {}, "press": {}}, "press"),
            ({"press": {}, "toggle": {}}, "press"),
        ):
            with self.subTest(actions=list(actions)):
                node = FakeNode(name="X", role="toggle button", actions=actions)
                self.atspi.Element(node).click()
                self.assertEqual(node.actions_performed, [expected])

    def test_click_opens_a_submenu_via_its_show_menu_action(self):
        # A submenu entry's click is "open this menu": Qt publishes `Show Menu`
        # alone on its submenu items, and without it menu_item("Tools").click()
        # found no clickable verb and fell to the coordinate path, which hangs
        # where there is no pointer (a headless session).
        node = FakeNode(
            name="Tools",
            role="menu item",
            actions={"Show Menu": {}},
            click_raises=Exception("coordinates were used"),
        )
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["Show Menu"])
        self.assertFalse(node.clicked)

    def test_click_opens_a_menu_however_qt_spells_the_action(self):
        # `ShowMenu` up to Qt 6.11, `Show Menu` from 6.12 (measured on 6.4.2,
        # 6.5.3, 6.8.3, 6.11.0 and 6.12.0).
        for spelling in ("ShowMenu", "Show Menu"):
            with self.subTest(spelling=spelling):
                node = FakeNode(
                    name="File",
                    role="menu item",
                    actions={spelling: {}},
                    click_raises=Exception("coordinates were used"),
                )
                self.atspi.Element(node).click()
                self.assertEqual(node.actions_performed, [spelling])

    def test_click_points_at_a_tool_button_whose_show_menu_does_nothing(self):
        # A QToolButton in InstantPopup mode: Qt publishes show-menu alone and
        # ignores it, without an error (measured on 6.5.3, 6.8.3 and 6.12.0).
        for spelling in ("ShowMenu", "Show Menu"):
            for role in ("push button", "push button menu"):
                with self.subTest(spelling=spelling, role=role):
                    node = FakeNode(name="Tool", role=role, actions={spelling: {}})
                    self.atspi.Element(node).click()
                    self.assertEqual(node.actions_performed, [])
                    self.assertTrue(node.clicked)

    def test_a_tool_button_with_only_show_menu_refuses_the_action_route(self):
        node = FakeNode(name="Tool", role="push button", actions={"Show Menu": {}})
        with self.assertRaises(ElementNotActionable) as caught:
            self.atspi.Element(node).click(via="action")
        self.assertIn("show-menu", str(caught.exception))
        self.assertEqual(node.actions_performed, [])
        self.assertFalse(node.clicked)

    def test_click_opens_a_push_button_menu_through_its_action(self):
        # A QPushButton with a menu publishes both, and its show-menu works.
        node = FakeNode(
            name="Push",
            role="push button",
            actions={"Set Focus": {}, "Show Menu": {}},
            click_raises=Exception("coordinates were used"),
        )
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["Show Menu"])

    def test_an_activate_only_element_still_clicks_by_coordinate(self):
        # `activate` on a text entry means focus it, not click it: only the
        # three click-like verbs are acted through.
        node = FakeNode(name="Name", role="text", actions={"activate": {}})
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, [])
        self.assertTrue(node.clicked)

    def test_activate_only_element_acts_through_it_when_not_text_bearing(self):
        # The other side of the same fact: GTK4's GtkExpander publishes
        # `activate` as its ONLY action -- no click, no press -- measured
        # live on pyguitest-torture-test's Containers page ("More
        # Options"). `activate` means "click me" there, not "the user
        # pressed Enter", so a non-text role acts through it rather than
        # falling to the coordinate route.
        node = FakeNode(
            name="More Options",
            role="push button",
            actions={"activate": {}},
            click_raises=Exception("coordinates were used"),
        )
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["activate"])
        self.assertFalse(node.clicked)

    def test_activate_is_tried_only_after_every_click_like_verb_misses(self):
        # An element offering BOTH must still prefer the click-like verb --
        # activate is the last resort, never a competing first choice.
        node = FakeNode(
            name="Toggle Me",
            role="toggle button",
            actions={"activate": {}, "toggle": {}},
        )
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["toggle"])

    def test_activate_via_action_with_no_click_like_verb_on_text_still_refuses(self):
        # via="action" forbids the pointer fallback. A text role offering
        # only `activate` must still refuse rather than silently treat
        # activate as a click.
        node = FakeNode(name="Name", role="text", actions={"activate": {}})
        with self.assertRaises(ElementNotActionable):
            self.atspi.Element(node).click(via="action")
        self.assertEqual(node.actions_performed, [])

    def test_click_matches_an_action_name_case_insensitively(self):
        node = FakeNode(name="Gamma", role="menu item", actions={"CLICK": {}})
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["CLICK"])

    def test_click_falls_back_to_the_action_interface_without_ponytail(self):
        # dogtail's own click() is coordinate-based and needs GNOME's
        # ponytail daemon to synthesize it under Wayland -- absent on every
        # other Wayland compositor (confirmed live against KDE Plasma 6 /
        # KWin). Reached only where no action was published, since one
        # being there is now tried first and never raises this.
        node = FakeNode(
            name="5",
            role="push button",
            actions={"SetFocus": {}},
            click_raises=RuntimeError(
                "Error in ponytail initiation might be cause by several reasons"
            ),
        )
        with self.assertRaises(ElementNotActionable) as ctx:
            self.atspi.Element(node).click()
        self.assertEqual(ctx.exception.role, "push button")
        self.assertEqual(ctx.exception.name, "5")
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

    def test_click_reraises_an_unrelated_runtime_error(self):
        # Only the ponytail failure is worked around -- anything else out of
        # dogtail's click() is a real error and must not be swallowed.
        node = FakeNode(
            name="5",
            role="push button",
            actions={"SetFocus": {}},
            click_raises=RuntimeError("some other failure"),
        )
        with self.assertRaises(RuntimeError):
            self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, [])

    def _ponytail_less_node(self):
        return FakeNode(
            name="Open",
            role="menu item",
            actions={"SetFocus": {}},
            click_raises=RuntimeError(
                "Error in ponytail initiation might be caused by several reasons"
            ),
        )

    def _pointer_session(self, extents=(10, 10, 60, 20)):
        session = mock.Mock(click_via="auto")
        session.supports.return_value = True
        session.extents.return_value = extents
        return session

    def test_click_without_ponytail_takes_the_session_s_own_pointer(self):
        # Measured live on GhostBSD/X11 replaying a recording: dogtail refused
        # for want of gnome-ponytail-daemon while the session's x11 pointer
        # had just served thousands of gui.click() calls. The second rung is
        # that pointer, aimed by the session's own extents.
        node = self._ponytail_less_node()
        session = self._pointer_session()
        element = self.atspi.Element(node, session)
        element.click()
        session.click_element.assert_called_once_with(element)
        self.assertEqual(node.actions_performed, [])

    def test_click_without_a_pointer_in_the_session_refuses_up_front(self):
        # No second rung to try, so no extents lookup is paid for either, and
        # dogtail's account of the first rung is the cause.
        node = self._ponytail_less_node()
        session = self._pointer_session()
        session.supports.return_value = False
        with self.assertRaises(ElementNotActionable) as ctx:
            self.atspi.Element(node, session).click()
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        session.extents.assert_not_called()
        session.click_element.assert_not_called()

    def test_click_with_no_rectangle_refuses_in_the_sessions_own_words(self):
        """No rectangle closes the only rung a pointing session has.

        dogtail is not asked here, and there is nothing to chain underneath:
        with the session's pointer as the first rung (see
        `_click_by_coordinate`), the refusal is the session's own, and "no
        rectangle" is the whole of it -- dogtail needs a rectangle too, read
        from the same AT-SPI component, so trying it could only produce the
        same answer in another voice.
        """
        node = self._ponytail_less_node()
        session = self._pointer_session(extents=None)
        with self.assertRaises(ElementNotActionable) as ctx:
            self.atspi.Element(node, session).click()
        self.assertIn("no rectangle", str(ctx.exception))
        self.assertFalse(node.clicked)
        session.click_element.assert_not_called()

    def test_a_session_that_can_point_never_reaches_dogtails_click(self):
        """The order the measurement forced, pinned.

        Measured on Debian 13 GNOME/Wayland against an XWayland client:
        dogtail's injection did nothing *and raised nothing*, so with it
        first the session's own pointer -- which worked -- was never reached
        and `click(via="pointer")` silently clicked nowhere. A session that
        can drive a pointer at a rectangle must not depend on dogtail
        failing loudly first.
        """
        node = FakeNode(name="Open", role="menu item", actions={"SetFocus": {}})
        session = self._pointer_session()
        element = self.atspi.Element(node, session)
        element.click(via="pointer")
        session.click_element.assert_called_once_with(element)
        self.assertFalse(node.clicked)

    def test_dogtail_is_still_the_rung_for_a_session_that_cannot_point(self):
        # A session built with the accessibility half alone, or a compositor
        # with no ELEMENT_GEOMETRY: dogtail's own click is then the only
        # coordinate route there is, and it is still taken.
        node = FakeNode(name="Open", role="menu item", actions={"SetFocus": {}})
        session = self._pointer_session()
        session.supports.return_value = False
        self.atspi.Element(node, session).click(via="pointer")
        self.assertTrue(node.clicked)
        session.click_element.assert_not_called()

    def test_the_pointer_rung_needs_geometry_as_well_as_a_pointer(self):
        # All three capabilities, because that rung reads the rectangle, moves
        # to it and clicks. A session that can inject but cannot measure --
        # Hyprland, measured, which publishes no ELEMENT_GEOMETRY -- has
        # dogtail as its route rather than a CapabilityUnsupported from the
        # extents read.
        node = FakeNode(name="Open", role="menu item", actions={"SetFocus": {}})
        session = self._pointer_session()
        session.supports.side_effect = lambda capability: (
            capability != (pyguitest.Capability.ELEMENT_GEOMETRY)
        )
        self.atspi.Element(node, session).click(via="pointer")
        self.assertTrue(node.clicked)
        session.click_element.assert_not_called()

    def test_a_hang_in_the_pointer_rung_stays_a_hang(self):
        # The extents lookup is the very getExtents call measured hanging on
        # GhostBSD. A hang is not "cannot be clicked" and must not be
        # reported as one.
        node = self._ponytail_less_node()
        session = self._pointer_session()
        session.extents.side_effect = pyguitest.BackendCallTimeout("getExtents", 5)
        with self.assertRaises(pyguitest.BackendCallTimeout):
            self.atspi.Element(node, session).click()

    def test_click_falls_back_when_the_element_has_no_coordinates(self):
        # AT-SPI answers INT_MIN for x and y when a component is not showing,
        # and dogtail's own click() injects at that rectangle, so it raises
        # `ValueError: ... negative coordinates: (-2147483647, -2147483647)`
        # out of rawinput.py before AT-SPI is asked anything. Reached only
        # where no action was published -- a menu item that offers one, the
        # live case this was found from, never reaches dogtail's click() at
        # all any more; see test_click_prefers_a_published_action.
        node = FakeNode(
            name="Gamma",
            role="menu item",
            actions={"SetFocus": {}},
            click_raises=ValueError(
                "Attempting to generate a mouse event at negative coordinates: "
                "(-2147483647,-2147483647)"
            ),
        )
        with self.assertRaises(ElementNotActionable) as ctx:
            self.atspi.Element(node).click()
        self.assertIsInstance(ctx.exception.__cause__, ValueError)

    def test_click_reraises_a_value_error_that_is_not_about_coordinates(self):
        # Only the missing-route failures are worked around. A ValueError out
        # of dogtail's click() for any other reason is a real error.
        node = FakeNode(
            name="Gamma",
            role="menu item",
            actions={"SetFocus": {}},
            click_raises=ValueError("something else entirely"),
        )
        with self.assertRaises(ValueError):
            self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, [])

    def test_click_reraises_a_value_error_that_merely_mentions_coordinates(self):
        # Only dogtail's own "negative coordinates" refusal means "no usable
        # position". Any other ValueError is a real error, even one whose
        # message happens to use the word.
        node = FakeNode(
            name="Gamma",
            role="menu item",
            actions={"SetFocus": {}},
            click_raises=ValueError("coordinates must be integers"),
        )
        with self.assertRaises(ValueError):
            self.atspi.Element(node).click()

    def test_click_via_action_only_uses_the_action(self):
        node = FakeNode(name="Enabled", role="check box", actions={"Press": {}})
        self.atspi.Element(node).click(via="action")
        self.assertEqual(node.actions_performed, ["Press"])
        self.assertFalse(node.clicked)

    def test_click_via_action_with_no_action_is_a_typed_refusal(self):
        # via="action" forbids the pointer fallback, so an element that
        # publishes no click/press/toggle/show-menu action raises rather than
        # being clicked by coordinate.
        node = FakeNode(name="Label", role="label")
        with self.assertRaises(ElementNotActionable) as ctx:
            self.atspi.Element(node).click(via="action")
        self.assertEqual(ctx.exception.role, "label")
        self.assertFalse(node.clicked)

    def test_click_via_pointer_skips_the_published_action(self):
        # via="pointer" is the user pathway only: even an element that
        # publishes a click action is clicked by coordinate instead.
        #
        # Through a session that can drive a pointer, which is the only way
        # this route is honoured. Asked of a session-*less* element it used
        # to fall to dogtail's own coordinate click -- measured in
        # `Element.click`'s docstring as going nowhere and raising nothing on
        # GNOME/Wayland -- so the old version of this test asserted exactly
        # the silent path. `require_click_route` now refuses that case; see
        # `test_via_pointer_on_a_session_less_element_is_refused`.
        node = FakeNode(name="Enabled", role="check box", actions={"Press": {}})
        element = self.atspi.Element(node)
        element._session = self._pointer_session()
        element.click(via="pointer")
        self.assertEqual(node.actions_performed, [])

    def test_via_pointer_on_a_session_less_element_is_refused(self):
        # An element straight from `backend.find_elements` carries no
        # session, so nothing can aim a pointer for it. Refusing says so;
        # the old early return let it reach dogtail's click instead.
        node = FakeNode(name="Enabled", role="check box", actions={"Press": {}})
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.atspi.Element(node).click(via="pointer")
        self.assertIn("has none", str(caught.exception))
        self.assertEqual(node.actions_performed, [])

    def test_double_click_via_action_is_a_refusal(self):
        # No toolkit publishes a double-click action, so via="action" is an
        # honest refusal instead of the silent pointer click that the default
        # performs.
        node = FakeNode(name="OK", role="push button", actions={"Press": {}})
        with self.assertRaises(ElementNotActionable):
            self.atspi.Element(node).double_click(via="action")

    def test_focused_reads_the_node_s_focus_state(self):
        gui = self.backend()
        button = gui.find_element(name="OK")
        self.assertFalse(button.focused)
        button.focus()
        self.assertTrue(button.focused)

    def test_element_exposes_role_name_and_ancestry(self):
        gui = self.backend()
        button = gui.find_element(name="OK")
        self.assertEqual(button.role, "push button")
        self.assertEqual(button.parent.name, "Document - Editor")
        self.assertTrue(button.parent.is_ancestor_of(button))
        self.assertFalse(button.is_ancestor_of(button.parent))

    def test_role_reads_back_the_canonical_spelling_even_when_reported_as_the_new_one(
        self,
    ):
        # Confirmed live: a driver enumerating controls via one combined
        # find_elements(role=ACTABLE_ROLES) call, then reading element.role
        # back to rebuild its own (name, role) key, saw every push button
        # come back "button" on an at-spi2 that uses the new spelling --
        # matching none of its own (name, "push button") records. The old
        # per-role loop never hit this because it reused the role string it
        # searched for, not the element's own report.
        self.button.roleName = "button"
        gui = self.backend()
        found = gui.find_element(role="push button", name="OK")
        self.assertEqual(found.role, "push button")

    def test_find_elements_filters_by_enabled(self):
        gui = self.backend()
        found = gui.find_elements(role="push button", enabled=False)
        self.assertEqual([e.name for e in found], ["Cancel"])

    def test_find_elements_filters_by_visible(self):
        gui = self.backend()
        self.frame.children[0].showing = False  # the "OK" button
        found = gui.find_elements(role="push button", visible=False)
        self.assertEqual([e.name for e in found], ["OK"])

    def test_find_elements_name_accepts_a_compiled_regex(self):
        gui = self.backend()
        found = gui.find_elements(name=re.compile("^Ca"))
        self.assertEqual([e.name for e in found], ["Cancel"])

    def test_find_elements_filters_by_description_exact_and_regex(self):
        gui = self.backend()
        exact = gui.find_elements(description="Turn notifications on or off")
        self.assertEqual([e.name for e in exact], ["Enable notifications"])
        pattern = gui.find_elements(description=re.compile("^Turn"))
        self.assertEqual([e.name for e in pattern], ["Enable notifications"])

    def test_find_elements_predicate_receives_a_real_element(self):
        gui = self.backend()
        found = gui.find_elements(role="push button", predicate=lambda e: not e.enabled)
        self.assertEqual([e.name for e in found], ["Cancel"])

    def test_find_elements_combines_filters(self):
        gui = self.backend()
        found = gui.find_elements(role="push button", name="OK", enabled=False)
        self.assertEqual(found, [])

    def test_pid_reports_the_owning_process(self):
        gui = self.backend()
        self.assertEqual(gui.find_element(name="OK").pid, 4242)

    def test_an_unanswered_pid_is_none_rather_than_zero(self):
        # A bridge that does not publish one answers 0, which means "I do
        # not know" -- the same answer as not being asked, and the caller
        # comparing it against a window's pid must not read it as a
        # process id that happens to be zero.
        gui = self.backend()
        self.assertIsNone(gui.find_element(name="Cancel").pid)

    def test_a_bridge_that_raises_leaves_the_pid_unknown(self):
        gui = self.backend()
        element = gui.find_element(name="OK")
        element.node.get_process_id = lambda: (_ for _ in ()).throw(RuntimeError("no"))
        self.assertIsNone(element.pid)

    def test_alive_is_true_for_an_ordinary_live_node(self):
        gui = self.backend()
        self.assertTrue(gui.find_element(name="OK").alive)

    def test_alive_is_false_once_the_node_reports_dead(self):
        # The regression this exists for: every property raises from
        # wherever it is touched once the widget is gone -- an application
        # redraw, a closed dialog -- with nothing to check first.
        gui = self.backend()
        element = gui.find_element(name="OK")
        element.node.dead = True
        self.assertFalse(element.alive)

    def test_alive_is_false_when_the_node_is_fully_reaped(self):
        # Not merely marked dead -- gone from the bus entirely, so even
        # asking raises. That still has to answer False, not propagate.
        self.assertFalse(self.atspi.Element(_RaisesOnDead()).alive)

    def test_options_includes_checkable_and_radio_menu_items(self):
        # A View menu's toggle is a `check menu item` and a format group's
        # entry a `radio menu item`; keyed on the plain `menu item` alone,
        # options() walked straight past both -- a pre-existing gap the
        # Windows review round surfaced. Role.MENU_ITEM_ROLES is the search
        # now, one walk for the three.
        combo = FakeNode(
            role="combo box",
            children=[
                FakeNode(role="menu item", name="Cut"),
                FakeNode(role="check menu item", name="Word Wrap"),
                FakeNode(role="radio menu item", name="Left"),
            ],
        )
        names = [option.name for option in self.atspi.Element(combo).options()]
        self.assertEqual(names, ["Cut", "Word Wrap", "Left"])

    def test_choose_sets_the_text_child_on_an_editable_combo_box(self):
        # Every at-spi2 measured on this fleet -- 2.56 through 2.62.2 --
        # publishes an editable combo's entry as a `text` child, and that is
        # the only selection path: the popup items expose no `click` action
        # and the box implements neither Selection nor Value, so the
        # combovalue fallback has nothing to click. Writing the entry is
        # what a person does, and it lands the same way.
        #
        # The fake carries the EDITABLE state a real entry has, and must:
        # choose() matches the `text`-reported child through
        # `_is_entry_reported_as_text`, which keys on exactly that, rather
        # than writing into any `text`-roled child it finds. That is the
        # narrowing the fix brought on this, the common path -- see the next
        # test for the state it now requires.
        entry = FakeNode(role="text", state_set=("EDITABLE",))
        combo = FakeNode(role="combo box", children=[FakeNode(role="list"), entry])
        self.atspi.Element(combo).choose("Sweden")
        self.assertEqual(entry.text, "Sweden")

    def test_choose_refuses_an_option_an_editable_box_does_not_have(self):
        # Written into the entry, it read as chosen on Linux alone.
        entry = FakeNode(role="text", state_set=("EDITABLE",))
        items = [FakeNode(role="list item", name=n) for n in ("Norway", "Sweden")]
        combo = FakeNode(role="combo box", children=[*items, entry])
        with self.assertRaisesRegex(ElementNotFound, "'Norway', 'Sweden'"):
            self.atspi.Element(combo).choose("Swedn")
        self.assertIsNone(entry.text)
        self.atspi.Element(combo).choose("Sweden")
        self.assertEqual(entry.text, "Sweden")

    def test_choose_writes_the_entry_child_where_at_spi_reports_entry(self):
        # A node whose raw role really is `entry`. No desktop on this fleet
        # has been measured publishing one -- 2.62.2 reports `text` for Qt
        # 6.12, GTK 3.24 and GTK 4.24 alike, and the version story that said
        # otherwise is withdrawn pending measurement (see
        # `_is_entry_reported_as_text`) -- so this pins the spelling the
        # matcher accepts directly rather than a drift anyone has seen.
        #
        # It still has to work: matched on the raw `text` string alone,
        # choose() walked straight past such a node and fell through to the
        # combovalue path, which has nothing to click on Qt.
        entry = FakeNode(role="entry")
        combo = FakeNode(role="combo box", children=[FakeNode(role="list"), entry])
        self.atspi.Element(combo).choose("Sweden")
        self.assertEqual(entry.text, "Sweden")

    def test_choose_declines_a_text_child_that_is_not_editable(self):
        # The narrowing, pinned from the other side. Asking the matcher
        # instead of comparing the raw string also brought the shim's two
        # state conditions with it, so a `text`-roled child is written to
        # only when it carries EDITABLE and lacks MULTI_LINE -- which is
        # exactly the set `Element.role` calls an entry, and is the whole
        # reason the two can no longer disagree.
        #
        # A read-only text display built on the Text interface is the case
        # that must be declined: single-line and `text`-roled, so the old
        # compare wrote the option into it, which types into a widget that
        # is not an entry and silently selects nothing. It falls through to
        # combovalue now.
        display = FakeNode(role="text")
        combo = FakeNode(role="combo box", children=[display])
        self.atspi.Element(combo).choose("Sweden")
        self.assertIsNone(display.text)
        self.assertEqual(combo.combovalue, "Sweden")

    def test_choose_declines_a_multi_line_text_child(self):
        # The other condition: a QTextEdit reports `text` with MULTI_LINE and
        # is not an entry however editable it is, so it is not the child a
        # combo's selection should be written into either.
        area = FakeNode(role="text", state_set=("EDITABLE", "MULTI_LINE"))
        combo = FakeNode(role="combo box", children=[area])
        self.atspi.Element(combo).choose("Sweden")
        self.assertIsNone(area.text)
        self.assertEqual(combo.combovalue, "Sweden")

    def test_choose_falls_back_to_combovalue_without_a_text_child(self):
        # A non-editable combo has no entry, so dogtail's combovalue -- which
        # finds the menu item and clicks it -- is the path that still works
        # where the toolkit publishes menu items with a `click` action.
        combo = FakeNode(role="combo box", children=[FakeNode(role="list")])
        self.atspi.Element(combo).choose("Pro")
        self.assertEqual(combo.combovalue, "Pro")

    def test_an_option_that_is_not_there_raises_this_packages_own_error(self):
        # dogtail's combovalue setter raises its own SearchError, which is not
        # a PyGUITestError -- so this one public call raised a catchable error
        # on Windows and macOS (both ElementNotFound) and an uncatchable
        # dogtail internal on Linux. Seen live choosing a name that was not
        # among a GTK combo's items.
        class _Refusing(FakeNode):
            @property
            def combovalue(self):
                return None

            @combovalue.setter
            def combovalue(self, value):
                raise _DogtailSearchError(f"No match for {value!r}")

        combo = _Refusing(role="combo box", children=[FakeNode(role="list")])
        with self.assertRaises(ElementNotFound) as caught:
            self.atspi.Element(combo).choose("Nope")
        self.assertIn("Nope", str(caught.exception))
        # Chained, so dogtail's own traceback is still reachable.
        self.assertIsInstance(caught.exception.__cause__, _DogtailSearchError)

    def test_an_option_that_is_there_and_refused_is_not_actionable(self):
        # dogtail's combovalue setter finds the item and *then* clicks it, so
        # a failure from it is not necessarily a missing option. Reporting
        # "no option named Beta" for an option plainly listed beside it sent
        # the reader to check their own string instead of the widget that
        # refused the click -- so the diagnosis is kept, as the reason of
        # this package's own error rather than as a leaked dogtail class.
        # Live case: a non-editable Qt combo publishes its items with the
        # popup shut, so the item is found and has no `click` action, and
        # dogtail's `ActionNotSupported` used to come out of a public method
        # where no `except PyGUITestError` could hold it.
        class _Refusing(FakeNode):
            @property
            def combovalue(self):
                return None

            @combovalue.setter
            def combovalue(self, value):
                raise _DogtailSearchError("the item refused its click action")

        combo = _Refusing(
            role="combo box",
            children=[
                FakeNode(name="Alpha", role="menu item"),
                FakeNode(name="Beta", role="menu item"),
            ],
        )
        with self.assertRaises(ElementNotActionable) as caught:
            self.atspi.Element(combo).choose("Beta")
        # The option is named as offered-and-refused, not as missing, and
        # the toolkit's own sentence survives into the message.
        self.assertIn("Beta", str(caught.exception))
        self.assertIn("refused its click action", str(caught.exception))
        self.assertNotIn("no option named", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, _DogtailSearchError)
        # Catchable as this package's own error, which is the whole point.
        self.assertIsInstance(caught.exception, PyGUITestError)

    def test_the_refusal_names_what_the_control_does_offer(self):
        # The method's documented advice is "when the text does not match,
        # options() is what to print" -- so the error prints it rather than
        # leaving the caller to.
        class _Refusing(FakeNode):
            @property
            def combovalue(self):
                return None

            @combovalue.setter
            def combovalue(self, value):
                raise _DogtailSearchError("no match")

        combo = _Refusing(
            role="combo box",
            children=[
                FakeNode(name="Alpha", role="menu item"),
                FakeNode(name="Beta", role="menu item"),
            ],
        )
        with self.assertRaises(ElementNotFound) as caught:
            self.atspi.Element(combo).choose("Gamma")
        self.assertIn("Alpha", str(caught.exception))
        self.assertIn("Beta", str(caught.exception))


class TestWaylandPlacement(AtspiTestCase):
    """Placing a WINDOW-coordinate rectangle: the decoration arithmetic.

    Every number here was measured live before the rule that reproduces
    it was written -- see `_client_inset` for the four cases and where
    each was seen. The fixture tree is built per test rather than taken
    from `build_tree`, because what is under test is the *shape* of a
    toplevel: how big the toolkit says its frame is against how big the
    compositor says the window is, and where the children start.
    """

    def install(self, toplevel, pid=4242):
        """Make `toplevel` the one window of the one application."""
        toplevel._pid = pid
        app = FakeNode("census", "application", [toplevel])
        root = FakeNode("desktop", "desktop frame", [app])
        self.atspi_tree_root = root
        sys.modules["dogtail.tree"].root = root

    def placed(self, source, name="OK"):
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(source)
        button = gui.find_element(name=name)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            return gui.extents(button)

    def _menu_tree(self, toolkit):
        """A frame whose menubar opens a menu: the GTK overlay shape.

        Modeled as GTK3 exposes it live: the menubar's child is the opener
        itself, role `menu` (not `menu item`), and the popup's items hang
        DIRECTLY under that node with no separate popup node and NO
        window-role node between them and the frame. The application
        answers `toolkit` for its toolkit name.
        """
        item = FakeNode("Do Thing", "menu item", position=(6, 6), size=(120, 26))
        opener = FakeNode("Actions", "menu", [item], (8, 30), (66, 26))
        bar = FakeNode("", "menu bar", [opener], (0, 28), (420, 30))
        ok = FakeNode("OK", "push button", position=(8, 70), size=(80, 30))
        frame = FakeNode("census", "frame", [bar, ok], (0, 0), _FIXTURE_FRAME_SIZE)
        self.install(frame)
        app = self.atspi_tree_root.children[0]
        app.get_toolkit_name = lambda: toolkit
        for node in (item, opener, bar, ok, frame):
            node.get_application = lambda app=app: app
        return item

    def test_a_gtk_menu_item_refuses_rather_than_composing_wrong(self):
        # GTK renders the menu as its own surface while hanging it under
        # the opener, and answers the item's "window" rectangle in the
        # OVERLAY's space -- composed against the frame's origin it was
        # measured wrong by the popup's whole offset (GNOME Wayland: a menu
        # item placed above its own window). Refused typed, like COSMIC's
        # two-window listing already forces for its popups.
        self._menu_tree("GTK")
        source = _FakeWindowGeometrySource(4242, (100, 100))
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.placed(source, name="Do Thing")
        self.assertIn("GTK menu", str(caught.exception))
        self.assertIn("accessible action", str(caught.exception))

    def test_a_qt_menu_item_still_composes(self):
        # Qt translates an overlay's coordinates into the frame's own space
        # (measured correct on GNOME and KDE), so only GTK is refused.
        self._menu_tree("Qt")
        source = _FakeWindowGeometrySource(4242, (100, 100))
        self.assertEqual(self.placed(source, name="Do Thing"), (106, 106, 120, 26))

    def test_a_gtk_menubar_opener_is_not_an_overlay(self):
        # The opener itself -- GTK gives the menubar slot role `menu` --
        # sits in the frame's own plane: asked about directly it composes,
        # even though everything hanging UNDER it refuses. Measured live on
        # GNOME, KDE and COSMIC: the wayland capture check aims the opener
        # by its extents center and the menu opens; refusing it broke the
        # check (the role only counts as an ANCESTOR).
        self._menu_tree("GTK")
        source = _FakeWindowGeometrySource(4242, (100, 100))
        self.assertEqual(self.placed(source, name="Actions"), (108, 130, 66, 26))

    def hit(self, x, y):
        """`element_at` on Wayland, scoped to the one window at (100, 100)."""
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (100, 100)))
        self.atspi_tree_root.children[0]._pid = 4242
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            return gui.element_at(x, y, pid=4242)

    def test_an_open_gtk_menu_does_not_answer_for_its_opener(self):
        # The item's rectangle is the popup's own, so it "covers" the opener
        # by coincidence: a recorded click on File was named after an item.
        item = self._menu_tree("GTK")
        item.size = (120, 60)
        self.assertEqual(self.hit(120, 140).name, "Actions")

    def test_an_application_that_hangs_on_the_way_out_of_a_menu_times_out(self):
        item = self._menu_tree("GTK")
        item.size = (120, 60)

        class Wedged(FakeNode):
            wedged = False

            @property
            def roleName(self):
                if Wedged.wedged:
                    time.sleep(999)  # pragma: no cover - abandoned by the bound
                return "menu"

            @roleName.setter
            def roleName(self, value):
                pass

        item.parent.__class__ = Wedged
        gui = self.backend(SessionType.WAYLAND, call_timeout=0.05)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (100, 100)))
        self.atspi_tree_root.children[0]._pid = 4242
        ascent = gui._ascent

        def then_hang(node):
            answer = ascent(node)
            Wedged.wedged = True
            return answer

        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with mock.patch.object(gui, "_ascent", then_hang):
                with self.assertRaises(pyguitest.BackendCallTimeout):
                    gui.element_at(120, 140, pid=4242)

    def test_a_gtk_context_menu_does_not_answer_for_what_it_hangs_under(self):
        item = FakeNode("Paste", "menu item", position=(4, 4), size=(90, 40))
        context = FakeNode("Edit Menu", "menu", [item], (0, 0), (98, 60))
        body = FakeNode("Body", "text", [context], (8, 30), (400, 150))
        frame = FakeNode("census", "frame", [body], (0, 0), _FIXTURE_FRAME_SIZE)
        self.install(frame)
        app = self.atspi_tree_root.children[0]
        app.get_toolkit_name = lambda: "GTK"
        for node in (item, context, body, frame):
            node.get_application = lambda app=app: app
        self.assertEqual(self.hit(120, 140).name, "Body")

    def test_a_qt_menu_item_is_still_hit(self):
        item = self._menu_tree("Qt")
        item.size = (120, 60)
        self.assertEqual(self.hit(120, 140).name, "Do Thing")

    def test_a_widget_beside_the_menubar_still_composes(self):
        # A plain sibling of the menu bar never crosses an overlay at all.
        self._menu_tree("GTK")
        source = _FakeWindowGeometrySource(4242, (100, 100))
        self.assertEqual(self.placed(source, name="OK"), (108, 170, 80, 30))

    def test_a_gtk_context_menu_surface_itself_refuses(self):
        # GTK gives a context menu the same `menu` role as a menubar slot
        # while hanging it under the control it serves -- the parent is
        # what tells them apart. Not under a menu bar, the asked node IS
        # the floating surface, and composing its overlay-local rectangle
        # would be wrong exactly as its items' are.
        item = FakeNode("Paste", "menu item", position=(4, 4), size=(90, 24))
        context = FakeNode("Edit Menu", "menu", [item], (0, 0), (98, 60))
        body = FakeNode("Body", "text", [context], (8, 30), (400, 150))
        frame = FakeNode("census", "frame", [body], (0, 0), _FIXTURE_FRAME_SIZE)
        self.install(frame)
        app = self.atspi_tree_root.children[0]
        app.get_toolkit_name = lambda: "GTK"
        for node in (item, context, body, frame):
            node.get_application = lambda app=app: app
        source = _FakeWindowGeometrySource(4242, (100, 100))
        with self.assertRaises(CapabilityUnsupported):
            self.placed(source, name="Edit Menu")

    def test_a_context_menu_rooted_beside_the_window_refuses_too(self):
        # The shape GTK3 actually uses, measured live on GNOME: a menu
        # attached to a widget is rooted BESIDE the window, as a direct
        # child of the application -- so the asked `menu` meets the
        # application boundary with no parent to decide by, and that is
        # the surface case (only a menu bar above it makes it a slot).
        menu_item = FakeNode("Paste Here", "menu item", position=(4, 4), size=(90, 24))
        context = FakeNode("Context", "menu", [menu_item], (0, 0), (98, 60))
        frame = FakeNode("census", "frame", [], (0, 0), _FIXTURE_FRAME_SIZE)
        self.install(frame)
        app = self.atspi_tree_root.children[0]
        context.parent = app
        app.children.append(context)
        app.get_toolkit_name = lambda: "GTK"
        for node in (menu_item, context, frame):
            node.get_application = lambda app=app: app
        source = _FakeWindowGeometrySource(4242, (100, 100))
        with self.assertRaises(CapabilityUnsupported):
            self.placed(source, name="Context")

    def test_a_gtk_popup_menu_node_itself_refuses(self):
        # A context menu's own node IS the floating surface: its rectangle
        # is the overlay's box in the overlay's space, as unplaceable as
        # its items', so the surface roles count even as the asked node.
        item = FakeNode("Paste", "menu item", position=(4, 4), size=(90, 24))
        popup = FakeNode("Context", "popup menu", [item], (0, 0), (98, 60))
        body = FakeNode("Body", "text", [popup], (8, 30), (400, 150))
        frame = FakeNode("census", "frame", [body], (0, 0), _FIXTURE_FRAME_SIZE)
        self.install(frame)
        app = self.atspi_tree_root.children[0]
        app.get_toolkit_name = lambda: "GTK"
        for node in (item, popup, body, frame):
            node.get_application = lambda app=app: app
        source = _FakeWindowGeometrySource(4242, (100, 100))
        with self.assertRaises(CapabilityUnsupported):
            self.placed(source, name="Context")

    def test_an_unknowable_toolkit_keeps_the_composed_answer(self):
        # "Cannot tell" must not become "refuse": a node whose application
        # will not name its toolkit composes exactly as before.
        item = self._menu_tree("GTK")
        for node in [item]:
            node.get_application = lambda: None
        source = _FakeWindowGeometrySource(4242, (100, 100))
        self.assertEqual(self.placed(source, name="Do Thing"), (106, 106, 120, 26))

    def test_a_client_side_shadow_is_read_off_the_children(self):
        # GNOME, GTK3, Adwaita: the toolkit's frame is 472x289 for a window
        # the compositor places as 420x237 at (750, 438), the 52px being
        # the drop shadow GTK draws around a CSD window; the titlebar
        # starts at (26, 23) and the content below it at (34, 68). The
        # button at (34, 93) in the frame was measured at (758, 508) on
        # screen -- and 750 - 26 + 34 = 758, 438 - 23 + 93 = 508.
        button = FakeNode("OK", "push button", position=(34, 93), size=(80, 30))
        titlebar = FakeNode("", "panel", position=(26, 23), size=(420, 37))
        content = FakeNode("", "panel", [button], position=(34, 68), size=(404, 150))
        frame = FakeNode("Census", "frame", [titlebar, content], (0, 0), (472, 289))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (750, 438), size=(420, 237))
        self.assertEqual(self.placed(source), (758, 508, 80, 30))

    def test_a_server_side_border_is_split_and_the_rest_is_titlebar(self):
        # GNOME, Qt: the compositor's window is 422x240 for a 420x200
        # frame -- Mutter's own titlebar and 1px border around a client
        # that draws neither. The border splits 1/1 between the sides and
        # the remaining 39 is the titlebar, so the client's origin sits at
        # (430, 335) inside the (429, 296) window; the button at (9, 165)
        # was measured at (439, 500).
        button = FakeNode("OK", "push button", position=(9, 165), size=(80, 30))
        frame = FakeNode("Census", "frame", [button], (0, 0), (420, 200))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (429, 296), size=(422, 240))
        self.assertEqual(self.placed(source), (439, 500, 80, 30))

    def test_a_titlebar_alone_insets_only_the_vertical_axis(self):
        # KDE Breeze, every toolkit: 420x228 placed for a 420x200 frame,
        # no side border at all, so the full 28 is titlebar and the
        # horizontal axis is left exactly where the compositor put it.
        # GTK3's button at (8, 33) was measured at (438, 324).
        button = FakeNode("OK", "push button", position=(8, 33), size=(80, 30))
        frame = FakeNode("Census", "frame", [button], (0, 0), (420, 200))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (430, 263), size=(420, 228))
        self.assertEqual(self.placed(source), (438, 324, 80, 30))

    def test_a_window_the_compositor_and_toolkit_agree_on_is_added_as_is(self):
        # GTK4 on GNOME: 420x200 on both sides, every element at (0, 0) on
        # screen and at its real offset in the window -- nothing to inset,
        # the window's position is the whole correction.
        button = FakeNode("OK", "push button", position=(8, 71), size=(80, 30))
        frame = FakeNode("Census", "frame", [button], (0, 0), (420, 200))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (750, 456), size=(420, 200))
        self.assertEqual(self.placed(source), (758, 527, 80, 30))

    def test_a_shadow_margin_is_clamped_to_half_the_size_difference(self):
        # The children start 100px in, but the frame is only 60px bigger
        # than the window on each axis: a margin wider than the shadow's
        # near side is not a shadow, it is content laid out with padding.
        # A shadow is symmetric or offset downward, never toward the
        # top-left, so the near side is at most half the difference -- 30.
        button = FakeNode("OK", "push button", position=(100, 100), size=(80, 30))
        frame = FakeNode("Census", "frame", [button], (0, 0), (480, 260))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (500, 400), size=(420, 200))
        self.assertEqual(self.placed(source), (570, 470, 80, 30))

    def test_an_assistant_whose_header_has_no_rectangle_is_bounded_by_half(self):
        # KaOS, niri, GTK 3.24: a GtkAssistant's frame is 335x209 for the
        # 283x157 window niri places at (82, 322) -- the 52px CSD shadow
        # again -- but its header panel reports no rectangle, so the first
        # child with one is the page's own content at (46, 80). Taken as
        # the margin that put the button 30px too high (measured by a
        # click sweep: placed centre (203, 367), real (203, 397)); bounded
        # by half the difference the button lands at (102, 376), 4px from
        # where Adwaita's real (26, 23) margin would put it.
        button = FakeNode(
            "Assistant Button", "push button", position=(46, 80), size=(243, 34)
        )
        page = FakeNode("", "filler", [button], position=(46, 80), size=(243, 34))
        actions = FakeNode("", "filler", position=(141, 140), size=(162, 34))
        header = FakeNode("", "panel", component=False)
        frame = FakeNode("", "frame", [page, actions, header], (0, 0), (335, 209))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (82, 322), size=(283, 157))
        self.assertEqual(
            self.placed(source, name="Assistant Button"), (102, 376, 243, 34)
        )

    def test_a_shadow_no_child_measures_is_taken_as_symmetric(self):
        # The frame's direct child has no rectangle to read a margin off
        # (no Component interface), so the 60px difference is split
        # evenly: the origin is 30 inside the compositor's corner.
        button = FakeNode("OK", "push button", position=(100, 100), size=(80, 30))
        holder = FakeNode("", "panel", [button], component=False)
        frame = FakeNode("Census", "frame", [holder], (0, 0), (480, 260))
        self.install(frame)
        source = _FakeWindowGeometrySource(4242, (500, 400), size=(420, 200))
        self.assertEqual(self.placed(source), (570, 470, 80, 30))

    def test_a_toolkit_told_about_its_titlebar_needs_no_inset(self):
        # GTK3 under X11 (Mint, Cinnamon): the frame reports itself as
        # (0, -37, 420, 237) in WINDOW coordinates against a 420x200 client
        # window the x11 backend lists at (40, 97) -- the toolkit was told
        # about the 37px titlebar and put its WINDOW origin on the client's
        # corner already. The size difference is the titlebar, not a
        # shadow, and the origin says so; a shadow probe here would have
        # read the children's padding as an inset and shifted everything.
        gui = self.backend(SessionType.WAYLAND)
        frame = FakeNode("Census", "frame", [], (40, 97), (420, 237))
        self.assertEqual(
            gui._client_inset(frame, (0, -37, 420, 237), (40, 97, 420, 200)), (0, 0)
        )

    def test_a_dialog_whose_role_is_not_a_window_role_is_still_a_window(self):
        # AT-SPI hangs every toplevel straight off its application, so a
        # control under an application's direct child has that child for
        # its window whatever role the toolkit gave it -- a GTK3 `file
        # chooser` and an `alert` before they were in WINDOW_ROLES, or a
        # role no toolkit has published yet.
        button = FakeNode("OK", "push button", position=(8, 33), size=(80, 30))
        toplevel = FakeNode("Census", "custom toplevel", [button], (0, 0), (420, 200))
        self.install(toplevel)
        source = _FakeWindowGeometrySource(4242, (100, 100), size=(420, 200))
        self.assertEqual(self.placed(source), (108, 133, 80, 30))

    def test_a_file_chooser_is_placed_by_its_own_listing_not_the_main_window(self):
        # KDE, GTK3: a Save dialog 1186x963 in the toolkit's reckoning
        # (CSD shadow again, content at (45, 45)) over a main window of
        # 420x200; the x11 backend lists both under one pid, main window
        # first. The chooser's 1096x873 listing at (92, 0) is the only one
        # within a decoration of its size, so its Cancel button at
        # (45, 96) lands at (92, 51) rather than somewhere in the main
        # window.
        ok = FakeNode("OK", "push button", position=(8, 33), size=(80, 30))
        main = FakeNode("Census", "frame", [ok], (0, 0), (420, 200))
        cancel = FakeNode("Cancel", "push button", position=(45, 96), size=(80, 30))
        header = FakeNode("", "panel", position=(45, 45), size=(1096, 40))
        chooser = FakeNode(
            "Save", "file chooser", [header, cancel], (0, 0), (1186, 963)
        )
        chooser._pid = 4242
        self.install(main)
        self.atspi_tree_root.children[0].children.append(chooser)
        chooser.parent = self.atspi_tree_root.children[0]
        source = _FakeManyWindowsGeometrySource(
            4242, [(430, 263), (92, 0)], sizes=[(420, 228), (1096, 873)]
        )
        self.assertEqual(self.placed(source, name="Cancel"), (92, 51, 80, 30))
        self.assertEqual(self.placed(source, name="OK"), (438, 324, 80, 30))

    def test_the_listing_closest_in_size_outranks_the_first_listed(self):
        # Two toplevels, one pid, no titles to go on: the one the frame's
        # size fits is the frame, wherever the source listed it.
        button = FakeNode("OK", "push button", position=(8, 33), size=(80, 30))
        frame = FakeNode("Census", "frame", [button], (0, 0), (420, 200))
        self.install(frame)
        source = _FakeManyWindowsGeometrySource(
            4242, [(300, 300), (100, 100)], sizes=[(300, 120), (420, 200)]
        )
        self.assertEqual(self.placed(source), (108, 133, 80, 30))

    def test_the_listing_with_the_frames_own_title_outranks_the_rest(self):
        # Measured on GNOME, KDE and COSMIC before the ranking existed: a
        # dialog's controls placed by the main window's position, hundreds
        # of pixels off. Same size on both listings here, so only the
        # title can tell them apart.
        self.frame._pid = 4242
        source = _FakeManyWindowsGeometrySource(
            4242, [(300, 300), (0, 32)], titles=["Preferences", "Document - Editor"]
        )
        self.assertEqual(self.placed(source), (10, 52, 80, 30))

    def test_a_nameless_frame_ranks_its_untitled_listing_over_the_main_window(self):
        # Debian GNOME, GTK3: a GtkAssistant the application never titled,
        # 461x185 in the toolkit's reckoning (Mutter's 52px CSD shadow
        # around a 409x133 window the compositor lists at (436, 332), title
        # ""), with the application's main window 'Census gtk3' listed
        # first as 420x237 at (430, 298). Both listings are within a
        # decoration of the frame's size, and the main window's misfit
        # (41 + 52) is the *smaller* one, so by size alone it won: the
        # button at (46, 90) was placed at (450, 440), from the main
        # window's corner, where it sat at (456, 399) -- 436 - 26 + 46 and
        # 332 - 23 + 90, the shadow margin read off the titlebar at
        # (26, 23). An empty name matches an empty title: the assistant's
        # own listing ranks first, as a named frame's titled one would.
        button = FakeNode("OK", "push button", position=(46, 90), size=(369, 34))
        titlebar = FakeNode("", "panel", position=(26, 23), size=(409, 47))
        frame = FakeNode("", "frame", [button, titlebar], (0, 0), (461, 185))
        self.install(frame)
        source = _FakeManyWindowsGeometrySource(
            4242,
            [(430, 298), (436, 332)],
            titles=["Census gtk3", ""],
            sizes=[(420, 237), (409, 133)],
        )
        self.assertEqual(self.placed(source), (456, 399, 369, 34))

    def test_a_listing_wider_but_shorter_than_the_frame_is_not_a_candidate(self):
        # The same assistant with its own listing missing -- as it was on
        # every X11 box while the x11 backend dropped untitled windows. The
        # main window is within `_MAX_DECORATION` on both axes, but 41
        # narrower and 52 taller than the frame: decoration makes a window
        # larger than its content on both axes or smaller on both, never
        # one of each, so this is another toplevel and not a place to put
        # the frame. Refused, rather than placed 41 pixels into the wrong
        # window.
        button = FakeNode("OK", "push button", position=(46, 90), size=(369, 34))
        titlebar = FakeNode("", "panel", position=(26, 23), size=(409, 47))
        frame = FakeNode("", "frame", [button, titlebar], (0, 0), (461, 185))
        self.install(frame)
        source = _FakeManyWindowsGeometrySource(
            4242, [(430, 298)], titles=["Census gtk3"], sizes=[(420, 237)]
        )
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.placed(source)
        self.assertIn("window-relative", str(caught.exception))

    def test_a_nameless_frame_matches_no_title_on_a_source_without_pids(self):
        # The fallback for a source that lists no pid at all (COSMIC's
        # toplevel protocol has none) still needs a title to go on: an
        # empty name must not match every untitled window on the desktop.
        # Refused, the same as any frame that source cannot identify.
        button = FakeNode("OK", "push button", position=(8, 33), size=(80, 30))
        frame = FakeNode("", "frame", [button], (0, 0), (420, 200))
        self.install(frame)
        source = _FakeTitleOnlyGeometrySource("", (100, 100), size=(420, 200))
        with self.assertRaises(CapabilityUnsupported):
            self.placed(source)

    def test_a_listing_of_an_implausible_size_is_not_a_place_to_put_it(self):
        # The source lists the pid, but only a window nowhere near the
        # frame's size -- another of the application's toplevels. Refused
        # with the Wayland reason, the same as if nothing were listed, not
        # placed into the wrong window.
        self.frame._pid = 4242
        source = _FakeWindowGeometrySource(4242, (0, 32), size=(1280, 768))
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.placed(source)
        self.assertIn("window-relative", str(caught.exception))
        self.assertIn("is_window_viewable", str(caught.exception))

    def test_a_window_moved_between_calls_is_followed(self):
        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        source = _FakeWindowGeometrySource(4242, (0, 32))
        gui.set_window_geometry_source(source)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 52, 80, 30))
            source._offset = (400, 300)
            self.assertEqual(gui.extents(button), (410, 320, 80, 30))

    def test_a_node_outside_any_application_has_no_window(self):
        gui = self.backend(SessionType.WAYLAND)
        root = sys.modules["dogtail.tree"].root
        self.assertIsNone(gui._window_frame(root))
        self.assertIsNone(gui._window_frame(root.children[0]))
        self.assertIs(gui._window_frame(self.button), self.frame)


class TestAppCoordsTrustworthy(AtspiTestCase):
    """A toolkit that does not know where its window is, among ones that do.

    GTK4, confirmed live on every desktop: every element it owns answers
    (0, 0) in screen coordinates, frame and deeply nested child alike, on
    X11 exactly as on Wayland. And any native Wayland client does the same
    in a session this backend classifies as XWayland (`DISPLAY` and
    `WAYLAND_DISPLAY` both set -- KDE Plasma, a GNOME terminal), where Qt
    and GTK3 X11 clients in the same session report real positions.
    `_screen_coords_trustworthy` alone says "yes" to all of them, because
    the session is not Wayland; this is the narrower, per-application check
    that still catches them -- and what it does with a catch is not refuse
    the element but place it, the same way a Wayland session places every
    element: by its own WINDOW-coordinate rectangle, which every toolkit
    measured fills in truthfully, plus its toplevel's real position from
    the sibling backend.

    The fixture frame sits at (0, 0) and, unless a test says otherwise,
    answers the same rectangle in WINDOW coordinates: the signature of a
    toolkit never told where it is. A toolkit that *has* been told puts its
    WINDOW origin on the client window -- `window_position=(0, -37)` is
    GTK3 under X11 with a 37px titlebar, measured -- and is believed on
    that alone, without the sibling backend being asked. The sibling's
    listing decides only the remaining shape, a frame answering one and the
    same rectangle for both coordinate types *away* from the origin, and
    the tests of that path set `position` and `window_position` alike.
    """

    def test_a_toolkit_that_knows_its_screen_position_is_trusted(self):
        # The frame's WINDOW rectangle differs from its screen one -- a
        # toolkit that has been told where it is. extents() answers the
        # raw screen rectangle, unmodified, and the verdict is remembered;
        # the sibling backend's listing is never consulted (it lists the
        # window at the far side of the screen here, and that changes
        # nothing).
        self.frame._pid = 4242
        self.frame.window_position = (0, -37)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (900, 700)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: True})

    def test_a_small_decoration_offset_is_within_tolerance(self):
        # A window manager's own titlebar/border can genuinely separate
        # what AT-SPI calls the frame from what the WM calls the window by
        # a few tens of pixels -- real, and not the bug this is for. The
        # frame answers the same rectangle for both coordinate types, off
        # the origin, so the listing is what decides.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (3, 28)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: True})

    def test_a_toolkit_that_knows_nothing_of_the_screen_is_placed(self):
        # The measured GTK4 shape: the frame answers (0, 0) in both
        # coordinate spaces, so the verdict needs no listing to compare
        # against -- and the geometry source says the window is really at
        # (200, 150). The button's own rectangle is good *within its
        # window*, so the answer is that rectangle placed there, not a
        # refusal.
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (200, 150)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (210, 170, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_a_window_genuinely_at_the_origin_is_answered_identically(self):
        # The one shape the (0, 0)-in-both-spaces rule cannot tell from
        # GTK4: an undecorated window really sitting at the screen's
        # corner, whose WINDOW and SCREEN answers coincide for that reason.
        # It is "placed" rather than trusted, and the placement is the same
        # number the raw answer would have been -- the sibling backend
        # confirms the window is at (0, 0), and that is what gets added.
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 0)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_a_placed_application_with_no_plausible_window_is_refused(self):
        # Placed, but nothing to place against: the source lists a window
        # for the pid whose size is nowhere near the frame's own -- one of
        # the application's *other* toplevels -- so there is no position
        # to add. The element is refused with the reason, not answered
        # with the wrong window's corner, and not None either, which would
        # read as "the element has no rectangle".
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeWindowGeometrySource(4242, (200, 150), size=(1280, 768))
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(CapabilityUnsupported) as caught:
                gui.extents(button)
        self.assertIn("do not agree", str(caught.exception))
        self.assertIn("plausible size", str(caught.exception))
        self.assertIn("accessible action", str(caught.exception))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_no_geometry_source_leaves_x11_exactly_as_before(self):
        # The common case: no sibling backend offers WINDOW_GEOMETRY at
        # all, so there is nothing to check against, and every existing
        # X11 behaviour (the whole rest of this test file) must be
        # completely unaffected by this feature's existence.
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))

    def test_no_geometry_source_under_xwayland_refuses_a_native_client(self):
        # `backend="atspi"` alone, on a desktop with both displays: a native
        # client's (0, 0) frame condemns it without any listing, and with
        # nothing to place it by its window-relative numbers must not go out
        # as screen ones.
        self.frame._pid = 4242
        gui = self.backend(SessionType.XWAYLAND)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(CapabilityUnsupported) as caught:
                gui.extents(button)
            self.assertIsNone(gui.element_at(15, 25))
        self.assertIn("no backend that could say", str(caught.exception))
        # Refused, but not latched: identical rectangles are the one
        # signature an honest undecorated X11 window AT the origin shares
        # with a native client, and it sheds it the moment it moves -- so
        # the verdict is re-asked per call rather than cached, and the same
        # window away from the origin tells its two rectangles apart and
        # geometry starts working. A cached False held it refused for the
        # whole session.
        self.assertEqual(gui._app_coords_verified, {})
        self.frame.window_position = (0, -37)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: True})

    def test_no_geometry_source_under_xwayland_believes_an_x11_client(self):
        self.frame._pid = 4242
        self.frame.window_position = (0, -37)
        gui = self.backend(SessionType.XWAYLAND)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))

    def test_the_sibling_backend_is_asked_only_once_per_application(self):
        # The shape that needs the listing: one rectangle for both
        # coordinate types, off the origin.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        source = _FakeWindowGeometrySource(4242, (0, 0))
        calls = []
        real_windows = source.windows

        def counted_windows():
            calls.append(1)
            return real_windows()

        source.windows = counted_windows
        gui.set_window_geometry_source(source)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            gui.extents(button)
            gui.extents(self.atspi.Element(self.frame))
            gui.extents(button)
        self.assertEqual(
            len(calls),
            1,
            "the verdict is a fact about the application and must be "
            "cached, not re-verified on every element inside it",
        )

    def test_a_placed_application_is_placed_afresh_on_every_call(self):
        # The verdict is a fact about the application; the window's
        # position is not, it moves. A placed application asks the sibling
        # backend where its window is on every extents(), so a window
        # dragged between two calls is followed rather than remembered.
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        source = _FakeWindowGeometrySource(4242, (200, 150))
        gui.set_window_geometry_source(source)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (210, 170, 80, 30))
            source._offset = (300, 350)
            self.assertEqual(gui.extents(button), (310, 370, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_a_dialog_is_checked_against_its_own_window_not_the_first_listed(self):
        # An application with several toplevels is listed several times by
        # the sibling backend, all under one pid, and pid cannot say which
        # of them the frame being checked is. The source here lists the
        # main window first, at (300, 300); the fixture frame -- standing
        # in for a dialog genuinely at (5, 5), answering that for both
        # coordinate types so the listing is what decides -- must match the
        # second listing rather than be condemned by the first, or every
        # dialog that opens more than 50px from its main window would mark
        # its whole application untrustworthy for the rest of the session.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(4242, [(300, 300), (0, 0)])
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: True})

    def test_a_screen_answer_matching_no_listed_window_is_placed_by_the_best(self):
        # Not a measured toolkit -- every real one caught so far answers
        # (0, 0) and is caught by the rule above before any listing is
        # read -- but the check's own contract: a frame answering one and
        # the same rectangle for both coordinate types, off the origin and
        # near none of its application's listed windows, is not believed,
        # and its WINDOW rectangle (good: the toolkit's own) is placed by
        # the best listing. Best has to *be* best: the second listing is
        # the frame's own size and the first is a decoration off it, so the
        # ranking separates them and the frame's own (5, 5) is where its
        # content starts inside the window it picked.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(
                4242,
                [(300, 300), (120, 640)],
                sizes=[
                    (_FIXTURE_FRAME_SIZE[0] - 20, _FIXTURE_FRAME_SIZE[1] - 20),
                    _FIXTURE_FRAME_SIZE,
                ],
            )
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (125, 655, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_two_listings_the_ranking_cannot_separate_place_nothing(self):
        # The same frame against two windows the ranking has nothing left
        # to choose between: both exactly its size, neither carrying its
        # name, at different positions. Taking the first is a coin flip
        # between two windows -- and worse than a coin flip for a scoped
        # hit test, where both of the application's frames then claim to
        # have been placed by that one window and `_on_top` reads two hits
        # as one. The element has a good window-relative rectangle and
        # nothing to add to it, which is what the refusal says.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(4242, [(300, 300), (120, 640)])
        )
        button = gui.find_element(name="OK")
        with (
            mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}),
            self.assertRaises(CapabilityUnsupported) as refusal,
        ):
            gui.extents(button)
        self.assertIn("cannot tell apart", str(refusal.exception))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_a_tie_at_one_rectangle_places_the_frame_as_before(self):
        # Two listings at the *same* rectangle -- a dialog sized and placed
        # exactly over its parent -- are a tie the ranking cannot break
        # either, and there is nothing to refuse: both place the frame
        # identically. Which of the two the hit test is really in is
        # `_on_top`'s question, held against the source's own stacking.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(4242, [(300, 300), (300, 300)])
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (305, 315, 80, 30))

    def test_a_toolkit_that_tells_the_two_coordinate_types_apart_is_believed(self):
        # GhostBSD, marco, GTK3: an untitled GtkAssistant's frame at
        # (379, 306) on screen and (0, -37) in WINDOW coordinates, with the
        # compositor's listing holding only the application's main window
        # -- the assistant itself was not listed, the x11 backend then
        # dropping untitled windows. The main window was plausibly sized
        # (within a decoration of the assistant's on both axes, in the same
        # direction) and 337 pixels away, so the listing check condemned
        # the application, cached the verdict, and placed the assistant's
        # button by the main window: (139, 113) for a button at (401, 359).
        # A toolkit can only answer the two types differently by
        # subtracting an origin it was told, so the listing is not consulted
        # at all: the screen answer stands, and the verdict is remembered.
        self.frame._pid = 4242
        self.frame.position = (379, 306)
        self.frame.size = (266, 159)
        self.frame.window_position = (0, -37)
        self.button.position = (401, 359)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeWindowGeometrySource(4242, (42, 93), size=(420, 200))
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (401, 359, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: True})

    def test_the_listing_with_the_frames_own_title_outranks_the_rest(self):
        # Several toplevels, one pid, every one the frame's size: the
        # listing whose title is the frame's own name is the one the frame
        # is, wherever the source put it in its order.
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(
                4242,
                [(300, 300), (200, 150)],
                titles=["Preferences", "Document - Editor"],
            )
        )
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (210, 170, 80, 30))

    def test_an_application_the_sibling_does_not_list_yet_is_not_cached(self):
        # Trusted for now, not for the session: a window the sibling
        # backend has not listed yet (still being mapped when an
        # `element_at` sweep passed over it) offers nothing to compare
        # against. Caching that as a verdict would let one sweep's timing
        # decide every later extents() on the application -- so the moment
        # the sibling does list it, at a position the frame's own answer
        # disagrees with, the disagreement must still be caught, and from
        # then on the element is placed by the listing (the frame's own
        # (5, 5) is where its content starts inside the listed window, so
        # the listing's (200, 150) places the button at (205, 165)). The
        # frame answers one rectangle for both coordinate types, off the
        # origin: the one shape whose verdict needs the listing at all.
        self.frame._pid = 4242
        self.frame.position = (5, 5)
        self.frame.window_position = (5, 5)
        gui = self.backend(SessionType.X11)
        source = _FakeWindowGeometrySource(0, (200, 150))
        gui.set_window_geometry_source(source)
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(button), (10, 20, 80, 30))
            self.assertEqual(gui._app_coords_verified, {})
            source._pid = 4242
            self.assertEqual(gui.extents(button), (205, 165, 80, 30))
        self.assertEqual(gui._app_coords_verified, {4242: False})

    def test_element_at_asks_an_untrusted_toplevel_in_its_own_coordinates(self):
        # The hit test asks every application; one whose screen rectangles
        # cannot be believed is not passed over but asked in WINDOW
        # coordinates, with the point moved into them by the window's real
        # position. The GTK4 shape throughout: every node answers (0, 0)
        # on screen and its real offset within the window. Measured for
        # the caller that needs it -- the recorder's X11 capture resolving
        # a click on a GTK4 window, which before this found nothing.
        self.frame._pid = 4242
        self.button.position = (0, 0)
        self.button.window_position = (10, 20)
        cancel = self.frame.children[1]
        cancel.position = (0, 0)
        cancel.window_position = (110, 20)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (200, 150)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(220, 180).name, "OK")
            self.assertEqual(gui.element_at(320, 180).name, "Cancel")
            # The point the toolkit *claims* every element is at, where
            # nothing of this window really is.
            self.assertIsNone(gui.element_at(20, 30))

    def test_element_at_on_x11_accepts_and_ignores_a_pid(self):
        # The `Session` contract: where screen coordinates are trustworthy
        # the pid is accepted and ignored, so a caller that resolved the
        # window itself checks against what is really at the point. A pid
        # that matches no process must not turn the sweep into an empty
        # one, and a matching pid must not narrow it either.
        self.frame._pid = 4242
        self.button.position = (0, 0)
        self.button.window_position = (10, 20)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (200, 150)))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(220, 180, pid=9999).name, "OK")
            self.assertEqual(gui.element_at(220, 180, pid=4242).name, "OK")

    def test_element_at_on_x11_keeps_two_placed_windows_the_source_cannot_rank(self):
        # Two GTK4-shaped toplevels of one process, both placed by the
        # source, both covering the point, and a source with no `window_at`:
        # the unscoped lookup answers by specificity as it always has -- the
        # rear window's 20x20 button beats the dialog's 280x180 panel --
        # rather than answering None because a stacking question it never
        # used to ask went unanswered. The scoped Wayland lookup refuses the
        # same guess; this one was never promised the window on top.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(4242, offsets, sizes=sizes)
        )
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "Hidden")

    def test_element_at_on_x11_follows_a_source_that_can_rank_two_placed_windows(self):
        # The same two windows with a source that can say the dialog is on
        # top: the unscoped lookup takes that answer over specificity, as
        # it did before, so wiring stacking in still improves on the guess
        # where it can.
        offsets, sizes = self._open_a_dialog_over_the_main_window()
        source = _FakeStackingGeometrySource(4242, offsets, top=1, sizes=sizes)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "Files")
        self.assertEqual(source.asked_at, [(150, 150)])

    def test_element_at_keeps_specificity_for_trustworthy_windows_unranked(self):
        # The Qt-shaped counterpart of the two tests above: both toplevels'
        # own coordinates are trustworthy, so `_hits_in` never calls
        # `_placement` for either and both would stay unplaced without
        # `_resolve_placements` stepping in once more than one hit covers
        # the point. With no `window_at` to ask, specificity still
        # decides, exactly as it did before `_resolve_placements` existed.
        offsets, sizes = self._open_a_qt_dialog_over_the_main_window()
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeManyWindowsGeometrySource(4242, offsets, sizes=sizes)
        )
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "Hidden")

    def test_element_at_on_x11_follows_stacking_for_trustworthy_windows_too(self):
        # What `_resolve_placements` pins: two toplevels whose trustworthy
        # coordinates let them skip `_placement` in `_hits_in` used to
        # leave `_on_top` with nothing to rank them by, so the rear
        # window's smaller button always beat the dialog genuinely on top
        # of it -- the gap the GTK4-shaped pair above never covers, since
        # untrustworthy frames reach `_placement` anyway. With a source
        # that can say the dialog is on top, its panel wins even though
        # its rectangle is the larger one.
        offsets, sizes = self._open_a_qt_dialog_over_the_main_window()
        source = _FakeStackingGeometrySource(4242, offsets, top=1, sizes=sizes)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "Files")
        self.assertEqual(source.asked_at, [(150, 150)])

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_prefers_an_open_popup_the_frame_cannot_see_into(self):
        # The bug measured live, and the reason the two tests above are not
        # enough on their own: a Qt popup menu is not a second toplevel at
        # all -- AT-SPI nests its items under the menu item that opened it,
        # inside the one frame, so `_hits_in`'s per-toplevel loop never sees
        # it as something to place or rank in the first place. The frame's
        # own `getAccessibleAtPoint` -- what `_descend` trusts -- cannot see
        # into that popup's separate native window either, so it answers
        # whatever sits on its own surface at the same point: here, a
        # toolbar combo box the menu is open on top of. `_open_overlay_at`
        # is the fix -- a SHOWING popup/menu/tooltip covering the point
        # overrides that answer, found via the same Collection query
        # `find_elements` already uses, gated on the real Atspi typelib the
        # role mapping needs.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        combo = FakeNode("100%", "combo box", position=(140, 140), size=(20, 20))
        combo.parent = self.frame
        self.frame.children.append(combo)
        item = FakeNode(
            "Message Boxes",
            "menu item",
            position=(130, 130),
            size=(80, 60),
            state_set=("SHOWING",),
        )
        item.parent = self.frame
        self.frame.children.append(item)
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [item]
        gui = self.backend(SessionType.X11)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "Message Boxes")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_ignores_a_popup_that_is_not_open(self):
        # The same shape, popup not open (no SHOWING state, the way an
        # unopened menu's own item reports itself): the frame's own answer
        # stands, exactly as it did before `_open_overlay_at` existed.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        combo = FakeNode("100%", "combo box", position=(140, 140), size=(20, 20))
        combo.parent = self.frame
        self.frame.children.append(combo)
        item = FakeNode(
            "Message Boxes",
            "menu item",
            position=(130, 130),
            size=(80, 60),
        )
        item.parent = self.frame
        self.frame.children.append(item)
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [item]
        gui = self.backend(SessionType.X11)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "100%")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_overlay_query_timeout_is_not_swallowed(self):
        # A wedge during the overlay's own Collection query must raise, not
        # be read as "no overlay" and let element_at answer the widget
        # behind the open popup -- the invariant the rest of this module
        # keeps, that a timeout never makes a wedged application look
        # healthy. The overlay query asks `propagate_timeout=True` for
        # exactly this; the combo box underneath is what a swallowed
        # timeout would wrongly hand back.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        combo = FakeNode("100%", "combo box", position=(140, 140), size=(20, 20))
        combo.parent = self.frame
        self.frame.children.append(combo)
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]

        def _hang(rule, order, count, traverse):
            import time

            time.sleep(999)  # pragma: no cover - never returns within the budget
            return []

        self.frame.get_matches = _hang
        gui = self.backend(SessionType.X11, call_timeout=0.05)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            with self.assertRaises(pyguitest.BackendCallTimeout):
                gui.element_at(150, 150)

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_one_unmappable_overlay_role_does_not_kill_popup_detection(self):
        # `_atspi_role_ids` bailed to None the moment ANY requested role had
        # no Atspi.Role member, and a None from the overlay's Collection
        # query reads as "no overlay" -- so one unmappable role in
        # _OVERLAY_ROLES (a build without TOOL_TIP, say) would silently
        # disable popup detection wholesale, answering the widget behind
        # every open menu. The roles that do map must still be queried.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        combo = FakeNode("100%", "combo box", position=(140, 140), size=(20, 20))
        combo.parent = self.frame
        self.frame.children.append(combo)
        item = FakeNode(
            "Message Boxes",
            "menu item",
            position=(130, 130),
            size=(80, 60),
            state_set=("SHOWING",),
        )
        item.parent = self.frame
        self.frame.children.append(item)
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [item]
        gui = self.backend(SessionType.X11)
        widened = (*self.atspi._OVERLAY_ROLES, "no such role")
        with mock.patch.object(self.atspi, "_OVERLAY_ROLES", widened):
            with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
                self.assertEqual(gui.element_at(150, 150).name, "Message Boxes")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_open_popup_wins_a_second_window_stacked_over_its_owner(self):
        # The PR #87 multi-window case the single-frame tests miss: an open
        # popup is an override-redirect native window the WM does not list,
        # so `window_at` cannot see it and names whatever managed window is
        # topmost -- here the "Save As" dialog (`top=1`) stacked over the
        # popup's own owner, the main window. Without the overlay-wins rule
        # `_on_top` would drop the visible popup (its listing is the owner
        # frame, not the named top window) and answer the dialog's "Files"
        # panel. The popup is drawn above every window the source can rank,
        # so it must win outright -- the same answer UIA's ElementFromPoint
        # and the macOS front-most hit test already give. The owner frame's
        # open overlay is a distinct "Input Dialogs", reachable only through
        # the Collection query (not the frame's own point tree), so which
        # one wins is unambiguous.
        offsets, sizes = self._open_a_qt_dialog_over_the_main_window()
        overlay_item = FakeNode(
            "Input Dialogs",
            "menu item",
            position=(130, 130),
            size=(90, 60),
            state_set=("SHOWING",),
        )
        overlay_item.parent = self.frame
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [overlay_item]
        source = _FakeStackingGeometrySource(4242, offsets, top=1, sizes=sizes)
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(source)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "Input Dialogs")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_keeps_the_frame_hit_when_the_popup_closes_mid_descent(self):
        # A popup found open but closed before its own descent raises an
        # ordinary read from `getAccessibleAtPoint` (dead node, not
        # AttributeError), which `_descend` does not catch. That must fall
        # back to the frame's own answer, not take the whole frame down with
        # it and leave a single-frame lookup with None. The combo underneath
        # is the frame's own answer the guard must preserve.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        combo = FakeNode("100%", "combo box", position=(140, 140), size=(20, 20))
        combo.parent = self.frame
        self.frame.children.append(combo)

        class _PopupGoneComponent(FakeComponent):
            def getAccessibleAtPoint(self, x, y, coord_type):
                raise RuntimeError("popup closed between selection and descent")

        class _PopupGoneNode(FakeNode):
            def queryComponent(self):
                return _PopupGoneComponent(self)

        gone = _PopupGoneNode(
            "Message Boxes",
            "menu item",
            position=(130, 130),
            size=(90, 60),
            state_set=("SHOWING",),
        )
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [gone]
        gui = self.backend(SessionType.X11)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 150).name, "100%")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_finds_a_popup_overhanging_its_owner(self):
        # A popup is its own native window, placed in global coordinates,
        # so its owner's rectangle does not bound it: a long menu on a
        # short window runs past the bottom edge, a submenu flips outward
        # at a screen edge. With the overlay query gated on the owner
        # covering the point, a point in the overhang never ran it -- the
        # owner contributed nothing and a single-frame lookup answered
        # None for a menu item plainly drawn on screen. The owner here is
        # 300x200; the open menu runs to y=300, and the point asked about
        # is below the owner entirely.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        self.frame.size = (300, 200)
        item = FakeNode(
            "Message Boxes",
            "menu item",
            position=(100, 150),
            size=(120, 150),
            state_set=("SHOWING",),
        )
        item.parent = self.frame
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [item]
        gui = self.backend(SessionType.X11)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 250).name, "Message Boxes")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_element_at_popup_overhang_beats_the_window_behind_it(self):
        # The same overhang with another window underneath -- the shape
        # that misattributes rather than merely answering None. The menu's
        # short owner is skipped at the containment check, so the rear
        # toplevel's own button answered for a point the open menu is
        # drawn on -- the very wrong answer `_open_overlay_at` exists to
        # correct, just outside the owner's rectangle. The overlay hit
        # must win outright here exactly as it does inside it.
        self.frame.position = (0, 0)
        self.frame.window_position = (0, -30)
        self.frame.size = (300, 200)
        behind = FakeNode(
            "Behind",
            "push button",
            position=(140, 240),
            size=(20, 20),
            window_position=(90, 140),
        )
        rear = FakeNode(
            "Browser",
            "frame",
            [behind],
            position=(50, 100),
            size=(700, 400),
            window_position=(0, 0),
            pid=4242,
        )
        rear.parent = self.frame.parent
        self.frame.parent.children.append(rear)
        item = FakeNode(
            "Message Boxes",
            "menu item",
            position=(100, 150),
            size=(120, 150),
            state_set=("SHOWING",),
        )
        item.parent = self.frame
        self.frame.get_interfaces = lambda: [
            "Accessible",
            "Action",
            "Collection",
            "Component",
        ]
        self.frame.get_matches = lambda rule, order, count, traverse: [item]
        gui = self.backend(SessionType.X11)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(150, 250).name, "Message Boxes")

    def test_element_at_leaves_out_a_toplevel_the_source_cannot_place(self):
        # Untrusted and unplaceable -- the source lists nothing of this
        # window's size -- so the toplevel's (0, 0) frame must not claim
        # the point and answer it with a widget that is nowhere near; the
        # point stays unanswered rather than the whole call raising for a
        # reason unrelated to what was asked about.
        self.frame._pid = 4242
        gui = self.backend(SessionType.X11)
        gui.set_window_geometry_source(
            _FakeWindowGeometrySource(4242, (200, 150), size=(1280, 768))
        )
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(20, 30))
            self.assertIsNone(gui.element_at(220, 180))

    def test_wayland_is_unaffected_by_this_check_entirely(self):
        # `_app_coords_trustworthy` must never even run on Wayland: that
        # session places every element without asking, and this check's
        # own tolerance-based comparison has no business deciding anything
        # there.
        self.frame._pid = 4242
        gui = self.backend(SessionType.WAYLAND)
        gui.set_window_geometry_source(_FakeWindowGeometrySource(4242, (0, 32)))
        button = gui.find_element(name="OK")
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            # Unaffected means: still the Wayland placement, not a
            # CapabilityUnsupported from the check and not the raw,
            # uncorrected (10, 20, 80, 30) either.
            self.assertEqual(gui.extents(button), (10, 52, 80, 30))
        self.assertEqual(gui._app_coords_verified, {})


class _DogtailSearchError(Exception):
    """Stands in for dogtail's SearchError, which is a plain Exception.

    Deliberately not imported from dogtail: these tests run against the fake
    tree with no dogtail installed, and what matters is only that the error is
    foreign to this package's taxonomy -- which any plain Exception models.
    """


class TestElementCheckable(AtspiTestCase):
    """checkable: the CHECKABLE state, or the role where there is none.

    GTK 3 publishes no CHECKABLE state at all. Measured on GTK 3.24.52 with
    at-spi2-core 2.62.1: a Gtk.CheckButton's whole state set is ENABLED,
    FOCUSABLE, SENSITIVE, SHOWING, VISIBLE, so this read False for every check
    box and radio button on the toolkit most Linux applications use, while
    `checked` tracked them correctly -- making the advice `checked` and
    `Session.expect_checked` both give ("read checkable first") skip working
    controls.
    """

    def test_the_published_state_is_believed_when_there_is_one(self):
        # On a role the fallback list does not name, so this can only be the
        # state talking: a toolkit that does publish CHECKABLE still decides.
        node = FakeNode(role="push button")
        node.checkable = True
        self.assertTrue(self.atspi.Element(node).checkable)

    def test_a_role_that_carries_a_check_state_falls_back_to_its_role(self):
        for role in (
            "check box",
            "radio button",
            "toggle button",
            "check menu item",
            "radio menu item",
        ):
            with self.subTest(role=role):
                node = FakeNode(role=role)
                self.assertFalse(getattr(node, "checkable", False))
                self.assertTrue(self.atspi.Element(node).checkable)

    def test_a_role_that_carries_no_check_state_stays_false(self):
        # The fallback is a fixed list of roles, not "anything clickable": a
        # push button and a label must not start claiming a checked state.
        for role in ("push button", "label", "entry", "menu item", "frame"):
            with self.subTest(role=role):
                self.assertFalse(self.atspi.Element(FakeNode(role=role)).checkable)

    def test_the_fallback_grants_no_checked_value_of_its_own(self):
        # Widening `checkable` must not touch `checked`: the role fallback
        # says "this is the kind of control that has a tick", and the state
        # read stays the only thing that says whether it is ticked.
        node = FakeNode(role="check box")
        self.assertTrue(self.atspi.Element(node).checkable)
        self.assertIsNone(self.atspi.Element(node).checked)

    def test_a_dogtail_node_answers_a_bool_so_none_is_not_a_signal_here(self):
        # The pin that matters for expect_checked's caveat: dogtail's own
        # `Node.checked` reads the state set and so answers a real bool for
        # *every* node, False when CHECKED is simply absent. None is only
        # what the absent-attribute default above produces, which no live
        # dogtail node reaches -- so on AT-SPI, unlike UIA and AX, `checked
        # is None` cannot tell "publishes no checked state" from "unchecked".
        # A test asserting checked=False can therefore pass against a
        # toolkit that never reported the state at all.
        node = FakeNode(role="check box")
        node.checked = False
        self.assertIs(self.atspi.Element(node).checked, False)
        node.checked = True
        self.assertIs(self.atspi.Element(node).checked, True)


class TestElementExpandCollapse(AtspiTestCase):
    """Opening and closing a tree item, through GTK's one toggling action.

    Measured live against a GTK3 GtkTreeView (see
    pyguitest-recorder/docs/developers/status.md): a collapsed row's state
    set holds EXPANDABLE alone and gains EXPANDED once opened, and the only
    published action is "expand or contract" -- one verb, not the separate
    expand/collapse this interface offers, which is exactly why `expand`
    and `collapse` have to check `expanded` before acting rather than just
    invoking the action.
    """

    def row(self, expanded=False, expandable=True, actions=None):
        states = []
        if expandable:
            states.append("EXPANDABLE")
        if expanded:
            states.append("EXPANDED")
        if actions is None:
            actions = {"expand or contract": ""}
        return self.atspi.Element(
            FakeNode(name="Documents", state_set=states, actions=actions)
        )

    def test_expandable_is_true_with_the_state(self):
        self.assertTrue(self.row(expandable=True).expandable)

    def test_expandable_is_false_without_the_state(self):
        self.assertFalse(self.row(expandable=False).expandable)

    def test_expanded_is_none_when_not_expandable(self):
        # Not merely "not True": a leaf row is not a closed disclosure
        # control, it is not one at all -- the same distinction `checked`
        # draws for an element with no Toggle pattern.
        self.assertIsNone(self.row(expandable=False).expanded)

    def test_expanded_is_false_for_a_collapsed_row(self):
        self.assertFalse(self.row(expanded=False).expanded)

    def test_expanded_is_true_for_an_open_row(self):
        self.assertTrue(self.row(expanded=True).expanded)

    def test_a_row_that_died_reads_as_a_leaf_rather_than_raising(self):
        # tree_items() reads expandable/expanded off every row it walks; a
        # row closing mid-walk must not end the whole walk with a bus error.
        element = self.atspi.Element(_ReapedStates(name="Gone"))
        self.assertFalse(element.expandable)
        self.assertIsNone(element.expanded)

    def test_expand_invokes_the_toggling_action(self):
        element = self.row(expanded=False)
        element.expand()
        self.assertEqual(element.node.actions_performed, ["expand or contract"])

    def test_expand_is_a_no_op_once_already_expanded(self):
        # The action toggles -- calling it on an open row would close it.
        element = self.row(expanded=True)
        element.expand()
        self.assertEqual(element.node.actions_performed, [])

    def test_collapse_invokes_the_toggling_action(self):
        element = self.row(expanded=True)
        element.collapse()
        self.assertEqual(element.node.actions_performed, ["expand or contract"])

    def test_collapse_is_a_no_op_once_already_collapsed(self):
        element = self.row(expanded=False)
        element.collapse()
        self.assertEqual(element.node.actions_performed, [])

    def test_expand_raises_where_no_expand_action_is_published(self):
        # A row with no matching action at all -- not this GTK's shape, but
        # the typed refusal has to hold for whatever toolkit lacks it.
        element = self.row(expanded=False, actions={"click": ""})
        with self.assertRaises(ElementNotActionable) as caught:
            element.expand()
        self.assertIn("Documents", str(caught.exception))


class TestElementGeometry(AtspiTestCase):
    """Extents and hit-testing: the coordinate half of the element API.

    Both are gated behind ELEMENT_GEOMETRY for the same reason geometry()
    is gated behind WINDOW_GEOMETRY -- a pure Wayland client is not told
    where it sits on screen, so the numbers exist but mean nothing.
    """

    def gui(self, session_type=SessionType.X11):
        return self.backend(session_type)

    def test_declared_under_x11_and_withheld_under_wayland(self):
        self.assertIn(Capability.ELEMENT_GEOMETRY, self.gui().capabilities)
        self.assertNotIn(
            Capability.ELEMENT_GEOMETRY,
            self.gui(SessionType.WAYLAND).capabilities,
        )

    def test_extents_returns_the_screen_rectangle(self):
        gui = self.gui()
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(gui.find_element(name="OK")), (10, 20, 80, 30))

    def test_extents_refuses_under_pure_wayland_with_the_reason(self):
        gui = self.gui(SessionType.WAYLAND)
        element = gui.find_element(name="OK")
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.extents(element)
        self.assertIn("where it is on screen", str(ctx.exception))

    def test_an_element_with_no_rectangle_answers_none_rather_than_raising(self):
        # Having no Component interface is an ordinary fact about an
        # ordinary element, not a missing capability.
        gui = self.gui()
        element = gui.find_element(name="OK")
        element.node._component = False
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.extents(element))

    def test_an_empty_rectangle_is_none_too(self):
        # AT-SPI's extents are meaningful only while the element is
        # showing; an off-screen one reports a zero-size box, and handing
        # that back as a rectangle invites a click at its corner.
        gui = self.gui()
        element = gui.find_element(name="OK")
        element.node.size = (0, 0)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.extents(element))

    def test_a_component_with_no_position_is_none_rather_than_int_min(self):
        """AT-SPI answers INT_MIN for x and y when a component is not showing.

        It reports that instead of failing, and usually with a 1x1 size, which
        slips past the zero-size check above. The result is a rectangle no
        caller can use: a click point derived from it is nowhere, a
        containment test against it is always false, and `_area` scores it 1
        -- the smallest possible, which `element_at` reads as *most specific*.

        Not an edge case. 177 of the 207 nodes in an ordinary gedit window
        report it, every one of them inside a popover or menu that has not
        been opened (GNOME Shell 51.rc, docs/validation.md).
        """
        gui = self.gui()
        element = gui.find_element(name="OK")
        element.node.position = (-(2**31), -(2**31))
        element.node.size = (1, 1)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.extents(element))

    def test_a_window_dragged_off_screen_keeps_its_negative_coordinates(self):
        # The control for the test above: the threshold has to be far enough
        # below any real coordinate that an ordinary off-screen position is
        # still a position. A window pulled off the left of a multi-monitor
        # desktop lives in the thousands, not the millions.
        gui = self.gui()
        element = gui.find_element(name="OK")
        element.node.position = (-3000, -1200)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.extents(element), (-3000, -1200, 80, 30))

    def test_element_at_finds_the_element_under_the_point(self):
        gui = self.gui()
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(20, 30).name, "OK")
            self.assertEqual(gui.element_at(120, 30).name, "Cancel")

    def test_element_at_works_without_pyatspi(self):
        """`element_at` wanted one constant from pyatspi and nothing else.

        The same stacked fault `active_window` had, in a second method:
        a pyatspi whose own `import` fails -- confirmed live on Debian 13
        and Pop!_OS/COSMIC, where it raises AttributeError rather than
        ImportError -- made this refuse on a desktop whose accessibility
        stack was otherwise fine. `extents` had already routed around it
        with `Atspi.CoordType.SCREEN`; this had not. Patched to None rather
        than to a fake, so the fallback is what answers.
        """
        gui = self.gui()
        # The GI fallback is patched rather than executed. Importing a real
        # typelib into this process is a global side effect, and doing it
        # here was measured breaking a *later* `from gi.repository import
        # Gio` in the portal suite with "metaclass conflict", which that
        # backend then reported as "PyGObject is not installed". What this
        # test needs to know is only that the fallback is reached and its
        # value used when pyatspi is unavailable.
        with (
            mock.patch.dict(sys.modules, {"pyatspi": None}),
            mock.patch.object(
                self.atspi, "_gi_screen_coords", return_value=_FAKE_SCREEN_COORDS
            ) as coords,
        ):
            self.assertEqual(gui.element_at(20, 30).name, "OK")
            self.assertEqual(gui.element_at(120, 30).name, "Cancel")
        self.assertTrue(coords.called, "the pyatspi-free fallback was not used")

    def test_element_at_descends_past_the_frame_to_a_leaf(self):
        # The frame claims the point first; the answer must be the deepest
        # element that claims it, not the first.
        label = FakeNode("Save", "label", position=(20, 25), size=(20, 10))
        self.button.children.append(label)
        label.parent = self.button
        gui = self.gui()
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(25, 30).name, "Save")

    def test_element_at_walks_past_a_page_tab_that_does_not_nest(self):
        """A notebook's page tab is not where its children are.

        Measured on a GTK3 notebook: the page tab reports (133, 141, 54, 30),
        its content filler (113, 175, 494, 312) and the `Save` button inside
        that (113, 217, 494, 34). Asked about the button's own centre, the
        `page tab list` above the tab -- which does contain the point --
        answers `getAccessibleAtPoint` with nothing at all, since the point is
        inside no tab's label. The descent dead-ended there, so `element_at`
        answered the tab list for every widget on the page instead of the
        widget. Found recording such a window through pyguitest-recorder,
        where every control on a tab page came out as a bare coordinate
        rather than `gui.button("Save")`.
        """
        save = FakeNode("Save", "push button", position=(113, 217), size=(494, 34))
        filler = FakeNode("", "filler", [save], (113, 175), (494, 312))
        tab = _PageTab("Page 1", "page tab", [filler], (133, 141), (54, 30))
        tab_list = FakeNode("", "page tab list", [tab], (113, 175), (494, 312))
        notebook = FakeNode("Notes", "frame", [tab_list], (100, 140), (520, 360))
        app = FakeNode("gedit", "application", [notebook])
        gui = self.gui()
        gui._tree.root = FakeNode("desktop", "desktop frame", [app])
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(360, 234).name, "Save")

    def test_the_page_tab_step_survives_a_child_it_cannot_ask(self):
        # VITAL -- keep this test. The page-tab step asks each child of a
        # dead-ended node directly; one child with no Component interface
        # (or gone mid-walk) used to raise out to `_hits_in`, which drops the
        # whole application -- so element_at answered None where it used to
        # answer the coarse tab list, a regression the notebook fix caused.
        save = FakeNode("Save", "push button", position=(113, 217), size=(494, 34))
        filler = FakeNode("", "filler", [save], (113, 175), (494, 312))
        tab = _PageTab("Page 1", "page tab", [filler], (133, 141), (54, 30))
        mute = FakeNode("", "page tab", component=False)
        tab_list = FakeNode("", "page tab list", [mute, tab], (113, 175), (494, 312))
        notebook = FakeNode("Notes", "frame", [tab_list], (100, 140), (520, 360))
        app = FakeNode("gedit", "application", [notebook])
        gui = self.gui()
        gui._tree.root = FakeNode("desktop", "desktop frame", [app])
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(360, 234).name, "Save")

    def test_the_page_tab_step_refuses_a_child_that_misses_the_point(self):
        """The step under `_descend` must not reopen the window-coordinates hole.

        It asks each of a dead-ended node's children directly, where the
        ordinary descent asks the parent for the child at the point, so an
        answer that does not contain the point is refused here or nowhere.
        Staged as the live shape: a node that covers the point, a child that
        does not, and that child answering with a node 9000 pixels away --
        which is precisely what `_at_point` is asked about on a toolkit
        reporting window coordinates.
        """
        away = FakeNode("Away", "label", position=(9000, 9000), size=(10, 10))
        middle = _WindowCoordsNode("Middle", "filler", [away], (5, 5), (10, 10))
        holder = FakeNode("Holder", "frame", [middle], (0, 0), (800, 600))
        app = FakeNode("gedit", "application", [holder])
        gui = self.gui()
        gui._tree.root = FakeNode("desktop", "desktop frame", [app])
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            # The point is inside `holder` and nowhere near either child; the
            # answer has to be the node that really covers it.
            self.assertEqual(gui.element_at(150, 150).name, "Holder")

    def _gui_naming_a_cell(self, table_position, named=None):
        """A window where every level names one table cell, Qt's way."""
        cell = FakeNode("", "table cell", position=(215, 648), size=(99, 29))
        table = _DeepHitNode("Data Grid", "table", [cell], table_position, (580, 220))
        page = _DeepHitNode("Page", "filler", [table], (0, 60), (1024, 680))
        window = _DeepHitNode("Torture", "frame", [page], (0, 0), (1024, 768))
        for node in (table, page, window):
            node.answers = named or cell
        gui = self.gui()
        app = FakeNode("app", "application", [window])
        gui._tree.root = FakeNode("desktop", "desktop frame", [app])
        return gui

    def test_element_at_names_the_table_for_a_point_on_its_grid_line(self):
        # The point is one pixel past the cell Qt names for it. Refusing the
        # cell is right; answering the window in its place was not.
        gui = self._gui_naming_a_cell((24, 565))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(314, 675).name, "Data Grid")
            # Inside the cell, the cell still answers.
            self.assertEqual(gui.element_at(300, 660).role, "table cell")

    def test_element_at_passes_over_an_ancestor_that_misses_the_point(self):
        # The table is somewhere else, so only the page around it covers the
        # point: an ancestor is held to the same rule the cell was.
        gui = self._gui_naming_a_cell((24, 65))
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(314, 675).name, "Page")

    def test_element_at_ignores_a_hit_from_another_part_of_the_tree(self):
        # An answer whose ancestors never reach the window asked says nothing
        # about that window, however well one of them covers the point.
        stray = FakeNode("", "table cell", position=(0, 0), size=(1, 1))
        FakeNode("Elsewhere", "table", [stray], (0, 0), (1024, 768))
        gui = self._gui_naming_a_cell((24, 565), named=stray)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(314, 675).name, "Torture")

    def test_a_hit_whose_ancestors_died_does_not_discard_the_window(self):
        # A stale hit can outlive its application: the ancestor walk that
        # rejects it then reads `.parent` off a node that is gone, and the
        # ordinary error that raises escaped to `_hits_in`, which threw
        # away the whole frame -- where the descent's own fallback still
        # had the valid window to answer with. A timeout still propagates;
        # only the dead-ancestor read degrades.
        class _Orphaned(FakeNode):
            @property
            def parent(self):
                raise RuntimeError("the application is gone")

            @parent.setter
            def parent(self, value):
                pass

        dying = _Orphaned("", "table cell", position=(0, 0), size=(1, 1))
        gui = self._gui_naming_a_cell((24, 565), named=dying)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(314, 675).name, "Torture")

    def _gui_with_a_scrolling_tab_bar(self, button_states=("SHOWING",)):
        """A tab bar with a scroll button drawn over the end of its last tab.

        The bar names the tab for every point, as Qt does.
        """
        tab = FakeNode("Image Search", "page tab", (), (900, 60), (120, 30))
        button = FakeNode(
            "Scroll Right",
            "button",
            position=(940, 60),
            size=(40, 30),
            state_set=button_states,
        )
        bar = _DeepHitNode("", "page tab list", [tab, button], (0, 60), (1024, 30))
        window = _DeepHitNode("Torture", "frame", [bar], (0, 0), (1024, 768))
        bar.answers = window.answers = tab
        gui = self.gui()
        app = FakeNode("app", "application", [window])
        gui._tree.root = FakeNode("desktop", "desktop frame", [app])
        return gui

    def test_element_at_names_the_scroll_button_drawn_over_a_tab(self):
        gui = self._gui_with_a_scrolling_tab_bar()
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(960, 75).name, "Scroll Right")
            # Beside the button, the tab still answers.
            self.assertEqual(gui.element_at(910, 75).name, "Image Search")

    def test_element_at_ignores_a_scroll_button_that_is_not_showing(self):
        # A bar whose tabs all fit publishes both buttons, unshown.
        gui = self._gui_with_a_scrolling_tab_bar(button_states=())
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(960, 75).name, "Image Search")

    def test_element_at_keeps_the_tab_when_its_bar_will_not_answer(self):
        gui = self._gui_with_a_scrolling_tab_bar()
        button = gui._tree.root.children[0].children[0].children[0].children[1]
        button.state_set = None
        button.roleName = None
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(960, 75).name, "Image Search")

    def test_element_at_is_none_where_nothing_covers_the_point(self):
        gui = self.gui()
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertIsNone(gui.element_at(4000, 4000))

    def test_a_cyclic_tree_terminates(self):
        # A node that answers the hit test with itself would otherwise
        # descend forever; the depth cap makes it answer that node.
        gui = self.gui()
        self.button.children.append(self.button)
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(20, 30).name, "OK")

    def test_an_application_that_raises_does_not_take_the_hit_test_with_it(self):
        # An application exiting mid-walk is ordinary. The point asked
        # about is still answerable by the applications that remain.
        gui = self.gui()
        gui._tree.root.children.insert(0, _DeadApplication())
        with mock.patch.dict(sys.modules, {"pyatspi": fake_pyatspi()}):
            self.assertEqual(gui.element_at(20, 30).name, "OK")

    def test_element_at_refuses_under_pure_wayland_with_the_reason(self):
        gui = self.gui(SessionType.WAYLAND)
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.element_at(20, 30)
        self.assertIn("where it is on screen", str(ctx.exception))


class TestElementDoubleClick(AtspiTestCase):
    """An element reaches the pointer through the session that found it.

    double_click cannot be an accessible action -- no toolkit publishes one
    -- so the gesture has to fall back to the pointer, and the pointer is
    the Session's. That makes the back-reference from element to session the
    thing worth pinning: whether elements carry it, whether walking the tree
    keeps it, and what happens when there is none.
    """

    def session(self, session_type=SessionType.X11):

        env = detect({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"})
        env = dataclasses.replace(env, session_type=session_type)
        return pyguitest.Session(self.atspi.AtspiBackend(env), env)

    def test_an_element_a_session_found_carries_that_session(self):
        gui = self.session()
        self.assertIs(gui.button("OK")._session, gui)

    def test_the_tree_root_is_bound_too(self):
        # root_element() bypasses elements(), so it has to bind as well --
        # otherwise an element reached through it looks exactly like a
        # bound one and fails only once double_click is called.
        gui = self.session()
        self.assertIs(gui.root_element()._session, gui)

    def test_an_element_found_through_another_inherits_the_session(self):
        # The locator form the recorder emits: a child of root_element().
        gui = self.session()
        child = gui.root_element().child(role=Role.PUSH_BUTTON, name="OK")
        self.assertEqual(child.name, "OK")
        self.assertIs(child._session, gui)

    def test_double_click_delegates_to_the_session(self):
        gui = self.session()
        element = gui.button("OK")
        with mock.patch.object(pyguitest.Session, "double_click_element") as sent:
            element.double_click()
        sent.assert_called_once_with(element)

    def test_an_element_taken_from_the_backend_says_what_to_do_instead(self):
        # A backend does not know which Session is above it, so this element
        # has nowhere to delegate to. Doing nothing would be the one
        # unacceptable answer.
        element = self.backend().find_elements(name="OK")[0]
        with self.assertRaises(PyGUITestError) as caught:
            element.double_click()
        message = str(caught.exception)
        self.assertIn("no session", message)
        self.assertIn("double_click_element", message)


class TestRoleSpellings(unittest.TestCase):
    """The table behind the role aliasing, on its own."""

    def test_the_two_button_spellings_are_one_role(self):
        self.assertEqual(spellings("button"), spellings("push button"))
        self.assertIn("button", spellings(Role.PUSH_BUTTON))

    def test_an_unaliased_role_is_only_itself(self):
        self.assertEqual(spellings("check box"), frozenset({"check box"}))

    def test_an_unknown_role_is_passed_through_rather_than_dropped(self):
        # A toolkit may publish a role this table has never heard of, and
        # asking for it has to keep working.
        self.assertEqual(spellings("gadget"), frozenset({"gadget"}))


class _RoleCountingNode(FakeNode):
    """A FakeNode that counts how many times roleName is actually read.

    Pins the round-trip reduction in Element.role: role is one AT-SPI round
    trip, and before the fix a single `.role` read fetched it twice (once
    directly, once inside the entry-as-text check) with no memoization.
    """

    def __init__(self, role="push button"):
        super().__init__(role=role)
        self._role_reads = 0

    @property
    def roleName(self):
        self._role_reads += 1
        return self._rolename

    @roleName.setter
    def roleName(self, value):
        self._rolename = value


class TestRoleIsReadOnce(unittest.TestCase):
    def test_role_reads_rolename_once_and_memoizes(self):
        from pyguitest.backends.atspi import Element

        node = _RoleCountingNode(role="push button")
        el = Element(node)
        self.assertEqual(el.role, "push button")
        self.assertEqual(
            node._role_reads, 1, "one .role read should be one roleName fetch"
        )
        # Memoized: further reads cost nothing.
        _ = el.role
        _ = el.role
        self.assertEqual(
            node._role_reads, 1, ".role must be memoized, role is immutable"
        )


class _CollectionRoot(FakeNode):
    """A root that answers an AT-SPI Collection query instead of a tree walk.

    Advertises the Collection interface and returns a fixed match list from
    get_matches, so find_elements takes the fast path. findChildren sets a
    flag, so a test can prove the walk was *not* used.
    """

    def __init__(self, matches=(), **kw):
        kw.setdefault("role", "application")
        super().__init__(**kw)
        self._matches = list(matches)
        self.walked = False

    def get_interfaces(self):
        return ["Accessible", "Action", "Collection", "Component"]

    def get_matches(self, rule, order, count, traverse):
        return list(self._matches)

    def findChildren(self, pred):
        self.walked = True
        return super().findChildren(pred)


class TestCollectionFastPath(AtspiTestCase):
    """find_elements uses the AT-SPI Collection interface where available.

    It applies the same predicate to the candidates, and falls back to the
    node-by-node walk everywhere else -- never losing a match.
    """

    def _gui_with_root(self, root):
        gui = self.backend()
        gui._tree.root = root
        return gui

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_uses_collection_and_not_the_walk(self):
        ok = FakeNode("OK", "push button")
        cancel = FakeNode("Cancel", "push button")
        root = _CollectionRoot(matches=[ok, cancel])
        gui = self._gui_with_root(root)
        found = gui.find_elements(role="push button")
        self.assertEqual(sorted(e.name for e in found), ["Cancel", "OK"])
        self.assertFalse(root.walked, "fast path must not fall back to the walk")

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_a_frame_query_asks_for_the_filler_a_toplevel_may_be(self):
        # The rule goes by role number, so a toplevel GTK 4.22.1 publishes as
        # `filler` has to be named in it; the predicate then drops the boxes.
        from gi.repository import Atspi

        from pyguitest.backends.atspi import _atspi_role_ids

        self.assertIn(Atspi.Role.FILLER, _atspi_role_ids(Role.FRAME))
        box = FakeNode("Box", "filler")
        window = FakeNode("Window", "filler", [box])
        root = _CollectionRoot(matches=[window, box], children=[window])
        gui = self._gui_with_root(root)
        self.assertEqual(
            [e.name for e in gui.find_elements(role=Role.FRAME)], ["Window"]
        )

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_the_predicate_still_filters_collection_candidates(self):
        # Collection applies the role filter server-side; name/visible/etc.
        # are still applied to the candidates, identically to the walk.
        ok = FakeNode("OK", "push button")
        cancel = FakeNode("Cancel", "push button")
        hidden = FakeNode("Ghost", "push button")
        hidden.showing = False
        root = _CollectionRoot(matches=[ok, cancel, hidden])
        gui = self._gui_with_root(root)
        self.assertEqual(
            [e.name for e in gui.find_elements(role="push button", name="OK")], ["OK"]
        )
        self.assertEqual(
            sorted(e.name for e in gui.find_elements(role="push button", visible=True)),
            ["Cancel", "OK"],
        )

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_entry_role_pulls_in_text_for_old_at_spi(self):
        from pyguitest.backends.atspi import _atspi_role_ids

        ids = _atspi_role_ids("entry")
        self.assertIn(_RealAtspi.Role.ENTRY, ids)
        self.assertIn(_RealAtspi.Role.TEXT, ids)

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_a_push_button_query_asks_for_the_one_with_a_menu_too(self):
        # A separate integer, so the predicate's string match never sees the
        # button unless the query asked for it.
        from pyguitest.backends.atspi import _atspi_role_ids

        for role in ("push button", "button", "push button menu"):
            with self.subTest(role=role):
                ids = _atspi_role_ids(role)
                self.assertIn(_RealAtspi.Role.PUSH_BUTTON, ids)
                with_menu = getattr(_RealAtspi.Role, "PUSH_BUTTON_MENU", None)
                if with_menu is not None:
                    self.assertIn(with_menu, ids)

    def _rules(self):
        """Record each match rule as (role numbers, match type)."""
        rules = []
        real = _RealAtspi.MatchRule.new

        def new(*args):
            rules.append(([int(r) for r in args[4]], args[5]))
            return real(*args)

        patcher = mock.patch.object(_RealAtspi.MatchRule, "new", new)
        patcher.start()
        self.addCleanup(patcher.stop)
        return rules

    @unittest.skipUnless(
        _HAVE_ATSPI and hasattr(_RealAtspi.Role, "PUSH_BUTTON_MENU"),
        "needs an Atspi typelib with the role",
    )
    def test_a_role_too_high_for_a_rule_is_reached_by_excluding_the_rest(self):
        # libatspi's rule has room for roles 0-127 and silently drops the
        # rest, so naming `push button menu` (129) in one matches nothing.
        ok = FakeNode("OK", "push button")
        view = FakeNode("View", "push button menu")
        switch = FakeNode("Wi-Fi", "switch")
        root = _CollectionRoot(matches=[ok, view, switch])
        gui = self._gui_with_root(root)
        rules = self._rules()
        found = gui.find_elements(role="push button")
        self.assertEqual([e.name for e in found], ["OK", "View"])
        self.assertFalse(root.walked)
        button = int(_RealAtspi.Role.PUSH_BUTTON)
        none = _RealAtspi.CollectionMatchType.NONE
        self.assertEqual([how for _, how in rules], [none, none])
        self.assertIn(button, rules[0][0])
        self.assertEqual(set(rules[0][0]) - set(rules[1][0]), {button})
        self.assertLess(max(max(roles) for roles, _ in rules), 128)

    @unittest.skipUnless(
        _HAVE_ATSPI and hasattr(_RealAtspi.Role, "PUSH_BUTTON_MENU"),
        "needs an Atspi typelib with the role",
    )
    def test_an_ordinary_query_follows_when_no_role_is_that_high(self):
        ok = FakeNode("OK", "push button")
        root = _CollectionRoot()
        root.get_matches = mock.Mock(side_effect=[[], [ok]])
        gui = self._gui_with_root(root)
        rules = self._rules()
        self.assertEqual([e.name for e in gui.find_elements(role="button")], ["OK"])
        self.assertFalse(root.walked)
        self.assertEqual(
            rules[1],
            (
                [int(_RealAtspi.Role.PUSH_BUTTON)],
                _RealAtspi.CollectionMatchType.ANY,
            ),
        )

    @unittest.skipUnless(
        _HAVE_ATSPI and hasattr(_RealAtspi.Role, "SWITCH"),
        "needs an Atspi typelib with the role",
    )
    def test_the_walk_decides_when_only_a_high_role_is_wanted_and_none_found(self):
        root = _CollectionRoot(children=[FakeNode("Wi-Fi", "switch")])
        gui = self._gui_with_root(root)
        self.assertEqual([e.name for e in gui.find_elements(role="switch")], ["Wi-Fi"])
        self.assertTrue(root.walked)

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_a_role_a_rule_can_name_takes_one_query(self):
        root = _CollectionRoot(matches=[FakeNode("Bold", "check box")])
        gui = self._gui_with_root(root)
        rules = self._rules()
        self.assertEqual(len(gui.find_elements(role="check box")), 1)
        self.assertEqual(
            rules,
            [
                (
                    [int(_RealAtspi.Role.CHECK_BOX)],
                    _RealAtspi.CollectionMatchType.ANY,
                )
            ],
        )

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_unmappable_role_declines_the_fast_path(self):
        from pyguitest.backends.atspi import _atspi_role_ids

        self.assertIsNone(_atspi_role_ids("no such role"))

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_a_partial_mapping_skips_what_it_cannot_map(self):
        # The overlay query's mode: it has no walk to fall back to, so one
        # unmappable role must cost only that role, never the whole query.
        from pyguitest.backends.atspi import _atspi_role_ids

        ids = _atspi_role_ids(["menu", "no such role", "tool tip"], partial=True)
        self.assertIn(_RealAtspi.Role.MENU, ids)
        self.assertIn(_RealAtspi.Role.TOOL_TIP, ids)

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_a_partial_mapping_with_nothing_mappable_still_declines(self):
        from pyguitest.backends.atspi import _atspi_role_ids

        self.assertIsNone(_atspi_role_ids(["no such role"], partial=True))

    @unittest.skipUnless(_HAVE_ATSPI, "needs the real Atspi typelib")
    def test_one_unmappable_role_still_declines_the_whole_default_mapping(self):
        # find_elements' fallback is the walk, whose string compare can match
        # a role this typelib has no enum member for (roles.py passes unknown
        # roles through on purpose) -- a partial Collection rule would
        # silently drop that role's matches, so the default mapping stays
        # all-or-nothing and only the overlay query asks for partial=True.
        from pyguitest.backends.atspi import _atspi_role_ids

        self.assertIsNone(_atspi_role_ids(["push button", "no such role"]))

    def test_falls_back_to_the_walk_without_a_collection_interface(self):
        # Plain FakeNodes have no get_interfaces -> the walk, everywhere
        # (this one must pass in the bare-stdlib CI job too).
        root, _frame, _button = build_tree()
        gui = self._gui_with_root(root)
        names = [e.name for e in gui.find_elements(role="push button")]
        self.assertIn("OK", names)

    def test_falls_back_to_the_walk_when_the_collection_query_cannot_run(self):
        # get_matches raising (real Atspi) OR the typelib being absent (bare
        # CI) both land on the walk with the right result -- the observable
        # behaviour this asserts is identical either way.
        class _Raising(_CollectionRoot):
            def get_matches(self, *a):
                raise RuntimeError("broken Collection")

        ok = FakeNode("OK", "push button")
        root = _Raising(matches=[], children=[ok])
        gui = self._gui_with_root(root)
        found = gui.find_elements(role="push button")
        self.assertEqual([e.name for e in found], ["OK"])
        self.assertTrue(root.walked)


class TestElementValue(unittest.TestCase):
    """`value` is a number or None -- never dogtail's raw `False`.

    dogtail answers `False` for anything with no Value interface, which is
    neither of the two shapes the `float | None` annotation promises. Measured
    live on GNOME and KDE before the fix: every role but `slider`, `level bar`
    and `scroll bar` came back a bool, so `value is not None` was true for a
    push button on Linux and false for one on Windows and macOS.
    """

    def setUp(self):
        patcher, self.frame, self.button = install_fake_dogtail()
        patcher.start()
        self.addCleanup(patcher.stop)
        from pyguitest.backends import atspi

        self.atspi = atspi

    def test_a_control_with_no_value_interface_answers_none(self):
        """The regression: dogtail's `False` must not reach a caller."""
        node = FakeNode(name="Save", role="push button", value=False)
        self.assertIsNone(self.atspi.Element(node).value)

    def test_a_slider_answers_a_float(self):
        """The case that must keep working."""
        node = FakeNode(name="Volume", role="slider", value=0.4)
        self.assertEqual(self.atspi.Element(node).value, 0.4)
        self.assertIsInstance(self.atspi.Element(node).value, float)

    def test_an_integer_value_is_widened_to_float(self):
        """So the type is the annotation's, whatever the toolkit sent."""
        node = FakeNode(name="Pages", role="spin button", value=7)
        value = self.atspi.Element(node).value
        self.assertEqual(value, 7.0)
        self.assertIsInstance(value, float)

    def test_true_is_not_mistaken_for_the_number_one(self):
        """A bool is excluded even though Python counts it as an int.

        Without the isinstance check, `True` would widen to 1.0 and a ticked
        check box would read as a position of 1.0 -- which is exactly how a
        tick gets compared against a slider's range by accident.
        """
        node = FakeNode(name="Bold", role="check box", value=True)
        self.assertIsNone(self.atspi.Element(node).value)

    def test_a_string_value_is_not_a_number(self):
        """A toolkit putting text there is answering a different question."""
        node = FakeNode(name="Name", role="entry", value="Ada")
        self.assertIsNone(self.atspi.Element(node).value)

    def test_an_unparseable_value_is_none_rather_than_an_error(self):
        """Reading a property should not be the thing that raises."""
        node = FakeNode(name="Odd", role="slider", value=object())
        self.assertIsNone(self.atspi.Element(node).value)


class _ModalActionNode(FakeNode):
    """A node whose action is dispatched and never replies.

    Models the application-modal dialog case: `doActionNamed` raises the
    no-reply error libatspi produces when its own timeout fires, because
    the handler is sitting in the dialog's event loop. `name` is the
    liveness read `_application_answers` makes, so this controls it
    separately -- answering, raising, or hanging.
    """

    def __init__(self, action_error, name_error=None, name_hangs=False, **kwargs):
        self.name_reads = 0
        self.action_attempts = 0
        self._name_error = name_error
        self._name_hangs = name_hangs
        kwargs.setdefault("role", "menu item")
        kwargs.setdefault("actions", {"click": {}})
        super().__init__(name="Save As…", **kwargs)
        self._action_error = action_error

    @property
    def name(self):
        self.name_reads += 1
        if self._name_hangs:
            time.sleep(5)
        if self._name_error is not None:
            raise self._name_error
        return self._name

    @name.setter
    def name(self, value):
        self._name = value

    def doActionNamed(self, action):
        self.action_attempts += 1
        raise self._action_error


_NO_REPLY = (
    "Exception when executing a named action: 'atspi_error: Did not receive "
    "a reply. Possible causes include: the remote application did not send "
    "a reply, the message bus security policy blocked the reply, the reply "
    "timeout expired, or the network connection was broken. (1)'"
)
"""The real message, from the live sway run that found this."""


class TestClickingAModalDialogOpener(AtspiTestCase):
    """An action whose handler opens a modal dialog is not a failed action.

    `QFileDialog.getSaveFileName` and friends run their own event loop
    *inside* the action handler, so the `DoAction` reply cannot arrive until
    the dialog closes. libatspi's timeout fires first and dogtail raises
    "Did not receive a reply" -- about an action that worked, with the
    dialog open on screen. Measured on sway against the Qt torture fixture:
    the dialog opened, the call failed 12.3s later, and `click()` reported a
    failure for the one thing it had just done.

    What separates that from the hang `BackendCallTimeout` is for: the modal
    application is still running an event loop and still answers AT-SPI
    (measured: five reads, including a lookup of elements inside the dialog
    itself). A wedged one answers nothing.
    """

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(self.atspi, "_LIVENESS_TIMEOUT", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_no_reply_from_a_live_application_is_not_an_error(self):
        """The fix: the dialog is open, so the click did what was asked."""
        node = _ModalActionNode(RuntimeError(_NO_REPLY))
        self.atspi.Element(node).click()
        self.assertEqual(node.action_attempts, 1)
        self.assertGreaterEqual(node.name_reads, 1)

    def test_a_no_reply_from_an_application_that_has_gone_still_raises(self):
        """The half that must keep failing, or the fix hides a dead client."""
        node = _ModalActionNode(
            RuntimeError(_NO_REPLY),
            name_error=RuntimeError("the application is gone"),
        )
        with self.assertRaises(PyGUITestError) as caught:
            self.atspi.Element(node).click()
        self.assertIn("Did not receive a reply", str(caught.exception))

    def test_a_no_reply_from_an_application_that_hangs_still_raises(self):
        """A wedged application answers nothing, including this read."""
        node = _ModalActionNode(RuntimeError(_NO_REPLY), name_hangs=True)
        with self.assertRaises(PyGUITestError) as caught:
            self.atspi.Element(node).click()
        self.assertIn("Did not receive a reply", str(caught.exception))

    def test_an_action_the_application_refused_still_raises(self):
        """A refusal is an answer, so it is not the no-reply case at all.

        The liveness read is not even reached: an application that said no
        is plainly alive, and asking again would only risk excusing it.
        """
        node = _ModalActionNode(RuntimeError("that action is not supported"))
        with self.assertRaises(RuntimeError):
            self.atspi.Element(node).click()
        self.assertEqual(node.name_reads, 0)

    def test_the_backend_timeout_is_still_the_hang_signal(self):
        """Our own bound means the call never even came back.

        Nothing can be concluded about whether it was dispatched, so this
        stays `BackendCallTimeout` rather than being excused as a modal
        dialog.

        Only the `doActionNamed` call times out; everything else `click`
        bounds -- it reads the node's `actions` through `_run_bounded`
        before it ever reaches the action -- runs for real. A blanket
        timeout would have raised from that first read, before
        `_perform_action` was reached, and proved nothing about it.
        """
        node = _ModalActionNode(RuntimeError(_NO_REPLY))
        real_run_bounded = self.atspi._run_bounded

        def only_the_action_hangs(seconds, fn, *args, **kwargs):
            if getattr(fn, "__name__", None) == "doActionNamed":
                raise self.atspi.BackendCallTimeout("doActionNamed", seconds)
            return real_run_bounded(seconds, fn, *args, **kwargs)

        with mock.patch.object(self.atspi, "_run_bounded", only_the_action_hangs):
            with self.assertRaises(self.atspi.BackendCallTimeout):
                self.atspi.Element(node).click()
        self.assertEqual(node.action_attempts, 0)
        self.assertEqual(node.name_reads, 0)

    def test_do_action_tolerates_the_same_block(self):
        """`do_action` is the route a caller uses when they know the name.

        It is aimed at menu items at least as often as `click` is, so it
        must not be the one place a file chooser still reads as a failure.
        """
        node = _ModalActionNode(RuntimeError(_NO_REPLY))
        self.atspi.Element(node).do_action("click")
        self.assertEqual(node.action_attempts, 1)

    def test_do_action_still_raises_when_the_application_has_gone(self):
        """The same guard, through the same helper."""
        node = _ModalActionNode(
            RuntimeError(_NO_REPLY),
            name_error=RuntimeError("the application is gone"),
        )
        with self.assertRaises(PyGUITestError):
            self.atspi.Element(node).do_action("click")

    def test_the_no_reply_signatures_are_matched_case_insensitively(self):
        """The texts come from libdbus/GLib, whose casing is not ours."""
        for text in (
            "Did not receive a reply",
            "DID NOT RECEIVE A REPLY",
            "Message recipient disconnected from message bus",
            "Timeout was reached",
        ):
            with self.subTest(text=text):
                self.assertTrue(self.atspi._is_no_reply(RuntimeError(text)))
        self.assertFalse(
            self.atspi._is_no_reply(RuntimeError("that action is not supported"))
        )


class TestTheActionIsDispatchedAsynchronously(AtspiTestCase):
    """The route that keeps a modal dialog usable.

    A synchronous `DoAction` holds the AT-SPI connection until it replies,
    and a handler that opens an application-modal dialog cannot reply until
    the dialog closes. Measured on sway: after that abandoned call nothing
    reached the dialog -- not Escape, not typing into its own filename
    field, not its own Cancel button -- while reads inside it kept working.
    Dispatched asynchronously, in the same place: typing reached the
    filename field (`untitled.txt` -> `z`) and its own Cancel closed it.

    So `click` must take the asynchronous route whenever it can, and the
    index it dispatches has to be the one dogtail's `actions` dict carries
    for the action actually chosen.
    """

    def setUp(self):
        super().setUp()
        self.dispatched = []
        self.REPLIED = self.atspi._Dispatch.REPLIED
        self.PENDING = self.atspi._Dispatch.PENDING
        self.UNUSABLE = self.atspi._Dispatch.UNUSABLE
        patcher = mock.patch.object(self.atspi, "_LIVENESS_TIMEOUT", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dispatcher(self, result):
        """Stands in for `_dispatch_action`, recording what it was handed."""

        def dispatch(node, index, settle=None):
            self.dispatched.append((node, index))
            if isinstance(result, BaseException):
                raise result
            return result

        return dispatch

    def test_click_dispatches_the_index_for_the_action_it_chose(self):
        """`press` is chosen over `toggle`, so index 2 must be the one sent."""
        node = FakeNode(
            name="Save As…",
            role="menu item",
            actions={"toggle": 7, "press": 2},
            click_raises=Exception("coordinates were used"),
        )
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.REPLIED)
        ):
            self.atspi.Element(node).click()
        self.assertEqual([index for _node, index in self.dispatched], [2])
        # The synchronous call must not also have run: that is the one that
        # holds the connection.
        self.assertEqual(node.actions_performed, [])

    def test_the_synchronous_route_is_the_fallback_not_the_default(self):
        """A route that cannot be built falls back, and still acts."""
        node = FakeNode(name="OK", role="push button", actions={"click": 0})
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.UNUSABLE)
        ):
            self.atspi.Element(node).click()
        self.assertEqual([index for _node, index in self.dispatched], [0])
        self.assertEqual(node.actions_performed, ["click"])

    def test_an_error_the_application_answered_with_still_raises(self):
        """A refusal that arrives inside the settle window is a real failure."""
        node = FakeNode(name="OK", role="push button", actions={"click": 0})
        with mock.patch.object(
            self.atspi,
            "_dispatch_action",
            side_effect=self.dispatcher(RuntimeError("that action is not supported")),
        ):
            with self.assertRaises(RuntimeError):
                self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, [])

    def test_a_no_reply_on_the_async_route_is_still_checked_for_liveness(self):
        """Belt and braces: the no-reply guard covers this route too."""
        # An int index, so the asynchronous route is the one taken -- the
        # default fake carries a non-index on purpose, to pin the fallback.
        node = _ModalActionNode(
            RuntimeError("the synchronous route must not be reached"),
            name_error=RuntimeError("the application is gone"),
            actions={"click": 0},
        )
        with mock.patch.object(
            self.atspi,
            "_dispatch_action",
            side_effect=self.dispatcher(RuntimeError(_NO_REPLY)),
        ):
            with self.assertRaises(PyGUITestError) as caught:
                self.atspi.Element(node).click()
        self.assertIn("Did not receive a reply", str(caught.exception))

    def test_a_pending_action_on_a_live_application_is_done(self):
        """The modal-dialog case on this route: dispatched, dialog up, done.

        The handler has not returned by the settle time, the application
        still answers, and the synchronous route -- the one that holds the
        connection -- must not also run.
        """
        node = _ModalActionNode(
            RuntimeError("the synchronous route must not be reached"),
            actions={"click": 0},
        )
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.PENDING)
        ):
            self.atspi.Element(node).click()
        self.assertEqual(node.action_attempts, 0)
        self.assertGreaterEqual(node.name_reads, 1)

    def test_a_pending_action_on_an_application_that_hangs_is_a_timeout(self):
        """Pending is not success: an application that answers nothing raises.

        Before this, an application that stopped serving AT-SPI after its
        actions were enumerated was reported as clicked once the settle time
        ran out -- the one outcome the synchronous route never produced,
        since there the same stall surfaced as `BackendCallTimeout` or as a
        no-reply from an application that then failed the liveness read.
        """
        node = _ModalActionNode(
            RuntimeError("the synchronous route must not be reached"),
            name_hangs=True,
            actions={"click": 0},
        )
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.PENDING)
        ):
            with self.assertRaises(self.atspi.BackendCallTimeout) as caught:
                self.atspi.Element(node).click()
        self.assertIn("DoAction 'click'", str(caught.exception))
        self.assertEqual(node.action_attempts, 0)

    def test_a_pending_action_on_an_application_that_has_gone_is_a_timeout(self):
        """The same for one whose liveness read fails outright."""
        node = _ModalActionNode(
            RuntimeError("the synchronous route must not be reached"),
            name_error=RuntimeError("the application is gone"),
            actions={"click": 0},
        )
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.PENDING)
        ):
            with self.assertRaises(self.atspi.BackendCallTimeout):
                self.atspi.Element(node).click()

    def test_a_reply_within_the_settle_time_skips_the_liveness_read(self):
        """An application that answered is plainly alive; no second round trip."""
        node = _ModalActionNode(
            RuntimeError("the synchronous route must not be reached"),
            actions={"click": 0},
        )
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.REPLIED)
        ):
            self.atspi.Element(node).click()
        self.assertEqual(node.name_reads, 0)

    def test_an_actions_dict_without_an_index_uses_the_synchronous_route(self):
        """An older dogtail whose dict holds something else must still work."""
        node = FakeNode(name="OK", role="push button", actions={"click": {}})
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.REPLIED)
        ) as dispatch:
            self.atspi.Element(node).click()
        dispatch.assert_not_called()
        self.assertEqual(node.actions_performed, ["click"])

    def test_true_is_not_mistaken_for_action_index_one(self):
        """`isinstance(True, int)` is true in Python, so bools are excluded.

        A dict that answered `True` for an action would otherwise dispatch
        index 1 -- some other action entirely, silently.
        """
        node = FakeNode(name="OK", role="push button", actions={"click": True})
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.REPLIED)
        ) as dispatch:
            self.atspi.Element(node).click()
        dispatch.assert_not_called()
        self.assertEqual(node.actions_performed, ["click"])

    def test_do_action_dispatches_asynchronously_too(self):
        """The public named-action route gets the same treatment."""
        node = FakeNode(name="Save As…", role="menu item", actions={"Press": 0})
        with mock.patch.object(
            self.atspi, "_dispatch_action", side_effect=self.dispatcher(self.REPLIED)
        ):
            self.atspi.Element(node).do_action("Press")
        self.assertEqual([index for _node, index in self.dispatched], [0])
        self.assertEqual(node.actions_performed, [])


class _FakeGioConnecting:
    """Gio's connection-opening half, with the outcome the test chooses.

    `_gi_dbus` has to be faked for these: PyGObject is absent from the
    version-matrix environments, so without it `_a11y_connection` returns
    before it ever reaches the address -- which made the caching test fail
    on 3.10-3.14 while passing on the dev box, and made the other two pass
    without exercising anything.
    """

    class DBusConnectionFlags:
        AUTHENTICATION_CLIENT = 1
        MESSAGE_BUS_CONNECTION = 2

    class Cancellable:
        """Gio's, as far as the handshake uses it: cancelled or not."""

        def __init__(self):
            self.cancelled = False

        @classmethod
        def new(cls):
            return cls()

        def cancel(self):
            self.cancelled = True

        def is_cancelled(self):
            return self.cancelled

    class Dialed:
        """What `new_for_address_sync` hands back: open until a test closes it."""

        def __init__(self, address):
            self.address = address
            self.closed = False

        def is_closed(self):
            return self.closed

    def __init__(self, error=None, stall=0, on_dial=None, until_cancelled=False):
        self.error = error
        self.stall = stall
        self.on_dial = on_dial
        self.until_cancelled = until_cancelled
        """Stall until the cancellable is cancelled, with no stall of its own.

        A handshake that cannot finish any other way, which is what makes
        "the dial exited" evidence that the *cancellation* reached it: a
        timed stall can run out on its own while the test is still waiting,
        and the test then passes for a dial that ignored the cancel. `release`
        is the test's own way out if its assertions fail first."""
        self.release = threading.Event()
        self.addresses = []
        self.cancellables = []
        self.exited = threading.Event()
        outer = self

        class DBusConnection:
            @staticmethod
            def new_for_address_sync(address, _flags, _observer, cancellable):
                """Gio's four-argument form; the tests read address and cancellable.

                `stall` seconds of sleep first stand in for a handshake that
                never completes -- and it is **interruptible**, the way the
                real one is: Gio's documented answer to a cancelled
                `GCancellable` is to abandon the operation and return with
                an error, which is the whole reason the dial is handed one.
                A fake that slept through its cancellation let the
                abandonment test pass while the worker thread was still
                sleeping, so it proved only that `cancel()` had been
                called. `exited` is set however the dial leaves, so a test
                can wait for the thread to actually be gone.
                """
                outer.addresses.append(address)
                outer.cancellables.append(cancellable)
                try:
                    if outer.on_dial is not None:
                        outer.on_dial()
                    waited = 0.0
                    while waited < outer.stall or (
                        outer.until_cancelled and not outer.release.is_set()
                    ):
                        if cancellable is not None and cancellable.is_cancelled():
                            raise RuntimeError("the handshake was cancelled")
                        time.sleep(0.01)
                        waited += 0.01
                    if outer.error is not None:
                        raise outer.error
                    return _FakeGioConnecting.Dialed(address)
                finally:
                    outer.exited.set()

        self.DBusConnection = DBusConnection


class TestTheAccessibilityBusConnection(AtspiTestCase):
    """`_a11y_connection` answers None rather than raising, and only asks once."""

    def setUp(self):
        super().setUp()
        self.atspi._A11Y_BUS_CACHE.clear()
        self.addCleanup(self.atspi._A11Y_BUS_CACHE.clear)

    def patched(self, gio, address):
        """`_gi_dbus` and the address, both faked, as a context manager."""
        return (
            mock.patch.object(self.atspi, "_gi_dbus", return_value=(gio, _FakeGLib)),
            mock.patch.object(self.atspi, "_a11y_bus_address", return_value=address),
        )

    def test_an_address_opens_a_connection(self):
        """The case that has to work, or the asynchronous route never runs."""
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        with dbus, address:
            self.assertIsNotNone(self.atspi._a11y_connection())
        self.assertEqual(gio.addresses, ["unix:path=/run/user/1000/at-spi/bus"])

    def test_no_address_means_no_connection_rather_than_an_error(self):
        """Every failure here means "use the synchronous route instead"."""
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, None)
        with dbus, address as asked:
            self.assertIsNone(self.atspi._a11y_connection())
        asked.assert_called_once()
        self.assertEqual(gio.addresses, [])

    def test_a_bus_that_refuses_is_not_an_error_either(self):
        gio = _FakeGioConnecting(error=RuntimeError("connection refused"))
        dbus, address = self.patched(gio, "unix:path=/nope")
        with dbus, address:
            self.assertIsNone(self.atspi._a11y_connection())
        self.assertEqual(gio.addresses, ["unix:path=/nope"])

    def test_pygobject_being_absent_is_not_an_error_either(self):
        """The matrix environments, and any desktop without PyGObject."""
        with mock.patch.object(
            self.atspi, "_gi_dbus", side_effect=RuntimeError("no PyGObject")
        ):
            self.assertIsNone(self.atspi._a11y_connection())

    def test_the_answer_is_cached_so_click_does_not_redial(self):
        """`click` is this module's hottest path; one round trip, not many."""
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        with dbus, address as asked:
            first = self.atspi._a11y_connection()
            self.assertIs(self.atspi._a11y_connection(), first)
            self.assertIs(self.atspi._a11y_connection(), first)
        asked.assert_called_once()
        self.assertEqual(len(gio.addresses), 1)
        self.assertIsNotNone(first)

    def test_a_connection_that_has_closed_is_not_handed_out_again(self):
        """The bus dropped this client; the cached connection is dead.

        Every call on a closed `Gio.DBusConnection` fails with its
        closed-connection error -- not a no-reply, not a refusal -- so a
        cache that kept handing it out would have made every later action
        raise, with the synchronous fallback never reached. The closed one
        is dropped and the bus dialled again.
        """
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        with dbus, address:
            first = self.atspi._a11y_connection()
            first.closed = True
            second = self.atspi._a11y_connection()
            self.assertIsNot(second, first)
            self.assertFalse(second.is_closed())
            self.assertIs(self.atspi._a11y_connection(), second)
        self.assertEqual(len(gio.addresses), 2)

    def test_a_closed_connection_that_cannot_be_redialled_is_a_cached_failure(self):
        """The bus is gone for good: None, like any other failed attempt."""
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        with dbus, address:
            first = self.atspi._a11y_connection()
            first.closed = True
            gio.error = RuntimeError("connection refused")
            self.assertIsNone(self.atspi._a11y_connection())
            self.assertIsNone(self.atspi._a11y_connection())
        self.assertEqual(len(gio.addresses), 2)
        self.assertIn("failed_at", self.atspi._A11Y_BUS_CACHE)

    def test_two_threads_dial_once_and_share_the_answer(self):
        """The cache is one process-wide thing; so is the dialling.

        Two sessions on two threads finding the cache empty at the same
        moment would both dial, and the second one home could read
        `failed_at` before the first had written it. Under the lock one
        dials and the other waits for its answer.

        Held by gates rather than by a stall, for the reason the dispatch
        overlap test gives: a timed hold passes without any lock whenever
        the runner happens to serialize the two threads anyway. The first
        thread stops *inside* the dial and is released only once the
        instrumented lock has seen the second thread wait on it.
        """
        dialing = threading.Event()
        held = threading.Event()
        self.addCleanup(held.set)

        def stop_in_the_dial():
            """Hold the first thread inside the handshake, lock and all."""
            dialing.set()
            held.wait(5)

        gio = _FakeGioConnecting(on_dial=stop_in_the_dial)
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        watched = _WatchedLock()
        answers = []
        workers = [
            threading.Thread(
                target=lambda: answers.append(self.atspi._a11y_connection())
            )
            for _ in range(2)
        ]
        with dbus, address, mock.patch.object(self.atspi, "_A11Y_BUS_LOCK", watched):
            # The release and the joins are in the `finally`, not after the
            # assertions: a failed assertion would otherwise leave the
            # workers running while the patches came off, so a thread still
            # inside `_a11y_connection` would meet the real module state
            # mid-call -- a failure reported somewhere else, or a hang.
            try:
                workers[0].start()
                self.assertTrue(dialing.wait(5), "the first thread never dialled")
                workers[1].start()
                self.assertTrue(
                    watched.contended.wait(5),
                    "the second thread dialled instead of waiting for the answer",
                )
            finally:
                held.set()
                for worker in workers:
                    if worker.ident is not None:
                        worker.join(5)
        self.assertEqual(len(answers), 2)
        self.assertIsNotNone(answers[0])
        self.assertIs(answers[0], answers[1])
        self.assertEqual(len(gio.addresses), 1)

    def test_a_failed_attempt_is_cached_too(self):
        """Otherwise every click on a bus-less desktop pays for the attempt."""
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, None)
        with dbus, address as asked:
            self.atspi._a11y_connection()
            self.atspi._a11y_connection()
        asked.assert_called_once()

    def test_a_failed_attempt_is_retried_once_the_interval_has_passed(self):
        """But not forever: a bus that was not up yet comes up.

        One `GetAddress` timeout under load, cached permanently, would keep
        every later action on the synchronous route for the life of the
        process -- the file-chooser actions the asynchronous route exists
        for included. The first attempt fails; the clock is moved past
        `_A11Y_RETRY_AFTER`; the next call asks again, and the address that
        is there now yields a connection, which is then kept for good.
        """
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, None)
        with dbus, address as asked:
            self.assertIsNone(self.atspi._a11y_connection())
            asked.return_value = "unix:path=/run/user/1000/at-spi/bus"
            self.assertIsNone(self.atspi._a11y_connection())
            self.atspi._A11Y_BUS_CACHE["failed_at"] -= self.atspi._A11Y_RETRY_AFTER
            self.assertIsNotNone(self.atspi._a11y_connection())
            self.assertIsNotNone(self.atspi._a11y_connection())
        self.assertEqual(asked.call_count, 2)
        self.assertEqual(len(gio.addresses), 1)

    def test_a_handshake_that_does_not_finish_is_abandoned(self):
        """`new_for_address_sync` has no timeout of its own; it gets ours.

        An endpoint that accepts the socket and then stalls in
        authentication would otherwise hold the session's first `click`
        indefinitely, before the settle clock had even started, with the
        bounded synchronous fallback never reached. Bounded, the attempt is
        a failure like any other: None now, retried later.

        And the handshake itself is told to stop: `_run_bounded` can only
        abandon its worker thread, so the cancellable it was dialled with
        is cancelled, which is what makes the stalled `new_for_address_sync`
        return instead of holding that thread for the life of the process.
        The fake's stall watches that cancellable, so the test can wait for
        the dial to be *gone* rather than only for `cancel()` to have been
        called -- which it would have passed while the worker slept on.
        """
        # Cancellation is the *only* way this dial can finish, so the
        # `exited` wait below is evidence that the cancel reached it rather
        # than that a timed stall ran out while the test watched.
        gio = _FakeGioConnecting(until_cancelled=True)
        self.addCleanup(gio.release.set)
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        with (
            dbus,
            address,
            mock.patch.object(self.atspi, "_A11Y_BUS_TIMEOUT", 0.05),
        ):
            started = time.monotonic()
            self.assertIsNone(self.atspi._a11y_connection())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(gio.addresses, ["unix:path=/run/user/1000/at-spi/bus"])
        self.assertIn("failed_at", self.atspi._A11Y_BUS_CACHE)
        (cancellable,) = gio.cancellables
        self.assertTrue(cancellable.is_cancelled())
        self.assertTrue(
            gio.exited.wait(5),
            "the abandoned handshake is still running: nothing reached it",
        )

    def test_a_handshake_that_finishes_is_not_cancelled(self):
        gio = _FakeGioConnecting()
        dbus, address = self.patched(gio, "unix:path=/run/user/1000/at-spi/bus")
        with dbus, address:
            self.assertIsNotNone(self.atspi._a11y_connection())
        (cancellable,) = gio.cancellables
        self.assertFalse(cancellable.is_cancelled())


class _WatchedLock:
    """`_A11Y_BUS_LOCK`'s shape, with a signal when a thread has to wait.

    Reentrant like the real one -- the dispatch takes it and then
    `_a11y_connection` takes it again -- so a non-blocking acquire by the
    thread that already holds it succeeds and reports no contention.
    `contended` is set the moment some *other* thread finds it held, which
    is what lets a test release the holder knowing the waiter is really
    waiting rather than guessing with a sleep.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self.contended = threading.Event()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.contended.set()
            self._lock.acquire()
        return self

    def __exit__(self, *_exc):
        self._lock.release()
        return False


class _FakeContext:
    """GLib's main context, as `_dispatch_action` uses it.

    `queued` holds callables standing in for sources attached to the
    context -- a late reply's completion, an expired call timeout -- which
    `pending()` reports and `iteration()` runs one at a time, the way GLib
    dispatches them. Pushing puts the context on `_FakeGLib.stack`, the
    thread-default stack, which is where `_FakeConnection.call` finds the
    context a call's completion belongs on. `max_depth` records how many
    pushes were outstanding at once: GLib allows one owner per context, so
    anything above 1 is a push the real thing would have refused.
    """

    def __init__(self):
        self.depth = 0
        self.max_depth = 0
        self.iterations = 0
        self.queued = []

    def push_thread_default(self):
        self.depth += 1
        self.max_depth = max(self.max_depth, self.depth)
        _FakeGLib.stack.append(self)

    def pop_thread_default(self):
        self.depth -= 1
        _FakeGLib.stack.remove(self)

    def pending(self):
        return bool(self.queued)

    def iteration(self, may_block):
        self.iterations += 1
        if self.queued:
            self.queued.pop(0)()


class _FakeGLib:
    """Just the three GLib names the dispatch touches."""

    contexts: list = []
    stack: list = []
    """The thread-default stack: the context a GDBus call made now would
    complete on. Empty means `default_context`, the global default, which
    the dispatcher never iterates -- a completion queued there is lost to
    it, as it would be in GLib."""
    default_context = _FakeContext()

    class MainContext:
        @staticmethod
        def new():
            context = _FakeContext()
            _FakeGLib.contexts.append(context)
            return context

    @staticmethod
    def Variant(signature, values):
        return ("variant", signature, values)

    @staticmethod
    def VariantType(signature):
        return ("type", signature)


class _FakeGio:
    class DBusCallFlags:
        NONE = 0


class _FakeAtspiModule:
    DBUS_INTERFACE_ACTION = "org.a11y.atspi.Action"


class _FakeApp:
    def __init__(self, bus_name=":1.64"):
        self.bus_name = bus_name


class _AddressableNode:
    """A node that can say where it lives, which is all the dispatch needs."""

    def __init__(self, bus_name=":1.64", path="/org/a11y/atspi/accessible/42"):
        self.app = _FakeApp(bus_name)
        self.path = path


class _FakeConnection:
    """A GDBus connection whose reply timing and content the test chooses.

    `reply` is what `call_finish` unpacks -- `(True,)` by default, the
    `(b)` AT-SPI's `DoAction` is declared to return. A prompt reply is
    delivered the way GDBus delivers one: queued on the context that was
    thread-default when the call was made (`_FakeGLib.stack`), where only an
    iteration of *that* context runs it -- so a dispatcher that polled the
    wrong context, or none, would see nothing. A `silent` connection never
    completes the call on its own; `deliver_late(context)` then stands in
    for the reply (or the call's own timeout) arriving after the dispatcher
    stopped looking. `on_call`, if given, runs as the call goes out -- a
    hook for a test that needs to know the dispatcher is mid-settle.
    """

    def __init__(self, error=None, silent=False, reply=(True,), on_call=None):
        self.error = error
        self.silent = silent
        self.reply = reply
        self.on_call = on_call
        self.calls = []
        self.outstanding = []

    def is_closed(self):
        return False

    def call(
        self,
        bus_name,
        path,
        interface,
        method,
        args,
        reply_type,
        flags,
        timeout,
        cancellable,
        callback,
        data,
    ):
        self.calls.append((bus_name, path, interface, method, args, timeout))
        if self.on_call is not None:
            self.on_call()
        if self.silent:
            self.outstanding.append((callback, data))
            return
        target = _FakeGLib.stack[-1] if _FakeGLib.stack else _FakeGLib.default_context
        target.queued.append(lambda: callback(self, "result", data))

    def deliver_late(self, context):
        """Complete every outstanding call -- on `context`, not right now."""
        for callback, data in self.outstanding:
            context.queued.append(lambda cb=callback, d=data: cb(self, "result", d))
        self.outstanding = []

    def call_finish(self, result):
        if self.error is not None:
            raise self.error
        return self.reply


class TestDispatchActionItself(AtspiTestCase):
    """The body of `_dispatch_action`, actually run.

    Every other test of this route patches `_dispatch_action` out, which
    means none of them execute it -- and a missing `import time` in it
    therefore reached a live box before the suite had anything to say. These
    drive the real function against a fake bus.
    """

    def setUp(self):
        super().setUp()
        _FakeGLib.contexts.clear()
        _FakeGLib.stack.clear()
        _FakeGLib.default_context = _FakeContext()
        self.atspi._A11Y_BUS_CACHE.clear()
        self.addCleanup(self.atspi._A11Y_BUS_CACHE.clear)
        patchers = [
            mock.patch.object(
                self.atspi, "_gi_dbus", return_value=(_FakeGio, _FakeGLib)
            ),
            mock.patch.object(self.atspi, "_gi_atspi", return_value=_FakeAtspiModule),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def dispatch(self, connection, **kwargs):
        with mock.patch.object(self.atspi, "_a11y_connection", return_value=connection):
            return self.atspi._dispatch_action(
                _AddressableNode(), kwargs.pop("index", 2), **kwargs
            )

    def test_it_addresses_the_action_interface_on_the_nodes_own_path(self):
        connection = _FakeConnection()
        self.assertIs(self.dispatch(connection), self.atspi._Dispatch.REPLIED)
        bus_name, path, interface, method, args, timeout = connection.calls[0]
        self.assertEqual(bus_name, ":1.64")
        self.assertEqual(path, "/org/a11y/atspi/accessible/42")
        self.assertEqual(interface, "org.a11y.atspi.Action")
        self.assertEqual(method, "DoAction")
        self.assertEqual(args, ("variant", "(i)", (2,)))
        self.assertGreater(timeout, 0)  # finite: see _ACTION_REPLY_TIMEOUT_MS

    def test_the_reply_is_read_off_the_pushed_context_not_the_default_one(self):
        """REPLIED means the completion ran on the context the dispatcher polls.

        The fake connection delivers a reply the way GDBus does: onto the
        context that was thread-default when the call went out. Had the
        dispatcher not pushed its own, the completion would be sitting on
        the global default context, which it never iterates -- and the
        verdict would have been PENDING, not REPLIED.
        """
        self.assertIs(self.dispatch(_FakeConnection()), self.atspi._Dispatch.REPLIED)
        self.assertEqual(_FakeGLib.default_context.queued, [])
        (context,) = _FakeGLib.contexts
        self.assertGreaterEqual(context.iterations, 1)

    def test_a_reply_that_lands_during_the_last_wait_is_still_seen(self):
        """The deadline is checked after a final drain, not before it.

        A reply that arrives during the sleep that carries the clock past
        the settle deadline is already queued on the context when the loop
        wakes. A loop that tested the clock first reported that dispatch as
        pending and sent the caller on to the liveness read -- a 2s detour
        for an answer that was already there.
        """
        connection = _FakeConnection(silent=True)
        clock = [100.0]

        def sleeping(_seconds):
            # The reply lands while we sleep, and the sleep outlasts the
            # deadline.
            connection.deliver_late(_FakeGLib.contexts[0])
            clock[0] += 10.0

        with (
            mock.patch.object(
                self.atspi.time, "monotonic", side_effect=lambda: clock[0]
            ),
            mock.patch.object(self.atspi.time, "sleep", side_effect=sleeping),
        ):
            verdict = self.dispatch(connection, settle=1.0)
        self.assertIs(verdict, self.atspi._Dispatch.REPLIED)

    def test_two_threads_never_own_the_context_at_once(self):
        """One dispatch owner at a time, however many sessions there are.

        GLib's `push_thread_default` acquires the context; a second thread
        pushing while the first owns it fails without pushing, and GDBus
        then delivers that thread's reply somewhere the dispatcher is not
        looking -- a refusal reported as pending, then as success. The
        second dispatch has to wait for the first to pop.

        Both threads are held by gates rather than by settle times: the
        first stops inside its call, where it still owns the context, and
        is only released once the instrumented lock has *seen* the second
        thread wait for it. Timed instead -- a 0.3s settle, the second
        dispatch started after it -- the overlap was whatever the runner's
        scheduling made it, and a pause longer than the settle let the
        first pop before the second pushed, which passes with no lock at
        all.
        """
        held = threading.Event()
        mid_settle = threading.Event()
        self.addCleanup(held.set)

        def stop_mid_call():
            """Hold the first dispatch inside the context it has pushed."""
            mid_settle.set()
            held.wait(5)

        connection = _FakeConnection(silent=True, on_call=stop_mid_call)
        watched = _WatchedLock()
        verdicts = []
        with (
            mock.patch.object(self.atspi, "_a11y_connection", return_value=connection),
            mock.patch.object(self.atspi, "_A11Y_BUS_LOCK", watched),
        ):
            first = threading.Thread(
                target=lambda: verdicts.append(
                    self.atspi._dispatch_action(_AddressableNode(), 1, settle=0.01)
                )
            )
            second = threading.Thread(
                target=lambda: verdicts.append(
                    self.atspi._dispatch_action(_AddressableNode(), 2, settle=0.01)
                )
            )
            # As in the dial-once test: released and joined in the
            # `finally`, inside the patches, so a failed assertion cannot
            # leave a dispatch running against the real module state.
            try:
                first.start()
                self.assertTrue(
                    mid_settle.wait(5), "the first dispatch never got going"
                )
                second.start()
                self.assertTrue(
                    watched.contended.wait(5),
                    "the second dispatch never reached the lock the first holds",
                )
            finally:
                held.set()
                for worker in (first, second):
                    if worker.ident is not None:
                        worker.join(5)
        self.assertEqual(verdicts, [self.atspi._Dispatch.PENDING] * 2)
        (context,) = _FakeGLib.contexts
        self.assertEqual(context.max_depth, 1)
        self.assertEqual(context.depth, 0)
        self.assertEqual(len(connection.calls), 2)

    def test_an_error_the_application_answered_with_is_raised(self):
        """A refusal that arrives in time still reaches the caller."""
        connection = _FakeConnection(error=RuntimeError("no such action"))
        with self.assertRaises(RuntimeError):
            self.dispatch(connection)

    def test_a_false_reply_is_an_answer_not_a_refusal(self):
        """`DoAction` returns `(b)`, and the boolean is not consulted.

        Parity with the synchronous route, which has always discarded the
        value dogtail's `do_action_named` hands back -- and the right call
        anyway, since Qt answers a button's `DoAction` before its handler
        has run, so the value cannot describe the outcome. The application
        *answered*, which is what matters here: no liveness read follows a
        reply, and what the action did is read from the published state.
        """
        connection = _FakeConnection(reply=(False,))
        self.assertIs(self.dispatch(connection), self.atspi._Dispatch.REPLIED)

    def test_a_handler_that_never_replies_is_reported_as_pending(self):
        """The modal-dialog case -- or a wedged application.

        Dispatched and left running, but *not* reported as a reply: the
        caller has to ask the application which of the two it is, and a
        True here would have let an application that stopped answering
        after its actions were enumerated pass as a successful click.
        """
        connection = _FakeConnection(silent=True)
        self.assertIs(
            self.dispatch(connection, settle=0.05), self.atspi._Dispatch.PENDING
        )
        self.assertEqual(len(connection.calls), 1)

    def test_no_connection_means_fall_back_rather_than_fail(self):
        self.assertIs(self.dispatch(None), self.atspi._Dispatch.UNUSABLE)

    def test_a_node_that_cannot_say_where_it_lives_falls_back(self):
        with mock.patch.object(
            self.atspi, "_a11y_connection", return_value=_FakeConnection()
        ):
            node = _AddressableNode(bus_name="", path="")
            self.assertIs(
                self.atspi._dispatch_action(node, 0), self.atspi._Dispatch.UNUSABLE
            )

    def test_the_thread_default_context_is_always_popped(self):
        """A context left pushed would redirect every later GLib callback."""
        connection = _FakeConnection(error=RuntimeError("no such action"))
        with self.assertRaises(RuntimeError):
            self.dispatch(connection)
        self.assertTrue(_FakeGLib.contexts)
        for context in _FakeGLib.contexts:
            self.assertEqual(context.depth, 0)

    def test_every_dispatch_shares_one_context(self):
        """One context for the session, not one per click.

        GDBus attaches a call's reply and its timeout to the context that
        was thread-default when the call was made; a fresh context per
        dispatch, dropped after the settle time, was a context nobody would
        ever iterate again, so a handler that never returned kept its
        pending entry past the 30s timeout and a late reply its queued
        completion.
        """
        self.dispatch(_FakeConnection(silent=True), settle=0.01)
        self.dispatch(_FakeConnection(), settle=0.01)
        self.dispatch(_FakeConnection(silent=True), settle=0.01)
        self.assertEqual(len(_FakeGLib.contexts), 1)

    def test_the_next_dispatch_drains_what_the_last_one_left(self):
        """A late reply is processed by the next click, and only then.

        The first action's reply lands after its dispatcher stopped looking;
        it sits on the shared context until the second dispatch iterates
        it. Running it there must release it -- and must not be mistaken
        for the second action's own reply.
        """
        first = _FakeConnection(silent=True)
        self.assertIs(self.dispatch(first, settle=0.01), self.atspi._Dispatch.PENDING)
        (context,) = _FakeGLib.contexts
        first.deliver_late(context)
        self.assertTrue(context.pending())
        second = _FakeConnection(silent=True)
        self.assertIs(self.dispatch(second, settle=0.01), self.atspi._Dispatch.PENDING)
        self.assertFalse(context.pending())

    def test_a_late_refusal_does_not_surface_on_the_next_dispatch(self):
        """An error that arrived too late for its own call stays with it.

        The first call's refusal is drained by the second dispatch, into the
        first call's outcome -- which nobody reads any more. The second
        call's own answer is what the second dispatch reports.
        """
        first = _FakeConnection(silent=True, error=RuntimeError("no such action"))
        self.dispatch(first, settle=0.01)
        first.deliver_late(_FakeGLib.contexts[0])
        self.assertIs(self.dispatch(_FakeConnection()), self.atspi._Dispatch.REPLIED)


class TestAWriteVerbThatWasRefused(AtspiTestCase):
    """dogtail reports these three refusals by return value, not by raising.

    `set_text_contents` answers False for an element that is not valid or not
    editable text; `grab_focus` answers False for one with no Component
    interface and from inside its own blanket `except`; `select` answers
    False where neither the element nor its parent publishes a Selection
    interface. All three answers were discarded, so the call returned
    normally having done nothing -- while `backends/base.py` documents
    Windows and macOS as raising `CapabilityUnsupported` for exactly these
    cases, on the stated grounds that silence cannot be told apart from
    success.

    `is False`, not falsy, is the test on purpose: dogtail's success paths
    hand back whatever the underlying Atspi call returned, which is
    sometimes None, and None is not a refusal.
    """

    def _node(self, **answers):
        node = types.SimpleNamespace(
            grabFocus=lambda: answers.get("focus"),
            set_text_contents=lambda text: answers.get("text"),
            select=lambda: answers.get("select"),
        )
        return self.atspi.Element(node)

    def test_a_refused_focus_raises_rather_than_returning(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self._node(focus=False).focus()
        self.assertIn("refused keyboard focus", str(caught.exception))

    def test_a_refused_set_text_raises_rather_than_writing_nothing(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self._node(text=False).set_text("Ada Lovelace")
        self.assertIn("would not take text", str(caught.exception))

    def test_set_text_leaves_the_caret_after_the_text(self):
        element = self._node(text=True)
        placed = []
        element.node.get_character_count = lambda: 5
        element.node.set_caret_offset = placed.append
        element.set_text("hello")
        self.assertEqual(placed, [5])

    def test_a_refused_select_raises_rather_than_returning(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self._node(select=False).select()
        self.assertIn("would not select", str(caught.exception))

    def test_none_is_not_a_refusal(self):
        # The success shape on the paths that return the Atspi call's own
        # result: nothing to report, and nothing to raise about.
        element = self._node(focus=None, text=None, select=None)
        element.focus()
        element.set_text("Ada Lovelace")
        element.select()

    def test_true_is_not_a_refusal(self):
        element = self._node(focus=True, text=True, select=True)
        element.focus()
        element.set_text("Ada Lovelace")
        element.select()


class _Table:
    """The Table interface of a tree whose rows are `rows`, index by index."""

    def __init__(self, rows, takes=True):
        self.rows = rows
        self.takes = takes
        self.selected = []

    def get_row_at_index(self, index):
        return self.rows.get(index, -1)

    def add_row_selection(self, row):
        self.selected.append(row)
        return self.takes


class TestSelectingATreeRow(AtspiTestCase):
    """A tree row is selected through its tree's Table interface.

    Qt's Selection interface picks another row for a nested item and reports
    success, so nothing after the call would show it.
    """

    def _row(self, table, tree_role="tree", index=4):
        node = FakeNode("Child A", "table cell")
        node.selections = []
        node.select = lambda: node.selections.append("Selection")
        node.get_index_in_parent = lambda: index
        tree = FakeNode("Model Tree", tree_role, [node])
        tree.get_table_iface = lambda: table
        return node

    def test_the_row_is_selected_by_its_number_in_the_tree(self):
        table = _Table({4: 1})
        node = self._row(table)
        self.atspi.Element(node).select()
        self.assertEqual(table.selected, [1])
        self.assertEqual(node.selections, [])

    def test_the_selection_interface_is_used_where_there_is_no_table(self):
        node = self._row(None)
        self.atspi.Element(node).select()
        self.assertEqual(node.selections, ["Selection"])

    def test_the_selection_interface_is_used_where_the_table_refuses(self):
        for table in (_Table({4: 1}, takes=False), _Table({})):
            with self.subTest(rows=table.rows):
                node = self._row(table)
                self.atspi.Element(node).select()
                self.assertEqual(node.selections, ["Selection"])

    def test_only_a_tree_is_asked_for_its_table(self):
        for role in ("table", "tree table", "list"):
            with self.subTest(role=role):
                table = _Table({4: 1})
                node = self._row(table, tree_role=role)
                self.atspi.Element(node).select()
                self.assertEqual(table.selected, [])
                self.assertEqual(node.selections, ["Selection"])

    def test_a_missing_selection_interface_is_a_refusal(self):
        # GTK4's GtkColumnView: the cell's parent publishes no Selection, and
        # libatspi fails the call instead of answering False.
        node = self._row(None, tree_role="table row")

        def select():
            raise RuntimeError(
                'atspi_error: No such interface "org.a11y.atspi.Selection"'
            )

        node.select = select
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.atspi.Element(node).select()
        self.assertIn("would not select", str(caught.exception))

    def test_qts_wording_for_a_missing_interface_is_a_refusal_too(self):
        # Qt before 6.5, on every item of a view.
        node = self._row(None, tree_role="list")

        def select():
            raise RuntimeError(
                "atspi_error: No such object path "
                "'/org/a11y/atspi/accessible/2147483655'"
            )

        node.select = select
        with self.assertRaises(CapabilityUnsupported):
            self.atspi.Element(node).select()

    def test_any_other_failure_to_select_is_not_called_a_refusal(self):
        node = self._row(None)

        def select():
            raise RuntimeError("atspi_error: something else")

        node.select = select
        with self.assertRaisesRegex(RuntimeError, "something else"):
            self.atspi.Element(node).select()


class TestClickingAnItemWhoseActionTogglesItsSelection(AtspiTestCase):
    """Qt's "Toggle" on an item view's item flips whether it is selected."""

    def _cell(self, role="table cell", action="Toggle", selected=False):
        node = FakeNode(
            "Widget",
            role,
            actions={action: 0},
            state_set=["ENABLED", "SENSITIVE"],
        )
        node.selected = selected
        node.selections = []
        node.select = lambda: node.selections.append("Selection")
        return node

    def test_an_unselected_item_is_selected(self):
        for role in ("list item", "tree item", "table row", "table cell"):
            with self.subTest(role=role):
                node = self._cell(role)
                self.atspi.Element(node).click()
                self.assertEqual(node.selections, ["Selection"])
                self.assertEqual(node.actions_performed, [])

    def test_a_selected_item_stays_selected(self):
        node = self._cell(selected=True)
        self.atspi.Element(node).click()
        self.assertEqual(node.selections, [])
        self.assertEqual(node.actions_performed, [])

    def test_an_unselected_item_is_toggled_where_nothing_else_selects_it(self):
        # Qt 6.4 publishes the toggle and no Selection interface.
        node = self._cell("list item")

        def select():
            raise RuntimeError("atspi_error: No such object path '/a/b'")

        node.select = select
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["Toggle"])

    def test_a_selected_item_is_never_toggled(self):
        node = self._cell("list item", selected=True)
        node.select = mock.Mock(side_effect=RuntimeError("No such object path"))
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, [])

    def test_a_gtk_check_box_cell_is_still_toggled(self):
        # GTK3's own spelling, on the same role, ticks the box.
        node = self._cell(action="toggle")
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["toggle"])

    def test_a_check_box_is_still_toggled(self):
        node = self._cell("check box")
        self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, ["Toggle"])


class TestDisabledClickRefusal(AtspiTestCase):
    """Clicking a disabled control raises, as it does on Windows and macOS.

    State sets are the ones measured on GTK 3, GTK 4 and Qt 6 (2026-12-27).
    """

    DISABLED = ("SHOWING", "VISIBLE")

    def _button(self, state_set, *, actions=None, role="push button"):
        return FakeNode(
            name="Save",
            role=role,
            actions={"click": {}} if actions is None else actions,
            state_set=state_set,
            position=(10, 10),
            size=(20, 20),
        )

    def test_a_disabled_control_raises_without_dispatching_its_action(self):
        node = self._button(self.DISABLED)
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.atspi.Element(node).click()
        self.assertIs(caught.exception.capability, Capability.ELEMENT_ACTION)
        self.assertIn("is disabled", str(caught.exception))
        self.assertIn("expect_enabled()", str(caught.exception))
        self.assertEqual(node.actions_performed, [])

    def test_a_state_read_that_never_answers_does_not_hang_the_click(self):
        node = self._button(self.DISABLED)
        release = threading.Event()
        self.addCleanup(release.set)
        with (
            mock.patch.object(self.atspi, "_DEFAULT_CALL_TIMEOUT", 0.1),
            mock.patch.object(
                self.atspi, "_node_state_names", lambda node: release.wait(30)
            ),
            self.assertRaises(BackendCallTimeout),
        ):
            self.atspi.Element(node).click()
        self.assertEqual(node.actions_performed, [])

    def test_a_disabled_control_with_no_actions_does_not_reach_the_pointer(self):
        # Qt withdraws a disabled widget's actions, so without the check this
        # fell to a coordinate press and returned as if it had clicked.
        node = self._button(self.DISABLED, actions={})
        with mock.patch.object(
            self.atspi.Element, "_click_by_coordinate"
        ) as by_coordinate:
            with self.assertRaises(CapabilityUnsupported):
                self.atspi.Element(node).click()
        by_coordinate.assert_not_called()

    def test_a_label_that_publishes_no_input_state_is_still_clickable(self):
        # GNOME Shell's labels and panels look exactly like this.
        node = self._button(self.DISABLED, actions={}, role="label")
        with mock.patch.object(
            self.atspi.Element, "_click_by_coordinate"
        ) as by_coordinate:
            self.atspi.Element(node).click()
        by_coordinate.assert_called_once_with()

    def test_the_pointer_route_stays_open_when_it_is_asked_for(self):
        node = self._button(self.DISABLED)
        with (
            mock.patch.object(self.atspi, "require_click_route"),
            mock.patch.object(
                self.atspi.Element, "_click_by_coordinate"
            ) as by_coordinate,
        ):
            self.atspi.Element(node).click(via="pointer")
        by_coordinate.assert_called_once_with()

    def test_do_action_by_name_still_dispatches_on_a_disabled_element(self):
        node = self._button(self.DISABLED)
        self.atspi.Element(node).do_action("click")
        self.assertEqual(node.actions_performed, ["click"])

    def test_states_that_do_not_say_disabled_do_not_block_the_click(self):
        for label, states in (
            ("GTK 3 and Qt", ("ENABLED", "SENSITIVE", "SHOWING")),
            ("GTK 4 publishes no ENABLED", ("SENSITIVE", "SHOWING")),
            ("AccessKit read-only", ("READ_ONLY", "SHOWING")),
            ("a widget that is gone", ("DEFUNCT",)),
            ("states that could not be read", ()),
        ):
            with self.subTest(label):
                node = self._button(states)
                self.atspi.Element(node).click()
                self.assertEqual(node.actions_performed, ["click"])


class TestWindowOrderPutsTheActiveFrameLast(AtspiTestCase):
    """windows() answers with the ACTIVE frame at the tail.

    `find_window` reads the last match as the topmost, and the
    per-application harvest order says nothing about stacking -- so two
    same-titled windows resolved arbitrarily here while X11, Windows,
    macOS, COSMIC and niri resolved to the front one. AT-SPI publishes no
    stacking, but it publishes ACTIVE, the signal active_window() already
    reads; the move is stable, so everything else keeps harvest order.
    """

    def test_the_active_frame_lists_last(self):
        app = self.frame.parent
        second = FakeNode("Also - Editor", "frame", [], (0, 0), (400, 300))
        second.parent = app
        second.state_set = ["ACTIVE"]
        app.children.insert(0, second)
        gui = self.backend()
        self.assertEqual(
            [w.title for w in gui.windows()],
            ["Document - Editor", "Also - Editor"],
        )

    def test_harvest_order_stands_with_no_active_frame(self):
        app = self.frame.parent
        second = FakeNode("Also - Editor", "frame", [], (0, 0), (400, 300))
        second.parent = app
        app.children.append(second)
        gui = self.backend()
        self.assertEqual(
            [w.title for w in gui.windows()],
            ["Document - Editor", "Also - Editor"],
        )


if __name__ == "__main__":
    unittest.main()
