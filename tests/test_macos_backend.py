"""The macOS backend, driven from a machine that is not a Mac.

Fake-driven for the same reason `tests/test_macos.py` is: what this backend can do is
decided by a TCC grant and by frameworks that only exist on a Mac, so a test that read
the real ones would pin the developer's own System Settings into the suite.
`ApplicationServices` and `Quartz` are stand-ins installed in `sys.modules` -- the
shape `tests/test_x11.py` established for `Xlib` and `tests/test_macos.py` for
`Quartz` -- and the four `_macapi` preflights are patched.

What a fake cannot answer lives in `backends/macos.py`'s own docstring as measurements
and in `docs/validation.md` as a record: the live shape of the window server's lists,
what AX answers for a real application, and the cost of a walk. The two bugs the first
live run found -- a constant PyObjC does not publish, and a stale join after a window
write -- are pinned here, because both reproduce without a Mac once the fake is shaped
like the real binding.
"""

import inspect
import os
import re
import sys
import tempfile
import types
import unittest
import warnings
from unittest import mock

from pyguitest import backends, session, tools
from pyguitest.backends import capture as capture_backend
from pyguitest.backends import macos
from pyguitest.backends.capture import ToolCaptureBackend
from pyguitest.backends.composite import CompositeBackend
from pyguitest.capabilities import Capability
from pyguitest.errors import (
    BackendUnavailable,
    CapabilityUnsupported,
    ElementNotActionable,
    ElementNotFound,
    PermissionRequired,
    PyGUITestError,
    WindowNotFound,
)
from pyguitest.roles import Role


def darwin_environment(**fields):
    """An `Environment` that looks like a Mac, with `fields` overridden."""
    every = {
        "session_type": session.SessionType.DARWIN,
        "compositor": session.Compositor.QUARTZ,
        "has_pyobjc_quartz": True,
        "has_pyobjc_application_services": True,
        "has_ax": True,
        "has_screen_recording": True,
        "has_post_event": True,
        "has_listen_event": True,
        "macos_version": "26.7",
    }
    every.update(fields)
    return session.Environment(**every)


class Constant:
    """One fake `kAX*` constant, remembered by name.

    An object rather than a string so a test can tell two apart, and with a `name` so
    the fake module can translate one back to the attribute it stands for -- the trick
    `tests/test_macos.py`'s FakeQuartz plays with its `kCG*` names.
    """

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name


class FakeValue:
    """What the fake's `AXValueCreate` hands back, and `AXValueGetValue` unwraps."""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


class FakeElement:
    """One fake AX element: attributes, children, and a record of what was done to it.

    `attrs` is keyed by the *name* of the AX attribute, which is what the fake module
    translates a `Constant` into. A missing name reads back as `-25205`
    (`kAXErrorAttributeUnsupported`) and a name whose value is None as `-25212`
    (`kAXErrorNoValue`) -- both measured on the live machine, and both answers this
    backend has to treat the same way.
    """

    def __init__(
        self, role=None, attrs=None, children=(), pid=None, actions=(), windows=None
    ):
        self.attrs = dict(attrs or {})
        if role is not None:
            self.attrs["kAXRoleAttribute"] = role
        if pid is not None:
            self.pid = pid
        self.children = list(children)
        # Every child is told who contains it, because AX elements do publish
        # `kAXParentAttribute` and the backend reads it -- `Element.parent`,
        # and `Element.role` for the two roles AX only distinguishes by their
        # container (an AXRadioButton in an AXTabGroup is a page tab). A fake
        # that left this out made every such element read as though it had no
        # parent, which is not a shape any real tree has.
        for child in self.children:
            child.attrs.setdefault("kAXParentAttribute", self)
        # An application publishes its windows as both its children and its
        # `kAXWindowsAttribute`; a window element has children and no windows attribute.
        # Defaulting one to the other keeps the fixtures from having to say it twice.
        self.windows = list(children if windows is None else windows)
        self.actions = list(actions)
        self.written = []
        self.performed = []
        # An element whose every read fails: measured, -25202 for an element that has
        # gone and -25204 for a process that will not be interviewed.
        self.error = None


class FakeApplicationServices:
    """Stands in for PyObjC's `ApplicationServices`.

    Only the entry points `macos.py` calls are here, and `available()` is exactly
    "all of these exist", so a test that wants an older binding deletes one.
    """

    def __init__(self):
        self.calls = []
        self.applications = {}
        self.constants = {}
        self.system_wide = FakeElement(role="AXSystemWide")
        self.at_position = None
        self.position_by_element = {}
        self.hit_tests = []
        self.prompted = []
        self.action_error = 0
        self.set_error = 0

    def __getattr__(self, name):
        if name.startswith("kAX"):
            # Cached, because the real binding's constants are stable module attributes
            # --
            # and a fresh object per read would make `Element._read`'s cache miss every
            # time, which is how a fake quietly stops testing what it is there to test.
            if name not in self.constants:
                self.constants[name] = Constant(name)
            return self.constants[name]
        raise AttributeError(name)

    def _record(self, name, *args):
        self.calls.append((name, args))
        return args

    def AXUIElementCreateApplication(self, pid):
        """The application element for `pid`, or one that will not be interviewed.

        Measured: every pid the window server named answered `AXApplication` except the
        Window Server's own, which answered -25204 for everything. So a pid no fixture
        registered is modelled as that rather than as a healthy anonymous application --
        otherwise `_applications` would report AX trees that do not exist.
        """
        if pid in self.applications:
            return self.applications[pid]
        unreachable = FakeElement(role="AXApplication", pid=pid)
        unreachable.error = -25204
        return unreachable

    def AXUIElementCreateSystemWide(self):
        return self.system_wide

    def AXUIElementCopyAttributeValue(self, element, attribute, _out):
        if element.error:
            return (element.error, None)
        name = attribute.name
        if name == "kAXChildrenAttribute":
            return (0, list(element.children))
        if name == "kAXWindowsAttribute":
            return (0, list(element.windows))
        if name not in element.attrs:
            return (-25205, None)
        value = element.attrs[name]
        return (-25212, None) if value is None else (0, value)

    def AXUIElementCopyActionNames(self, element, _out):
        if element.error:
            return (element.error, None)
        return (0, list(element.actions))

    def AXUIElementCopyElementAtPosition(self, element, x, y, _out):
        self.hit_tests.append(element)
        if getattr(element, "error", None):
            # A process that will not be interviewed answers -25204 for its
            # hit tests too, not only its attribute reads -- which is what an
            # unregistered pid's application element models here.
            return (element.error, None)
        if element in self.position_by_element:
            return self.position_by_element[element]
        if self.at_position is None:
            return (-25204, None)
        return (0, self.at_position)

    def AXUIElementPerformAction(self, element, action):
        element.performed.append(action)
        return self.action_error

    def AXUIElementSetAttributeValue(self, element, attribute, value):
        # Recorded always, applied only where AX accepted it: a real element
        # answers what it was just told to hold, but a refused write leaves what
        # it held -- so a fake that applied a rejected write would hand a later
        # read the string the write never took, and quietly turn a failure-path
        # read-back into a passing one. Recording the attempt is what lets a test
        # say what was tried even when the attribute did not change.
        element.written.append((attribute.name, value))
        if not self.set_error:
            element.attrs[attribute.name] = value
        return self.set_error

    def AXUIElementGetPid(self, element, _out):
        # The pair PyObjC returns, measured as `(0, 690)` for Terminal.
        return (0, getattr(element, "pid", None))

    def AXValueCreate(self, value_type, value):
        self._record("AXValueCreate", value_type.name)
        return FakeValue(value)

    def AXValueGetValue(self, value, value_type, _out):
        self._record("AXValueGetValue", value_type.name)
        return (True, value.value)

    def AXIsProcessTrusted(self):
        """The non-prompting preflight.

        Not what this backend reads -- the constructor asks `_macapi`'s ctypes one so a
        machine without the binding still gets an answer -- but it is one of the entry
        points `available()` checks, so the fake has to publish it.
        """
        return True

    def AXIsProcessTrustedWithOptions(self, options):
        self.prompted.append(options)
        return False


class FakeQuartz:
    """Stands in for PyObjC's `Quartz`, with the two window lists a real Mac has.

    Both lists are settable, because the join's whole design turns on the difference
    between them: the on-screen list is ordered front to back and carries only visible
    windows, and the all-windows list still lists a minimized one. Measured live, that
    difference is why `IsOnscreen` and not the layer is the filter.
    """

    def __init__(self, onscreen=(), everything=(), displays=()):
        self.onscreen = list(onscreen)
        self.everything = list(everything)
        self.displays = list(displays)
        self.calls = []
        self.point = types.SimpleNamespace(x=11.0, y=22.0)

    def __getattr__(self, name):
        # Three option names are integers, because the backend bitwise-ORs them and
        # the fake has to decide which list that asks for.
        if name == "kCGWindowListOptionOnScreenOnly":
            return 1
        if name == "kCGWindowListOptionAll":
            return 2
        if name == "kCGWindowListExcludeDesktopElements":
            return 4
        if name.startswith("kCG"):
            return Constant(name)
        raise AttributeError(name)

    def CGWindowListCopyWindowInfo(self, options, _window):
        self.calls.append(("CGWindowListCopyWindowInfo", options))
        return self.onscreen if options & 1 else self.everything

    def CGGetActiveDisplayList(self, maximum, _out, _count):
        """The real signature: a maximum to fill, then the used count.

        CoreGraphics publishes no count-only call -- see `backend.screens` -- so the
        fake models this one exactly as the binding does, including the fact that
        `maximum` bounds what comes back. `CGGetActiveDisplayCount`, which this fake
        used to provide, is a function that does not exist; providing it is what let
        `screens()` pass here and raise on the first real Mac.
        """
        self.calls.append(("CGGetActiveDisplayList", maximum))
        return (0, self.displays[:maximum], min(len(self.displays), maximum))

    def CGDisplayBounds(self, display):
        return types.SimpleNamespace(
            origin=types.SimpleNamespace(x=0.0, y=0.0),
            size=types.SimpleNamespace(
                width=display.points[0], height=display.points[1]
            ),
        )

    def CGDisplayScreenSize(self, display):
        return types.SimpleNamespace(width=display.millimetres[0], height=0.0)

    def CGDisplayPixelsWide(self, display):
        return display.pixels[0]

    def CGDisplayPixelsHigh(self, display):
        return display.pixels[1]

    def CGDisplayIsMain(self, display):
        return display.main

    def CGEventCreate(self, source):
        return "event"

    def CGEventGetLocation(self, event):
        return self.point

    def CGPointMake(self, x, y):
        return types.SimpleNamespace(x=float(x), y=float(y))

    def CGSizeMake(self, width, height):
        return types.SimpleNamespace(width=float(width), height=float(height))


def display(
    pixels=(1280, 800), points=(1280.0, 800.0), millimetres=(452.0, 283.0), main=True
):
    """One fake display: pixels, points, and its physical size in millimetres."""
    return types.SimpleNamespace(
        pixels=pixels, points=points, millimetres=millimetres, main=main
    )


class FakeAppKit:
    """Just enough `NSWorkspace` for `_regular_app_pids`.

    This exists because the suite was NOT hermetic without it, and the way
    that surfaced is worth keeping: `make` patches `ApplicationServices` and
    `Quartz` into `sys.modules` but left `AppKit` alone, so
    `_regular_app_pids` reached the host's real workspace. On Linux there is
    no AppKit, `_import` answers None, and the pid list is empty -- so every
    test here passed. Run on a Mac, the same tests picked up whatever
    applications happened to be open (measured on Tahoe 26.7: Terminal,
    System Settings, Calendar and Finder), and the application-order tests
    failed on the one platform they describe. A fake with no applications is
    the Linux behavior made explicit, so a test means the same thing on
    either machine; a test that cares passes `app_pids`.
    """

    def __init__(self, pids=()):
        self._applications = [
            types.SimpleNamespace(
                processIdentifier=lambda pid=pid: pid,
                activationPolicy=lambda: 0,
                isTerminated=lambda: False,
            )
            for pid in pids
        ]
        self.NSWorkspace = types.SimpleNamespace(
            sharedWorkspace=lambda: types.SimpleNamespace(
                runningApplications=lambda: list(self._applications)
            )
        )
        # `_activate` tries AppKit before the AX write, so this has to answer
        # *something*: a bridge that names no running application for the pid,
        # which leaves that route unavailable and the AX one exercised --
        # what every test reaching `_activate` through this fake is about. A
        # test that wants the AppKit route to win patches in
        # `TestWindowWrites._appkit_that_activates` instead, which is built
        # on Mocks so the options argument can be asserted on.
        self.NSRunningApplication = types.SimpleNamespace(
            runningApplicationWithProcessIdentifier_=lambda _pid: None
        )


def window(number, pid, owner, bounds, layer=0, onscreen=True, name=None, alpha=1.0):
    """One fake `CGWindowListCopyWindowInfo` entry.

    `onscreen=None` omits the key entirely, which is what the real all-windows list
    does for a window that is not showing: measured, only 15 of its 50 entries carried
    the key at all.
    """
    entry = {
        "kCGWindowNumber": number,
        "kCGWindowOwnerPID": pid,
        "kCGWindowOwnerName": owner,
        "kCGWindowLayer": layer,
        "kCGWindowAlpha": alpha,
        "kCGWindowBounds": {
            "X": float(bounds[0]),
            "Y": float(bounds[1]),
            "Width": float(bounds[2]),
            "Height": float(bounds[3]),
        },
    }
    if onscreen is not None:
        entry["kCGWindowIsOnscreen"] = onscreen
    if name is not None:
        entry["kCGWindowName"] = name
    return entry


def point(x, y):
    """An `AXValue`-shaped position, which is what an AX window publishes."""
    return FakeValue(types.SimpleNamespace(x=float(x), y=float(y)))


def size(width, height):
    """An `AXValue`-shaped size, which is what an AX window publishes."""
    return FakeValue(types.SimpleNamespace(width=float(width), height=float(height)))


class _Clock:
    """A `time` stand-in whose `sleep` is the only thing that moves it.

    The lag tests used to measure the backend's wait on the real clock, and a
    runner paused for a few tens of milliseconds between two steps -- a
    loaded CI machine -- could push the simulated report ahead of the write,
    or the elapsed time past an upper bound, with the backend doing nothing
    wrong. Here `monotonic` answers only what `sleep` has added, so a test
    reads how long the backend *chose* to wait and nothing about scheduling.
    """

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class BackendTestCase(unittest.TestCase):
    """A backend built on the fakes, with the grant in place unless a test says no.

    `_macapi.accessibility_trusted` is patched rather than the backend's own
    attribute, so the real path is what is under test: the constructor reads the
    preflight, and the capability set is computed from what it answered.
    """

    def make(
        self,
        *,
        trusted=True,
        request=False,
        onscreen=(),
        everything=(),
        displays=(),
        applications=None,
        app_pids=(),
    ):
        """Build a backend over fresh fakes, and hand it back.

        `app_pids` are the pids `NSWorkspace` reports as regular
        applications; the default of none is what Linux answers with no
        AppKit to import, and patching it in is what keeps a run on a Mac
        from picking up the host's own open applications. See `FakeAppKit`.
        """
        self.ax = FakeApplicationServices()
        self.quartz = FakeQuartz(
            onscreen=onscreen, everything=everything, displays=displays
        )
        self.appkit = FakeAppKit(app_pids)
        for pid, element in (applications or {}).items():
            self.ax.applications[pid] = element
        modules = mock.patch.dict(
            sys.modules,
            {
                "ApplicationServices": self.ax,
                "Quartz": self.quartz,
                "AppKit": self.appkit,
            },
        )
        modules.start()
        self.addCleanup(modules.stop)
        granted = mock.patch(
            "pyguitest.backends._macapi.accessibility_trusted", return_value=trusted
        )
        granted.start()
        self.addCleanup(granted.stop)
        backend = macos.MacosBackend(darwin_environment(), request=request)
        # The fakes' window server reports nothing on its own, so the settle
        # `_WRITE_SETTLE` measures would run to its deadline on every write
        # here. The tests that model the lag set their own bound.
        backend._WRITE_SETTLE = 0.0
        return backend

    @staticmethod
    def onscreen_windows():
        """The six windows a person could see on the live machine.

        Terminal's window and TextEdit's four, in the front-to-back order the
        on-screen list reported them in -- Terminal first, which is what
        `active_window` reads back.
        """
        return [
            window(48, 690, "Terminal", (153, 79, 877, 499)),
            window(268, 2829, "TextEdit", (205, 145, 673, 439)),
            window(265, 2829, "TextEdit", (176, 116, 673, 439)),
            window(263, 2829, "TextEdit", (147, 87, 673, 439)),
            window(256, 2829, "TextEdit", (118, 58, 673, 439)),
        ]

    @classmethod
    def everything_windows(cls):
        """The same six, plus what the live all-windows list added.

        Three shapes of noise, all measured: a layer-0 helper surface that is not on
        screen (a 1280x30 menu-bar strip), an on-screen window at another layer (the
        Dock), and an on-screen Window Server entry carrying the one name
        CoreGraphics was willing to give up. A minimized TextEdit window is in here
        too -- on screen false -- because that is the case `geometry` and
        `is_window_viewable` exist for.
        """
        return cls.onscreen_windows() + [
            window(44, 690, "Terminal", (0, 0, 1280, 30), onscreen=None),
            window(269, 606, "CursorUIViewService", (0, 736, 64, 64), onscreen=None),
            window(12, 416, "Dock", (0, 0, 1280, 800), layer=20),
            window(
                21, 199, "Window Server", (0, 0, 1280, 30), layer=24, name="Menubar"
            ),
            window(30, 417, "Control Center", (1057, 0, 31, 30), layer=25),
            window(255, 2829, "TextEdit", (0, 300, 500, 500), onscreen=None),
        ]

    @staticmethod
    def applications():
        """The AX side of the join, with the titles CoreGraphics withheld."""
        textedit = [
            FakeElement(
                role="AXWindow",
                attrs={
                    "kAXTitleAttribute": "live_doc4.txt",
                    "kAXPositionAttribute": point(205, 145),
                    "kAXSizeAttribute": size(673, 439),
                },
            ),
            FakeElement(
                role="AXWindow",
                attrs={
                    "kAXTitleAttribute": "live_doc3.txt",
                    "kAXPositionAttribute": point(176, 116),
                    "kAXSizeAttribute": size(673, 439),
                },
            ),
            FakeElement(
                role="AXWindow",
                attrs={
                    "kAXTitleAttribute": "live_doc2.txt",
                    "kAXPositionAttribute": point(147, 87),
                    "kAXSizeAttribute": size(673, 439),
                },
            ),
            FakeElement(
                role="AXWindow",
                attrs={
                    "kAXTitleAttribute": "live_doc.txt",
                    "kAXPositionAttribute": point(118, 58),
                    "kAXSizeAttribute": size(673, 439),
                },
            ),
        ]
        terminal_window = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "pyguitest - caffeinate",
                "kAXPositionAttribute": point(153, 79),
                "kAXSizeAttribute": size(877, 499),
                "kAXMinimizedAttribute": False,
            },
            actions=("AXRaise",),
        )
        return {
            2829: FakeElement(
                role="AXApplication",
                attrs={"kAXTitleAttribute": "TextEdit"},
                children=textedit,
                pid=2829,
            ),
            690: FakeElement(
                role="AXApplication",
                attrs={"kAXTitleAttribute": "Terminal"},
                children=[terminal_window],
                pid=690,
            ),
            416: FakeElement(
                role="AXApplication",
                attrs={"kAXTitleAttribute": "Dock"},
                children=[],
                pid=416,
            ),
        }


class TestTheRoleTable(unittest.TestCase):
    """The data half: AX's role names, mapped to what this package reports."""

    def test_every_mapped_role_is_an_atspi_name(self):
        # The values are at-spi's, which is what makes a script portable: a role
        # asked for with `Role.PUSH_BUTTON` has to match on a Mac as it does on Linux.
        # Each value is either a `Role` constant or one of the names at-spi reports
        # with no constant beside it -- the distinction uia.py's
        # `_ATSPI_NAMES_WITHOUT_CONSTANTS` draws for the same reason.
        constants = {
            value
            for name, value in vars(Role).items()
            if not name.startswith("_") and isinstance(value, str)
        }
        # `menu bar` and `tool tip` left this set when `Role.MENU_BAR` and
        # `Role.TOOL_TIP` were promoted -- see uia.py's
        # `_ATSPI_NAMES_WITHOUT_CONSTANTS` for the road out.
        nameless = {
            "application",
            "thumb",
            "unknown",
        }
        for ax_name, reported in macos._AX_ROLES.items():
            self.assertTrue(ax_name.startswith("AX"), ax_name)
            self.assertIn(reported, constants | nameless, f"{ax_name} -> {reported}")

    def test_a_tooltip_is_a_tool_tip_as_on_every_other_platform(self):
        # AX calls it AXHelpTag, and the camel-case fallback made that `help
        # tag`; at-spi and UIA both say `tool tip`. Measured on macOS 26.7: a
        # hovered control's tooltip is one AXHelpTag in the application's tree.
        self.assertEqual(macos._ax_role("AXHelpTag"), "tool tip")

    def test_a_role_the_table_does_not_know_is_spelled_out(self):
        # The honest answer for a role this package has never heard of: AX
        # camel-cases its names, so the words are in the string already. Reporting
        # `unknown` would claim the element never answered.
        self.assertEqual(macos._ax_role("AXColorWell"), "color well")
        self.assertEqual(macos._ax_role("AXRowSpanGrid"), "row span grid")

    def test_a_role_nothing_answered_is_unknown(self):
        self.assertEqual(macos._ax_role(""), "unknown")
        self.assertEqual(macos._ax_role(None), "unknown")

    def test_the_thumb_is_not_a_scroll_bar(self):
        # uia.py's argument, applying identically here: an AXValueIndicator is the
        # *child* of the bar, so calling it one makes a scroll-bar search report two
        # elements per bar on a Mac and one on Linux. Measured live: Terminal's scroll
        # area walks as AXScrollArea -> AXScrollBar and AXValueIndicator, one each.
        self.assertEqual(macos._ax_role("AXValueIndicator"), "thumb")
        self.assertEqual(macos._ax_role("AXScrollBar"), Role.SCROLL_BAR)

    def test_a_search_accepts_every_spelling_of_a_role(self):
        # `roles.py`'s alias table is what keeps `button` matching a desktop that says
        # `push button`; it has to work the same way through this table.
        self.assertIn("AXButton", macos._ax_roles(Role.PUSH_BUTTON))
        self.assertIn("AXButton", macos._ax_roles("button"))
        self.assertIsNone(macos._ax_roles(None))

    def test_a_search_for_a_dialog_visits_windows(self):
        """A dialog's own role is `AXWindow`, so the walk has to go there.

        Without this a search for `dialog` matched `AXSheet` alone and walked
        straight past every modal on the desktop -- which is what the live
        measurement found: nothing on a Mac answered `role="dialog"`.
        """
        wanted = macos._ax_roles(Role.DIALOG)
        self.assertIn("AXWindow", wanted)
        self.assertIn("AXSheet", wanted)
        self.assertIn("AXDialog", wanted)

    def test_a_search_for_a_window_still_names_windows(self):
        self.assertIn("AXWindow", macos._ax_roles(Role.WINDOW))

    def test_a_search_for_a_switch_visits_checkboxes(self):
        # A switch's own role is AXCheckBox -- the subrole is what tells it
        # apart -- so the walk has to go there, and the predicate decides.
        self.assertIn("AXCheckBox", macos._ax_roles(Role.SWITCH))

    def test_every_mapped_subrole_is_an_atspi_name(self):
        constants = {
            value
            for name, value in vars(Role).items()
            if not name.startswith("_") and isinstance(value, str)
        }
        for subrole, reported in macos._AX_SUBROLES.items():
            self.assertTrue(subrole.startswith("AX"), subrole)
            self.assertIn(reported, constants, f"{subrole} -> {reported}")

    def test_a_raw_ax_role_can_be_searched_for(self):
        # A caller who read `AXTextField` off a live tree should be able to ask for it
        # by the name AX uses.
        self.assertEqual(macos._ax_roles("AXTextField"), {"AXTextField"})

    def test_an_unmapped_spelling_is_bridged_to_its_camel_cased_ax_name(self):
        # The spelling nothing maps is answered by the one AX name that would
        # read back as exactly those words -- `Element.role` says "heading"
        # for AXHeading through `_camel_words`, and a search for "heading"
        # has to find it, or the backend names roles no search can ask for.
        # A role no element has still comes back empty, because visiting
        # AXCalendar where none exists matches nothing -- the filter is
        # never silently dropped.
        self.assertEqual(macos._ax_roles(Role.HEADING), {"AXHeading"})
        self.assertEqual(macos._ax_roles("calendar"), {"AXCalendar"})
        self.assertIn("AXColorWell", macos._ax_roles("color well"))

    def test_the_old_camel_spelling_of_a_newly_mapped_role_still_searches(self):
        # A recording made before AXCell was mapped carries role="cell"; the
        # bridge keeps it replayable, the raw-AX passthrough's argument
        # exactly.
        self.assertIn("AXCell", macos._ax_roles("cell"))

    def test_a_cell_is_a_table_cell_as_on_every_other_platform(self):
        # Before the entry, AXCell fell through to `_camel_words` as "cell" --
        # a spelling the search side could never ask for.
        self.assertEqual(macos._ax_role("AXCell"), Role.TABLE_CELL)


class TestTheActionTable(BackendTestCase):
    """AX action names, as this package publishes and accepts them."""

    def test_the_press_is_published_as_a_click(self):
        # `actions` is what a caller prints and hands back to `do_action`, and a script
        # written against at-spi says `click`. Measured live: TextEdit's title-bar
        # button reports `['click']` where AX publishes `AXPress`.
        self.assertEqual(macos._AX_ACTIONS["AXPress"], "click")

    def test_every_published_name_resolves_back_to_its_action(self):
        for ax_name, published in macos._AX_ACTIONS.items():
            self.assertEqual(macos._ax_action(published), ax_name)

    def test_atspi_spellings_are_accepted(self):
        # `activate` is at-spi's word for a press, and uia.py accepts the same two
        # spellings for the same reason.
        for spelling in ("click", "press", "activate"):
            self.assertEqual(macos._ax_action(spelling), "AXPress")

    def test_a_raw_ax_name_is_accepted(self):
        self.assertEqual(macos._ax_action("AXShowMenu"), "AXShowMenu")

    def test_an_unknown_name_is_not_an_action(self):
        # None rather than a guess: `do_action` turns this into a ValueError naming
        # what the element does offer, which is what `press_key` does with a key it
        # does not know.
        self.assertIsNone(macos._ax_action("frobnicate"))

    def test_an_elements_actions_are_published_in_ax_order(self):
        # AX lists an element's actions in the order it prefers them, and the first is
        # what a press should use, so the translation is a map and not a sort -- and
        # this is also where `AXUIElementCopyActionNames` is exercised, the call that
        # replaced a constant PyObjC does not publish. The first live run of this
        # backend raised `AttributeError` here instead.
        backend = self.make()
        node = FakeElement(role="AXButton", actions=("AXShowMenu", "AXPress"))
        self.assertEqual(macos.Element(node, backend).actions, ["show menu", "click"])

    def test_an_element_offering_nothing_reports_no_actions(self):
        # An empty list is a truthful answer about a text area, measured live: the one
        # at the centre of Terminal's window reported `[]` while the title-bar button
        # beside it reported `['click']`.
        backend = self.make()
        node = FakeElement(role="AXTextArea")
        self.assertEqual(macos.Element(node, backend).actions, [])

    def test_an_element_that_will_not_answer_reports_no_actions(self):
        # A process that will not be interviewed answers -25204 for everything,
        # including this call: measured on the Window Server's own pid.
        backend = self.make()
        node = FakeElement(role="AXButton", actions=("AXPress",))
        node.error = -25204
        self.assertEqual(macos.Element(node, backend).actions, [])


class TestWhatTheGrantBuys(BackendTestCase):
    """ADR 004 §6: the capability set follows the permission, and nothing more."""

    def test_with_the_grant_everything_is_declared(self):
        backend = self.make(trusted=True)
        for capability in (
            Capability.ELEMENT_TREE,
            Capability.ELEMENT_ACTION,
            Capability.ELEMENT_GEOMETRY,
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_ACTIVATE,
            Capability.WINDOW_PID,
            Capability.WINDOW_AT_POINT,
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_MINIMIZE,
            Capability.SCREEN_INFO,
            Capability.POINTER_QUERY,
        ):
            self.assertIn(capability, backend.capabilities)

    def test_without_it_the_element_family_is_withdrawn(self):
        # What Accessibility actually gates: the three element capabilities and the
        # AX-backed window writes. Claiming them anyway would hand a caller an empty
        # tree and a placement call that raises, with `supports()` saying both were
        # fine.
        backend = self.make(trusted=False)
        for capability in (
            Capability.ELEMENT_TREE,
            Capability.ELEMENT_ACTION,
            Capability.ELEMENT_GEOMETRY,
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_RESIZE,
            Capability.WINDOW_MINIMIZE,
        ):
            self.assertNotIn(capability, backend.capabilities)

    def test_the_grant_does_not_take_away_what_it_does_not_gate(self):
        # Screen Recording, PostEvent and the window server's own list are separate
        # services, and withdrawing these would report the machine as less able than it
        # is -- the same dishonesty in the other direction.
        backend = self.make(trusted=False)
        for capability in (
            Capability.SCREEN_INFO,
            Capability.POINTER_QUERY,
            Capability.WINDOW_LIST,
            Capability.WINDOW_STATE,
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_ACTIVATE,
            Capability.WINDOW_PID,
            Capability.WINDOW_AT_POINT,
        ):
            self.assertIn(capability, backend.capabilities)

    def test_the_permanent_refusals_are_absent_either_way(self):
        # ADR 004 §7: a capability rather than a raise, so a caller finds out from
        # supports() instead of from a failure.
        for trusted in (True, False):
            backend = self.make(trusted=trusted)
            for capability in (
                Capability.WINDOW_TITLE_SET,
                Capability.WINDOW_LOWER,
                Capability.WINDOW_CURSOR_QUERY,
                Capability.INPUT_SYNC,
                Capability.WINDOW_EVENTS,
                Capability.SCREEN_CAPTURE,
                Capability.CLIPBOARD,
                Capability.INPUT_STATE_QUERY,
            ):
                self.assertNotIn(capability, backend.capabilities, capability.name)

    def test_the_window_list_still_answers_without_the_grant(self):
        # The capability claim and the code agreeing: `windows` is CoreGraphics plus
        # the join, and what the grant adds is the titles.
        backend = self.make(trusted=False, onscreen=self.onscreen_windows())
        windows = backend.windows()
        self.assertEqual(len(windows), 5)
        self.assertEqual([w.title for w in windows], [""] * 5)
        self.assertEqual([w.app_id for w in windows[:-1]], ["TextEdit"] * 4)


class TestConstructionAndRegistration(BackendTestCase):
    """Reaching the frameworks, asking only when asked, and the registry entry."""

    def test_available_is_false_without_the_binding(self):
        with mock.patch.dict(sys.modules, {"ApplicationServices": None}):
            self.assertFalse(macos.available())

    def test_available_needs_every_entry_point_it_calls(self):
        # A binding can be importable and older than the functions this module calls,
        # which
        # is a different problem with a different fix -- and the reason `_NEEDED` is
        # checked
        # rather than assumed.
        complete = types.ModuleType("ApplicationServices")
        for name in macos._NEEDED:
            setattr(complete, name, lambda *args: None)
        with mock.patch.dict(sys.modules, {"ApplicationServices": complete}):
            self.assertTrue(macos.available())
            for name in macos._NEEDED:
                with self.subTest(missing=name):
                    delattr(complete, name)
                    self.assertFalse(macos.available())
                    setattr(complete, name, lambda *args: None)

    def test_a_backend_that_cannot_be_built_says_which_binding_is_missing(self):
        with mock.patch.dict(sys.modules, {"ApplicationServices": None}):
            with self.assertRaises(BackendUnavailable) as caught:
                macos.MacosBackend(None)
            self.assertIn("ApplicationServices", str(caught.exception))

    def test_constructing_does_not_ask_by_default(self):
        # The rule ADR 004 §4 keeps: a plain `connect()` must not put a dialog on
        # somebody's
        # screen, so the *requesting* form is not called unless a caller says so --
        # which is
        # why this backend is not registered `opt_in` the way `macquartz` is.
        self.make(trusted=False)
        self.assertEqual(self.ax.prompted, [])

    def test_requesting_is_what_asks(self):
        self.make(trusted=False, request=True)
        self.assertEqual(len(self.ax.prompted), 1)

    def test_a_grant_already_held_is_not_asked_for_again(self):
        self.make(trusted=True, request=True)
        self.assertEqual(self.ax.prompted, [])

    def test_constructing_records_what_the_preflight_answered(self):
        self.assertTrue(self.make(trusted=True).trusted)
        self.assertFalse(self.make(trusted=False).trusted)

    def test_the_registry_builds_it_without_being_named(self):
        # A plain `connect()` on a Mac has to get elements, so this backend is in
        # automatic
        # composition rather than `opt_in`. The registry is replaced rather than added
        # to,
        # so this is a test of `register` + `select` for this backend rather than a test
        # of
        # which other factories happen to work on the machine running it.
        registry = mock.patch.object(backends, "_REGISTRY", [])
        registry.start()
        self.addCleanup(registry.stop)
        backends.register(backends._macos_factory, "macos", priority=90)
        self.make(trusted=False)
        self.assertIn("macos", backends.available())
        self.assertIsInstance(backends.select(darwin_environment()), macos.MacosBackend)

    def test_naming_it_forwards_the_request_option(self):
        # `connect(backend="macos", backend_options={"request": True})` is the caller
        # asking for the grant, which is `opt_in`'s rule spelled as an option.
        registry = mock.patch.object(backends, "_REGISTRY", [])
        registry.start()
        self.addCleanup(registry.stop)
        backends.register(backends._macos_factory, "macos", priority=90)
        self.make(trusted=False)
        selected = backends.select(darwin_environment(), "macos", {"request": True})
        self.assertTrue(selected.requested)
        self.assertEqual(len(self.ax.prompted), 1)


class TestTheWindowJoin(BackendTestCase):
    """CoreGraphics is the source of truth, Accessibility the enrichment."""

    def setUp(self):
        self.backend = self.make(
            onscreen=self.onscreen_windows(),
            everything=self.everything_windows(),
            applications=self.applications(),
        )

    def test_only_the_windows_a_person_can_see_are_listed(self):
        # The measurement the filter comes from: the live all-windows list names 50
        # windows with 36 at layer 0, and only 15 carry the on-screen key. The *pair* is
        # exact, and each field alone over-reports -- a layer-0 helper strip is not on
        # screen, and the Dock is on screen at layer 20. Bottommost first, the
        # reverse of the on-screen list: see the order test below.
        self.assertEqual(
            [w.title for w in self.backend.windows()],
            [
                "live_doc.txt",
                "live_doc2.txt",
                "live_doc3.txt",
                "live_doc4.txt",
                "pyguitest - caffeinate",
            ],
        )

    def test_a_modal_dialog_at_layer_8_is_listed_too(self):
        # Confirmed live: a Qt QFileDialog opened app-modal reports
        # kCGWindowLayer=8 (NSModalPanelWindowLevel), not 0 -- a real,
        # on-screen, user-interactive window `_visible_entry` used to drop
        # entirely, leaving a driver script's "wait for a new window after
        # this click" never seeing a dialog that was plainly on screen.
        onscreen = self.onscreen_windows() + [
            window(500, 999, "SomeApp", (212, 140, 636, 462), layer=8, name="Save File")
        ]
        backend = self.make(onscreen=onscreen)
        self.assertIn("Save File", [w.title for w in backend.windows()])

    def test_a_coregraphics_name_is_the_fallback_where_ax_has_none(self):
        # The one name CoreGraphics gave up on the live machine was the Window Server's
        # own menu bar, so the fallback is real rather than theoretical: it is used
        # where
        # a window has a name and no AX counterpart to enrich it from.
        onscreen = [
            window(300, 999, "SomeApp", (0, 0, 100, 100), name="From CoreGraphics")
        ]
        backend = self.make(onscreen=onscreen)
        self.assertEqual([w.title for w in backend.windows()], ["From CoreGraphics"])

    def test_the_join_matches_by_process_and_rectangle(self):
        # TextEdit's four windows differ in both, and the AX side answers each with its
        # own title -- so a title landing against the right handle is the frame match
        # working, not a lookup by order.
        titles = {w.handle: w.title for w in self.backend.windows()}
        self.assertEqual(titles[268], "live_doc4.txt")
        self.assertEqual(titles[256], "live_doc.txt")
        self.assertEqual(titles[48], "pyguitest - caffeinate")

    def _stack_doc3_on_doc4(self, *, names=False):
        """TextEdit's doc3 moved onto doc4, on both sides of the join.

        The live measurement: two documents on one rectangle, the front one
        (268) listed first by the server and enumerated first by AX, so the
        last-wins map named 268 after the rear one. `names` gives the two
        entries the `kCGWindowName` a Screen Recording grant would.
        """
        onscreen = self.onscreen_windows()
        onscreen[2] = window(
            265, 2829, "TextEdit", (205, 145, 673, 439), name="doc3" if names else None
        )
        if names:
            onscreen[1] = window(
                268, 2829, "TextEdit", (205, 145, 673, 439), name="doc4"
            )
        applications = self.applications()
        doc3 = applications[2829].windows[1]
        doc3.attrs["kAXPositionAttribute"] = point(205, 145)
        return self.make(onscreen=onscreen, applications=applications)

    def test_two_windows_on_one_rectangle_get_no_title_rather_than_the_wrong_one(self):
        # Measured on Sequoia 15.8 with two TextEdit documents moved onto each other:
        # `active_window()` answered the front one's handle under the *rear* one's
        # title, because the map was keyed by rectangle and the last AX window
        # enumerated named both. Nothing in the join can tell which title is whose,
        # so neither gets one -- the same ambiguity `_ax_window_match` refuses to
        # write through -- and the windows that are alone on their rectangles keep
        # theirs.
        backend = self._stack_doc3_on_doc4()
        titles = {w.handle: w.title for w in backend.windows()}
        self.assertEqual(titles[268], "")
        self.assertEqual(titles[265], "")
        self.assertEqual(titles[263], "live_doc2.txt")
        self.assertEqual(titles[256], "live_doc.txt")
        self.assertEqual(backend.active_window().handle, 48, "handles stay right")

    def test_a_shared_rectangle_falls_back_to_the_per_window_coregraphics_name(self):
        # With the Screen Recording grant, CoreGraphics names each entry itself, and
        # that name is keyed by window number rather than by rectangle -- so it is
        # the one source that *can* tell the two apart, and it is what the join
        # answers once AX cannot.
        backend = self._stack_doc3_on_doc4(names=True)
        titles = {w.handle: w.title for w in backend.windows()}
        self.assertEqual(titles[268], "doc4")
        self.assertEqual(titles[265], "doc3")

    def test_a_rectangle_two_server_entries_share_takes_no_ax_title_either(self):
        """The uniqueness check the AX side cannot make on its own.

        doc3 is moved onto doc4 and AX will not read doc3's position, so
        the AX half sees one window on that rectangle and calls the key
        unique -- while the window server lists both handles there, and the
        join then handed doc4's title to doc3 as well. A title lookup for
        "live_doc4.txt" could pick either document. Counted on the server's
        side too, neither gets it.
        """
        onscreen = self.onscreen_windows()
        onscreen[2] = window(265, 2829, "TextEdit", (205, 145, 673, 439))
        applications = self.applications()
        applications[2829].windows[1].attrs["kAXPositionAttribute"] = None
        backend = self.make(onscreen=onscreen, applications=applications)
        titles = {w.handle: w.title for w in backend.windows()}
        self.assertEqual(titles[268], "")
        self.assertEqual(titles[265], "")
        self.assertEqual(titles[263], "live_doc2.txt", "the others keep theirs")

    def test_the_title_map_is_joined_against_the_listing_it_is_returned_with(self):
        """One snapshot for both halves, however long the AX reads take.

        The enumerations are cached for a quarter of a second and the AX
        reads that build the title map can outlast that. Taken separately,
        the map could be built against a listing where doc3 was still on
        its own rectangle -- a unique key, so it keeps its title -- and the
        windows then built from a listing where doc4 had moved onto it: two
        handles at one rectangle, both handed doc3's title, which is the
        wrong-document lookup the count exists to prevent. The snapshot is
        passed in now, so the count and the result are the same listing.
        """
        # The server answers the old arrangement once, then the new one.
        before = self.onscreen_windows()
        after = [
            window(48, 690, "Terminal", (153, 79, 877, 499)),
            window(268, 2829, "TextEdit", (205, 145, 673, 439)),
            window(265, 2829, "TextEdit", (205, 145, 673, 439)),
        ]
        applications = self.applications()
        # doc3's AX frame will not read, so AX sees one window there.
        applications[2829].windows[1].attrs["kAXPositionAttribute"] = None
        backend = self.make(onscreen=before, applications=applications)
        backend._SNAPSHOT_SECONDS = 0.0  # every read re-enumerates
        answers = [before, after]

        def enumerate_(_options, _window):
            return answers.pop(0) if len(answers) > 1 else answers[0]

        self.quartz.CGWindowListCopyWindowInfo = enumerate_
        titles = {w.handle: w.title for w in backend.windows()}
        shared = [h for h, t in titles.items() if t == "live_doc4.txt"]
        self.assertLessEqual(
            len(shared),
            1,
            f"one AX title named two handles across two snapshots: {titles}",
        )

    def test_an_on_screen_helper_surface_does_not_cost_a_window_its_title(self):
        """The filter is applied to what the count reads, not just to the result.

        A helper surface *on screen* at a window's own pid and bounds -- the
        Dock's layer, say -- is not a second window, and counting it as one
        would take the real window's title away. The all-windows control
        below covers the off-screen half.
        """
        onscreen = self.onscreen_windows() + [
            window(44, 690, "Terminal", (153, 79, 877, 499), layer=20)
        ]
        backend = self.make(onscreen=onscreen, applications=self.applications())
        titles = {w.handle: w.title for w in backend.windows()}
        self.assertEqual(titles[48], "pyguitest - caffeinate")

    def test_a_helper_surface_behind_a_window_does_not_cost_it_its_title(self):
        """Counted over `windows`'s own filter, not every server entry.

        The all-windows list carries a layer-0 menu-bar strip of Terminal's
        that is not on screen; if the shared-key count included entries
        like that, a window could lose its title to something a person
        cannot see. Here the strip is given Terminal's own rectangle.
        """
        onscreen = self.onscreen_windows()
        everything = onscreen + [
            window(44, 690, "Terminal", (153, 79, 877, 499), onscreen=None)
        ]
        backend = self.make(
            onscreen=onscreen, everything=everything, applications=self.applications()
        )
        titles = {w.handle: w.title for w in backend.windows()}
        self.assertEqual(titles[48], "pyguitest - caffeinate")

    def test_an_untitled_window_on_the_rectangle_is_still_a_second_window(self):
        # A panel sized to its parent is the other shape the write side names, and
        # it has no title to clash with -- but it is still a second AX window the
        # rectangle cannot tell from the first, so the first's title cannot be
        # trusted to be the one behind this handle either.
        applications = self.applications()
        applications[690].windows.append(
            FakeElement(
                role="AXWindow",
                attrs={
                    "kAXTitleAttribute": None,
                    "kAXPositionAttribute": point(153, 79),
                    "kAXSizeAttribute": size(877, 499),
                },
            )
        )
        backend = self.make(onscreen=self.onscreen_windows(), applications=applications)
        self.assertEqual({w.handle: w.title for w in backend.windows()}[48], "")

    def test_a_malformed_ax_window_list_degrades_rather_than_mismatches(self):
        # Measured: Finder answers `kAXWindowsAttribute` with an `AXScrollArea` rather
        # than with its windows, and that element's rect matches nothing on screen. A
        # wrong AX list has to leave the title empty rather than pick a wrong one.
        onscreen = self.onscreen_windows() + [
            window(400, 421, "Finder", (10, 10, 200, 200))
        ]
        applications = self.applications()
        applications[421] = FakeElement(
            role="AXApplication",
            attrs={},
            children=[
                FakeElement(
                    role="AXScrollArea",
                    attrs={
                        "kAXTitleAttribute": None,
                        "kAXPositionAttribute": point(500, 300),
                        "kAXSizeAttribute": size(500, 500),
                    },
                )
            ],
        )
        backend = self.make(onscreen=onscreen, applications=applications)
        self.assertEqual({w.handle: w.title for w in backend.windows()}[400], "")

    def test_a_minimized_window_leaves_the_list_but_keeps_answering(self):
        # Measured: a minimized window keeps its CoreGraphics entry and loses the
        # on-screen field, and nothing grant-free tells it apart from the helper
        # surfaces -- so it is not listed, and `geometry`/`is_window_viewable` are how a
        # caller that already holds the handle asks about it.
        self.assertNotIn(255, [w.handle for w in self.backend.windows()])
        held = macos.Window(255, self.backend, pid=2829)
        self.assertEqual(self.backend.geometry(held), (0, 300, 500, 500))
        self.assertFalse(self.backend.is_window_viewable(held))

    def test_the_windows_are_in_the_servers_own_order(self):
        # The on-screen list is front to back and the full enumeration is not: measured,
        # the same Terminal window was in front of TextEdit's four on screen and behind
        # them in the all-windows one. `windows()` reverses it into the package's
        # bottom-to-top order, because Session.find_window takes the *last* match as
        # the topmost: in the server's own order it named the rearmost of two
        # same-titled windows, measured on macOS 26.7. `active_window` is the last.
        self.assertEqual(self.backend.active_window().handle, 48)
        self.assertEqual(self.backend.windows()[-1].handle, 48)

    def test_active_window_does_not_ask_which_application_has_focus(self):
        # `kAXFocusedApplicationAttribute` measured flaky -- err=0 with Terminal's pid
        # on one run and -25204 on the next, same shell, same desktop -- so the ordering
        # comes from the window server and this must not touch the system-wide element.
        self.assertEqual(self.backend.active_window().title, "pyguitest - caffeinate")
        self.assertNotIn(
            "AXUIElementCreateSystemWide", [name for name, _ in self.ax.calls]
        )

    def test_no_windows_at_all_answers_none(self):
        self.assertIsNone(self.make(onscreen=[]).active_window())

    def test_a_point_inside_a_window_finds_it(self):
        self.assertEqual(self.backend.window_at(600, 400).handle, 48)

    def test_a_point_on_the_dock_or_the_menu_bar_finds_nothing(self):
        # The Dock's fake entry covers 0,0-1280x800 at layer 20 and the menu bar is at
        # layer 24, so both contain this point and neither is a window.
        self.assertIsNone(self.backend.window_at(0, 10))

    def test_geometry_of_a_window_that_is_gone_is_a_typed_refusal(self):
        # Window numbers are recycled the way X11 ids are, so a stale handle is an
        # ordinary case rather than an exceptional one, and the refusal names it.
        gone = macos.Window(9999, self.backend, pid=2829)
        with self.assertRaises(WindowNotFound):
            self.backend.geometry(gone)

    def test_one_listing_is_one_enumeration(self):
        # The cache's whole purpose: one search must not pay one enumeration per node.
        def enumerations():
            return len(
                [
                    call
                    for call in self.quartz.calls
                    if call[0] == "CGWindowListCopyWindowInfo"
                ]
            )

        before = enumerations()
        self.backend.windows()
        self.backend.windows()
        self.assertEqual(enumerations() - before, 1)


class TestWindowWrites(BackendTestCase):
    """The AX-backed window writes, which is what the Accessibility grant buys."""

    def setUp(self):
        self.backend = self.make(
            onscreen=self.onscreen_windows(),
            everything=self.everything_windows(),
            applications=self.applications(),
        )
        self.terminal = next(w for w in self.backend.windows() if w.handle == 48)
        self.node = self.ax.applications[690].windows[0]

    def test_moving_a_window_writes_its_ax_position(self):
        self.backend.move_window(self.terminal, 200, 120)
        name, value = self.node.written[-1]
        self.assertEqual(name, "kAXPositionAttribute")
        self.assertEqual((value.value.x, value.value.y), (200.0, 120.0))

    def test_resizing_a_window_writes_its_ax_size(self):
        self.backend.resize_window(self.terminal, 800, 600)
        name, value = self.node.written[-1]
        self.assertEqual(name, "kAXSizeAttribute")
        self.assertEqual((value.value.width, value.value.height), (800.0, 600.0))

    def test_the_two_writes_use_the_types_ax_expects(self):
        # `kAXValueCGPointType` for a position and `kAXValueCGSizeType` for a size:
        # measured, a mismatched type raises rather than answering, so this is not
        # cosmetic.
        #
        # The window server's rectangle is moved with the AX side, because the fake
        # answers a value write the way a real element does and the join that finds
        # the AX window compares the two. A live machine needs a settle between
        # them, which is the point of the tolerance test below.
        self.backend.move_window(self.terminal, 1, 2)
        for entry in self.quartz.onscreen + self.quartz.everything:
            if entry["kCGWindowNumber"] == 48:
                entry["kCGWindowBounds"].update({"X": 1.0, "Y": 2.0})
        self.backend.resize_window(self.terminal, 3, 4)
        created = [args[0] for name, args in self.ax.calls if name == "AXValueCreate"]
        self.assertEqual(created, ["kAXValueCGPointType", "kAXValueCGSizeType"])

    def test_a_write_drops_the_cached_enumerations(self):
        # The bug the first live run found: the join resolves an AX window by matching
        # it
        # against a CoreGraphics rectangle, so a rectangle cached before a move makes
        # the
        # *next* write fail with "no AX window matches its handle" -- which is what
        # happened on a move-then-resize round trip.
        self.backend.windows()
        self.assertIn("onscreen", self.backend._snapshots)
        self.backend.move_window(self.terminal, 200, 120)
        self.assertEqual(self.backend._snapshots, {})

    def test_a_second_write_after_a_move_still_finds_the_window(self):
        # The same bug as a caller meets it, rather than as the cache shows it: the
        # window's
        # rectangle has moved, so the join has to be re-read to find it. Both sides move
        # here -- the AX element and the window server's entry -- because that is what
        # the
        # live machine did: `geometry()` read back the new rectangle after a settle.
        self.backend.move_window(self.terminal, 200, 120)
        self.node.attrs["kAXPositionAttribute"] = point(200, 120)
        for entry in self.quartz.onscreen + self.quartz.everything:
            if entry["kCGWindowNumber"] == 48:
                entry["kCGWindowBounds"].update({"X": 200.0, "Y": 120.0})
        self.backend.resize_window(self.terminal, 800, 600)
        self.assertEqual(self.node.written[-1][0], "kAXSizeAttribute")

    def test_a_moved_window_is_found_again_within_a_point_or_two(self):
        # Between an AX write landing and the window server reporting it, the two
        # rectangles can differ by a rounding step. Two real windows of one process are
        # never that close without overlapping, so the tolerance cannot pick the wrong
        # window -- and without it, a write after a move is the one that fails.
        self.node.attrs["kAXPositionAttribute"] = point(154, 80)
        self.backend.resize_window(self.terminal, 800, 600)
        self.assertEqual(self.node.written[-1][0], "kAXSizeAttribute")

    def _controlled_clock(self):
        """Run the backend's waits on a `_Clock`, and hand the clock back."""
        clock = _Clock()
        patcher = mock.patch.object(macos, "time", clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        return clock

    def _window_server_lags(self, handle, bounds, by=0.03):
        """Report `bounds` for `handle` only `by` seconds after AX takes a write.

        The way the live window server trails an AX write. Measured on
        Sequoia 15.8: AX reads a written frame back at once, and
        CoreGraphics agrees 10-49ms later -- the lag here sits inside that
        band. Enumerations before then answer the old rectangle, exactly as
        they did live. The lag starts when the fake accepts the write, not
        when the test set it up, and runs on the controlled clock, which is
        returned so a test can read what the backend waited.
        """
        clock = self._controlled_clock()
        real_enumerate = self.quartz.CGWindowListCopyWindowInfo
        real_set = self.ax.AXUIElementSetAttributeValue
        reports_at = [None]

        def set_(element, attribute, value):
            err = real_set(element, attribute, value)
            if not err and reports_at[0] is None:
                reports_at[0] = clock.now + by
            return err

        def enumerate_(options, window):
            if reports_at[0] is not None and clock.now >= reports_at[0]:
                for entry in self.quartz.onscreen + self.quartz.everything:
                    if entry["kCGWindowNumber"] == handle:
                        x, y, w, h = bounds
                        entry["kCGWindowBounds"].update(
                            {
                                "X": float(x),
                                "Y": float(y),
                                "Width": float(w),
                                "Height": float(h),
                            }
                        )
            return real_enumerate(options, window)

        self.ax.AXUIElementSetAttributeValue = set_
        self.quartz.CGWindowListCopyWindowInfo = enumerate_
        return clock

    def test_a_write_waits_for_the_window_server_to_report_it(self):
        # Measured on Sequoia 15.8, ten alternating moves of a TextEdit window:
        # right after `move_window` returned, the window server still held
        # the old position in eight rounds of ten. So a write is not done
        # when AX answers; it is done when the window server agrees -- which
        # is what makes `geometry()` straight after a move answer the move.
        self.backend._WRITE_SETTLE = 1.0
        self.backend._WRITE_POLL = 0.001
        clock = self._window_server_lags(48, (200, 120, 877, 499))
        self.backend.move_window(self.terminal, 200, 120)
        self.assertEqual(self.backend.geometry(self.terminal)[:2], (200, 120))
        # It waited for the report, and stopped there rather than at the bound.
        self.assertGreaterEqual(clock.now, 0.03)
        self.assertLess(clock.now, 0.05)

    def test_a_move_of_a_point_waits_for_the_server_like_any_other(self):
        # `_close` lets the join survive a rounding step between the two
        # sides, and that same tolerance let the *old* rectangle pass for the
        # new one when the move was that small: (153, 79) to (154, 79) is
        # within it, so the server's stale report "agreed" with AX on the
        # first look and the wait returned with the server still behind --
        # `geometry()` straight after the move answered 153. The wait now
        # holds until the server reports something other than what it
        # reported before the write.
        self.backend._WRITE_SETTLE = 1.0
        self.backend._WRITE_POLL = 0.001
        clock = self._window_server_lags(48, (154, 79, 877, 499))
        self.backend.move_window(self.terminal, 154, 79)
        self.assertEqual(self.backend.geometry(self.terminal)[:2], (154, 79))
        self.assertGreaterEqual(clock.now, 0.03)
        self.assertLess(clock.now, 0.05)

    def test_a_move_waits_for_the_move_and_not_for_an_earlier_resize(self):
        # The two halves of a frame are published separately, so "the server
        # reported something new" is not "the server reported *this*". A
        # resize AX had already taken and the server had not lands during a
        # one-point move: the server's rectangle then differs from the one
        # before the write (the height is new) and sits within `_close`'s
        # tolerance of the AX frame (the move is a point), so the wait
        # returned with the move still unpublished and `geometry()` answered
        # the old x. Progress is judged on the half this write changed.
        self.backend._WRITE_SETTLE = 1.0
        self.backend._WRITE_POLL = 0.001
        # AX is already a resize ahead of the server, which still has 499.
        self.node.attrs["kAXSizeAttribute"] = size(877, 500)
        clock = self._window_server_lags(48, (154, 79, 877, 500), by=0.03)
        # The server publishes the resize alone first, 10ms in.
        real_enumerate = self.quartz.CGWindowListCopyWindowInfo

        def enumerate_(options, window):
            answered = real_enumerate(options, window)
            if 0.01 <= clock.now < 0.03:
                for entry in answered:
                    if entry["kCGWindowNumber"] == 48:
                        entry["kCGWindowBounds"].update({"Height": 500.0})
            return answered

        self.quartz.CGWindowListCopyWindowInfo = enumerate_
        self.backend.move_window(self.terminal, 154, 79)
        self.assertEqual(
            self.backend.geometry(self.terminal)[:2],
            (154, 79),
            "returned on the resize's news and left the move unpublished",
        )
        self.assertGreaterEqual(clock.now, 0.03)

    def test_a_write_that_changes_nothing_does_not_wait(self):
        # The exception the rule above needs: a move to where the window
        # already is leaves the server nothing to report, and waiting the
        # whole bound for it would turn every no-op into half a second.
        self.backend._WRITE_SETTLE = 1.0
        clock = self._controlled_clock()
        self.backend.move_window(self.terminal, 153, 79)
        self.assertEqual(self.node.written[-1][0], "kAXPositionAttribute")
        self.assertEqual(clock.now, 0.0)

    def test_a_resize_straight_after_a_move_finds_the_window(self):
        # The live failure that found the gap: `move_window` then
        # `resize_window` on TextEdit, the second refused with "no AX window
        # matches its handle" -- a fresh enumeration, and still the old
        # rectangle, so the join had nothing to match the moved AX frame to.
        self.backend._WRITE_SETTLE = 1.0
        self.backend._WRITE_POLL = 0.001
        self._window_server_lags(48, (200, 120, 877, 499))
        self.backend.move_window(self.terminal, 200, 120)
        self.backend.resize_window(self.terminal, 800, 600)
        self.assertEqual(self.node.written[-1][0], "kAXSizeAttribute")

    def test_a_write_the_window_server_never_reports_still_returns(self):
        # The bound is a bound, not a verdict: the application took the write,
        # and a report that never comes does not undo it. The caller gets
        # control back, and the caches are dropped so the next read is fresh.
        self.backend._WRITE_SETTLE = 0.05
        self.backend._WRITE_POLL = 0.001
        clock = self._controlled_clock()
        self.backend.windows()
        self.backend.move_window(self.terminal, 200, 120)
        # Right up to the bound, and one poll at most past it.
        self.assertGreaterEqual(clock.now, 0.05)
        self.assertLess(clock.now, 0.052)
        self.assertEqual(self.node.written[-1][0], "kAXPositionAttribute")
        self.assertEqual(self.backend._snapshots, {})

    def test_a_write_to_a_window_whose_ax_element_is_missing_is_refused(self):
        # A handle the AX side cannot match -- an application whose window list is
        # malformed -- is a typed refusal rather than a write aimed at whatever came
        # first in the list.
        with mock.patch.object(
            self.backend, "_ax_window_match", return_value=(None, False, False)
        ):
            with self.assertRaises(CapabilityUnsupported) as caught:
                self.backend.move_window(self.terminal, 1, 1)
        self.assertIn("no AX window matches its handle", str(caught.exception))

    def test_a_write_to_a_window_that_has_closed_says_so(self):
        gone = macos.Window(9999, self.backend, pid=2829)
        for act in (
            self.backend.close_window,
            self.backend.minimize_window,
            lambda w: self.backend.move_window(w, 1, 1),
            lambda w: self.backend.resize_window(w, 1, 1),
        ):
            with self.assertRaises(WindowNotFound):
                act(gone)

    def test_a_refused_write_names_the_capability_it_needed(self):
        # Placement and resize are separate capabilities, so a caller reading the error
        # can tell which one to stop depending on.
        for method, capability in (
            (self.backend.move_window, Capability.WINDOW_PLACEMENT),
            (self.backend.resize_window, Capability.WINDOW_RESIZE),
        ):
            with mock.patch.object(
                self.backend, "_ax_window_match", return_value=(None, False, False)
            ):
                with self.assertRaises(CapabilityUnsupported) as caught:
                    method(self.terminal, 1, 1)
            self.assertIs(caught.exception.capability, capability)

    def test_a_refusal_says_which_write_it_was(self):
        # Measured, and the reason `_write_frame` takes a verb: the message used to say
        # "could not move" for a resize, which is worse than saying nothing.
        self.ax.set_error = -25205
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.resize_window(self.terminal, 1, 1)
        self.assertIn("could not resize", str(caught.exception))
        self.assertIn("-25205", str(caught.exception))

    def test_minimizing_writes_the_attribute(self):
        self.backend.minimize_window(self.terminal)
        self.assertEqual(self.node.written[-1], ("kAXMinimizedAttribute", True))
        self.backend.minimize_window(self.terminal, minimized=False)
        self.assertEqual(self.node.written[-1], ("kAXMinimizedAttribute", False))

    def test_closing_presses_the_windows_own_close_button(self):
        # AX has no window-level close attribute; the close *button* is the
        # documented surface, and pressing it is exactly the user's click.
        button = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = button
        self.backend.close_window(self.terminal)
        self.assertEqual(button.performed, ["AXPress"])

    def test_a_close_button_press_the_ax_refuses_is_typed_too(self):
        # The third refusal branch: the button exists but AXPress answers an
        # error (the window mid-teardown, the app wedged). Typed, naming the
        # capability, like the other two.
        button = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = button
        self.ax.action_error = -25205
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIs(caught.exception.capability, Capability.WINDOW_CLOSE)
        self.assertIn("-25205", str(caught.exception))

    def test_a_window_with_no_close_button_refuses_typed(self):
        # A palette or sheet publishes none -- a structural refusal no retry
        # can change, so it is CapabilityUnsupported, not a crash and not a
        # retryable error.
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIs(caught.exception.capability, Capability.WINDOW_CLOSE)
        self.assertIn("close button", str(caught.exception))

    def test_two_ax_windows_at_one_rectangle_are_refused_not_guessed(self):
        """The rectangle is the only join, and it is not an identity.

        A window number can only be matched to an AX element by frame, so
        two windows of one application occupying the same rectangle -- two
        documents opened at the same position, a panel sized to its parent
        -- are indistinguishable. The first match used to win, which for
        `close_window` means pressing *a* close button and possibly closing
        the other window. Nothing is pressed now.
        """
        mine = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = mine
        theirs = FakeElement(role="AXButton")
        twin = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "a different document, same place",
                "kAXPositionAttribute": self.node.attrs["kAXPositionAttribute"],
                "kAXSizeAttribute": self.node.attrs["kAXSizeAttribute"],
                "kAXCloseButtonAttribute": theirs,
            },
        )
        self.ax.applications[690].windows.append(twin)

        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIs(caught.exception.capability, Capability.WINDOW_CLOSE)
        self.assertIn("same rectangle", str(caught.exception))
        self.assertEqual(mine.performed, [], "pressed a button on an ambiguous match")
        self.assertEqual(theirs.performed, [], "pressed the *other* window's button")

    def test_an_ambiguous_rectangle_refuses_a_minimize_too(self):
        """Not only the destructive one: the lookup cannot tell them apart."""
        twin = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "same place again",
                "kAXPositionAttribute": self.node.attrs["kAXPositionAttribute"],
                "kAXSizeAttribute": self.node.attrs["kAXSizeAttribute"],
            },
        )
        self.ax.applications[690].windows.append(twin)
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.minimize_window(self.terminal)
        self.assertIn("same rectangle", str(caught.exception))
        self.assertEqual(self.node.written, [], "wrote to a window it had guessed")

    def test_one_matching_rectangle_still_resolves(self):
        """The guard must not refuse the ordinary case it was added around."""
        button = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = button
        self.backend.close_window(self.terminal)
        self.assertEqual(button.performed, ["AXPress"])

    def test_a_lone_ax_candidate_that_fits_two_handles_is_refused_too(self):
        """The ambiguity the AX side alone cannot see.

        Two Terminal windows on one rectangle, and AX will not read the
        twin's position -- a window reaped mid-walk, an application busy
        between the two reads. One readable candidate is left, and it is as
        plausible for handle 49 as for handle 48, so taking it would have
        pressed one window's close button for either handle. The window
        server still lists both at that rectangle, which is what the
        refusal is read from.
        """
        mine = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = mine
        twin = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "unreadable, same place",
                "kAXPositionAttribute": None,
                "kAXSizeAttribute": size(877, 499),
            },
        )
        self.ax.applications[690].windows.append(twin)
        # Into both server lists, the way a real window appears: the twin
        # count reads the *full* one, so that a minimized sibling on the
        # rectangle is counted too.
        entry = window(49, 690, "Terminal", (153, 79, 877, 499))
        self.quartz.onscreen.insert(1, entry)
        self.quartz.everything.insert(1, entry)
        self.backend._forget_windows()
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIn("same rectangle", str(caught.exception))
        self.assertEqual(mine.performed, [], "pressed a button that fits two handles")

    def test_another_process_on_the_same_rectangle_is_not_a_twin(self):
        """The check is per application, like the join itself.

        A window of some other process at Terminal's rectangle says
        nothing about which Terminal window a handle names, and refusing
        over it would make every write fail on a tiling desktop.
        """
        button = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = button
        other = window(77, 999, "SomeApp", (153, 79, 877, 499))
        self.quartz.onscreen.insert(1, other)
        self.quartz.everything.insert(1, other)
        self.backend._forget_windows()
        self.backend.close_window(self.terminal)
        self.assertEqual(button.performed, ["AXPress"])

    def test_a_minimized_sibling_on_the_rectangle_is_a_twin_too(self):
        """The twin a visible-only count could not see.

        A minimized window keeps its server entry, its bounds and its place
        in `kAXWindowsAttribute`, so it is as plausible an AX candidate as
        any other -- and when its frame is the only readable one of the
        pair, it is what the match hands back for the *visible* window's
        handle. Counted only over the on-screen entries, it was invisible
        here and `close_window` pressed its button instead.
        """
        mine = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = mine
        theirs = FakeElement(role="AXButton")
        minimized = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "minimized, same place",
                "kAXPositionAttribute": point(153, 79),
                "kAXSizeAttribute": size(877, 499),
                "kAXCloseButtonAttribute": theirs,
                "kAXMinimizedAttribute": True,
            },
        )
        # Only the minimized window's AX frame reads, so it is the lone
        # candidate; its server entry is in the all-windows list with the
        # on-screen field false, which is what a minimized window looks like.
        self.node.attrs["kAXPositionAttribute"] = None
        self.ax.applications[690].windows.append(minimized)
        self.quartz.everything.append(
            window(49, 690, "Terminal", (153, 79, 877, 499), onscreen=None)
        )
        self.backend._forget_windows()
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIn("same rectangle", str(caught.exception))
        self.assertEqual(theirs.performed, [], "pressed the minimized window's button")
        self.assertEqual(mine.performed, [])

    def test_an_unsupported_ax_window_list_stays_final(self):
        """-25205 is not -25204: one is the attribute, the other the attempt.

        An application that publishes no `kAXWindowsAttribute` at all
        answers `kAXErrorAttributeUnsupported`, and no retry changes that.
        Reported as transient, it had `Session.focus_window` retrying a
        refusal it should give up on.
        """
        self.ax.applications[690].error = -25205
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIn("no AX window matches its handle", str(caught.exception))

    def test_a_stale_ax_element_stays_final_too(self):
        """-25202 (`kAXErrorInvalidUIElement`): the element is gone."""
        self.ax.applications[690].error = -25202
        with self.assertRaises(CapabilityUnsupported):
            self.backend.close_window(self.terminal)

    def test_an_ax_window_list_that_will_not_read_is_retryable(self):
        """A busy application is not a windowless one.

        `kAXWindowsAttribute` answering `-25204` (`kAXErrorCannotComplete`,
        measured on the live machine from a process busy in its own
        handler) used to read as "no AX window matches its handle" -- a
        `CapabilityUnsupported`, which the session's retrying helpers treat
        as final. The read failure is its own answer now, and the caller
        gets the error type that means "try again".
        """
        self.ax.applications[690].error = -25204
        with self.assertRaises(PyGUITestError) as caught:
            self.backend.close_window(self.terminal)
        self.assertNotIsInstance(caught.exception, CapabilityUnsupported)
        self.assertIn("AX window list", str(caught.exception))

    def test_an_exact_match_does_not_hide_a_twin_a_point_away(self):
        """Ambiguity is measured with the join's own tolerance, on both sides.

        The tolerance exists because AX and the window server can disagree
        by a rounding step mid-settle, so a window one point off the
        handle's rectangle is as plausible a match as one dead on it. The
        lookup used to take the exact match and never look at the near one
        -- which resolved a handle it could not actually tell from its
        neighbour, and let `close_window` press a button the ambiguity
        guard exists to keep it off.
        """
        mine = FakeElement(role="AXButton")
        self.node.attrs["kAXCloseButtonAttribute"] = mine
        theirs = FakeElement(role="AXButton")
        twin = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "one point over",
                "kAXPositionAttribute": point(154, 80),
                "kAXSizeAttribute": size(877, 499),
                "kAXCloseButtonAttribute": theirs,
            },
        )
        self.ax.applications[690].windows.append(twin)
        with self.assertRaises(CapabilityUnsupported) as caught:
            self.backend.close_window(self.terminal)
        self.assertIn("same rectangle", str(caught.exception))
        self.assertEqual(mine.performed, [])
        self.assertEqual(theirs.performed, [])

    def test_a_write_matches_against_a_fresh_rectangle_not_a_cached_one(self):
        """The join is re-read before a write, not only after one.

        A listing taken just before the user moved the window leaves a
        cached rectangle describing where it *was*; matched against that,
        the AX window that has moved with it is "no AX window matches its
        handle" for a window that is plainly there. The entry is replaced
        rather than mutated, because the fixture's cached list shares the
        entry dicts and an in-place edit would be visible through the stale
        cache too -- which is not how a real re-enumeration behaves.
        """
        self.backend.windows()
        self.assertIn("onscreen", self.backend._snapshots)
        self.quartz.onscreen[0] = window(48, 690, "Terminal", (400, 300, 877, 499))
        self.node.attrs["kAXPositionAttribute"] = point(400, 300)
        self.backend.minimize_window(self.terminal)
        self.assertEqual(self.node.written[-1], ("kAXMinimizedAttribute", True))

    def test_a_stale_rectangle_cannot_aim_a_write_at_a_neighbour(self):
        """The worse half of the same staleness: a sibling now at the old place.

        TextEdit's doc4 is listed at (205, 145); then doc4 moves away and
        doc3 moves onto that very rectangle. Matched against the cached
        listing, the handle for doc4 resolves to whichever AX window is now
        at (205, 145) -- doc3 -- and the minimize lands on the wrong
        document. Re-reading first, the handle's rectangle is doc4's new one
        and the write reaches doc4.
        """
        doc4 = next(w for w in self.backend.windows() if w.handle == 268)
        doc4_node, doc3_node = self.ax.applications[2829].windows[:2]
        self.quartz.onscreen[1] = window(268, 2829, "TextEdit", (600, 400, 673, 439))
        self.quartz.onscreen[2] = window(265, 2829, "TextEdit", (205, 145, 673, 439))
        doc4_node.attrs["kAXPositionAttribute"] = point(600, 400)
        doc3_node.attrs["kAXPositionAttribute"] = point(205, 145)
        self.backend.minimize_window(doc4)
        self.assertEqual(doc4_node.written, [("kAXMinimizedAttribute", True)])
        self.assertEqual(doc3_node.written, [], "minimized the neighbour")

    def test_every_write_needs_the_grant(self):
        # The capability set and the code agreeing: without Accessibility these refuse
        # before touching AX, which is what `_AX_ONLY` promises.
        backend = self.make(trusted=False, onscreen=self.onscreen_windows())
        window = macos.Window(48, backend, pid=690)
        for call in (
            lambda: backend.move_window(window, 1, 1),
            lambda: backend.resize_window(window, 1, 1),
            lambda: backend.minimize_window(window),
            lambda: backend.close_window(window),
        ):
            with self.assertRaises(CapabilityUnsupported):
                call()

    def test_raising_a_window_uses_the_action_ax_publishes(self):
        # Measured live: Terminal's window reports `['raise']` and accepts it.
        self.backend.activate_window(self.terminal)
        self.assertEqual(self.node.performed, ["AXRaise"])
        self.assertEqual(self.backend._snapshots, {})

    def test_raising_a_window_also_activates_its_application(self):
        # The two answer different questions and a caller wants both: AXRaise picks
        # which window comes forward, and the application activation is what gives it
        # the key window -- where `CGEventPost(kCGHIDEventTap, ...)` actually delivers
        # keys. Confirmed live on macOS 26.7: after an AXRaise alone the window is
        # visibly in front and `active_window` names it, while typed text still goes
        # to whatever application was frontmost before.
        running = mock.Mock()
        running.activateWithOptions_.return_value = True
        appkit = types.SimpleNamespace(
            NSApplicationActivateAllWindows=1 << 9,
            NSRunningApplication=mock.Mock(
                runningApplicationWithProcessIdentifier_=mock.Mock(return_value=running)
            ),
        )
        with mock.patch.dict(sys.modules, {"AppKit": appkit}):
            self.backend.activate_window(self.terminal)
        self.assertEqual(self.node.performed, ["AXRaise"])
        running.activateWithOptions_.assert_called_once_with(1 << 9)

    def test_a_raise_without_an_activation_is_a_refusal_not_a_success(self):
        # The trap this method's own docstring describes: after an AXRaise
        # alone the window is visibly in front and `active_window` names it,
        # while typed text still goes to whatever was frontmost before. That
        # used to return normally, so the caller was told the window was
        # activated and then typed into a different application.
        running = mock.Mock()
        running.activateWithOptions_.return_value = False
        appkit = types.SimpleNamespace(
            NSApplicationActivateAllWindows=1 << 9,
            NSRunningApplication=mock.Mock(
                runningApplicationWithProcessIdentifier_=mock.Mock(return_value=running)
            ),
        )
        with (
            mock.patch.dict(sys.modules, {"AppKit": appkit}),
            mock.patch.object(self.backend, "_set", return_value=1),
            self.assertRaises(PyGUITestError) as refusal,
        ):
            self.backend.activate_window(self.terminal)
        # The raise did happen and the message says so, since the window has
        # really moved.
        self.assertEqual(self.node.performed, ["AXRaise"])
        self.assertIn("was raised", str(refusal.exception))
        self.assertIn("keyboard input", str(refusal.exception))
        # Never CapabilityUnsupported -- that is what keeps focus_window's
        # retry loop retrying; see activate_window's docstring.
        self.assertNotIsInstance(refusal.exception, CapabilityUnsupported)

    def test_a_window_with_no_owning_process_fails_fast(self):
        # The opposite case: pid is None is permanent for the handle --
        # there is nothing to activate -- so it keeps the
        # CapabilityUnsupported fast-fail that lets focus_window give up at
        # once instead of retrying an answer that cannot change.
        window = macos.Window(48, self.backend, pid=None)
        with (
            mock.patch.object(self.backend, "_entry_for", return_value={}),
            self.assertRaises(CapabilityUnsupported) as refusal,
        ):
            self.backend.activate_window(window)
        self.assertIn("no owning process", str(refusal.exception))

    def test_an_activation_without_a_raise_still_succeeds(self):
        # The other half: AX refusing the raise is not fatal, because the
        # application activation is the part that decides where keys go.
        backend = self.make(
            trusted=False,
            onscreen=self.onscreen_windows(),
            applications=self.applications(),
        )
        window = macos.Window(48, backend, pid=690)
        running = mock.Mock()
        running.activateWithOptions_.return_value = True
        appkit = types.SimpleNamespace(
            NSApplicationActivateAllWindows=1 << 9,
            NSRunningApplication=mock.Mock(
                runningApplicationWithProcessIdentifier_=mock.Mock(return_value=running)
            ),
        )
        with mock.patch.dict(sys.modules, {"AppKit": appkit}):
            backend.activate_window(window)  # must not raise

    def test_activating_a_window_the_server_no_longer_lists_is_a_refusal(self):
        gone = macos.Window(9999, self.backend, pid=2829)
        with self.assertRaises(WindowNotFound):
            self.backend.activate_window(gone)

    def test_activation_without_appkit_writes_the_frontmost_attribute(self):
        # `WINDOW_ACTIVATE` is in `_UNGATED` because this route needs nothing: no
        # grant, so no `AXRaise`, and no AppKit, so the application element is asked
        # to come forward instead.
        #
        # AppKit is patched out rather than left to the machine, which is how this test
        # was written wrong: on a Mac `NSRunningApplication` answers -- pid 690 is a
        # live Terminal on the machine this was measured on -- so the route below never
        # ran and the assertion failed on the one platform the code is written for,
        # while passing on a CI runner where the import cannot succeed. Found by
        # running the suite on the macOS 26.7 VM.
        backend = self.make(
            trusted=False,
            onscreen=self.onscreen_windows(),
            applications=self.applications(),
        )
        window = macos.Window(48, backend, pid=690)
        with mock.patch.object(macos, "_import", return_value=None):
            backend.activate_window(window)
        app = self.ax.applications[690]
        self.assertEqual(app.written[-1], ("kAXFrontmostAttribute", True))

    def test_activation_prefers_appkit_over_any_ax_write(self):
        # The other half of the same branch, and the one a Mac takes: bringing an
        # application forward through AppKit is the documented way and needs no grant
        # at all, so it is tried first and AX is not written to when it answers.
        backend = self.make(
            trusted=False,
            onscreen=self.onscreen_windows(),
            applications=self.applications(),
        )
        window = macos.Window(48, backend, pid=690)
        running = mock.Mock()
        running.activateWithOptions_.return_value = True
        appkit = types.SimpleNamespace(
            NSApplicationActivateAllWindows=1 << 9,
            NSRunningApplication=mock.Mock(
                runningApplicationWithProcessIdentifier_=mock.Mock(return_value=running)
            ),
        )
        with mock.patch.dict(sys.modules, {"AppKit": appkit}):
            backend.activate_window(window)
        running.activateWithOptions_.assert_called_once_with(1 << 9)
        self.assertEqual(self.ax.applications[690].written, [])

    @staticmethod
    def _appkit_that_activates():
        """An `AppKit` whose activation succeeds, for the tests below.

        Patched in rather than left to the machine for the reason
        `test_activation_without_appkit_writes_the_frontmost_attribute` gives:
        on a Mac the real one answers for a live pid, so the route under
        test would not be the one that ran.
        """
        running = mock.Mock()
        running.activateWithOptions_.return_value = True
        return types.SimpleNamespace(
            NSApplicationActivateAllWindows=1 << 9,
            NSRunningApplication=mock.Mock(
                runningApplicationWithProcessIdentifier_=mock.Mock(return_value=running)
            ),
        )

    def _give_terminal_a_twin(self, in_front):
        """A second Terminal window on the Terminal window's own rectangle.

        Both halves of the join: the AX list gains a window the tolerance
        cannot tell from the first, and the window server lists number 49 at
        the same bounds -- in front of 48 or behind it, which is the
        difference the activation has to notice.
        """
        twin = FakeElement(
            role="AXWindow",
            attrs={
                "kAXTitleAttribute": "another shell, same place",
                "kAXPositionAttribute": self.node.attrs["kAXPositionAttribute"],
                "kAXSizeAttribute": self.node.attrs["kAXSizeAttribute"],
            },
            actions=("AXRaise",),
        )
        self.ax.applications[690].windows.append(twin)
        entry = window(49, 690, "Terminal", (153, 79, 877, 499))
        self.quartz.onscreen.insert(0 if in_front else 1, entry)
        self.quartz.everything.insert(0 if in_front else 1, entry)
        self.backend._forget_windows()
        return twin

    def test_activating_a_window_behind_its_indistinguishable_twin_is_refused(self):
        """The question CodeRabbit asked, answered by refusing.

        Two Terminal windows share one rectangle and the other one is in
        front. The raise cannot be aimed -- the join reports the pair as
        ambiguous -- and AppKit brings the application forward in the order
        it already had, so the twin takes the key window and the keystrokes.
        That used to return normally: the caller was told window 48 was
        activated and then typed into 49. Now it is a `CapabilityUnsupported`
        -- structural, since a retry meets the same shared rectangle -- that
        names the window that did come forward and why the raise was
        unavailable, and no raise is attempted on a guess.
        """
        twin = self._give_terminal_a_twin(in_front=True)
        with (
            mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}),
            self.assertRaises(CapabilityUnsupported) as refusal,
        ):
            self.backend.activate_window(self.terminal)
        self.assertIs(refusal.exception.capability, Capability.WINDOW_ACTIVATE)
        self.assertIn("same rectangle", str(refusal.exception))
        self.assertIn("49", str(refusal.exception))
        self.assertEqual(self.node.performed, [], "raised on a guess")
        self.assertEqual(twin.performed, [], "raised the *other* window")

    def test_activating_an_ambiguous_window_that_is_already_in_front_succeeds(self):
        """The same pair, the other way round: the activation did activate it.

        Window 48 is the front of its application, so bringing the
        application forward is enough -- keys reach 48 -- and refusing
        would turn a working activation into a failure over a raise that
        had nothing to do.
        """
        twin = self._give_terminal_a_twin(in_front=False)
        with mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}):
            self.backend.activate_window(self.terminal)  # must not raise
        self.assertEqual(self.node.performed, [])
        self.assertEqual(twin.performed, [])

    def test_a_raise_the_window_server_does_not_show_is_refused(self):
        """An accepted `AXRaise` is not proof the window came forward.

        Measured live on Sequoia 15.8.1: `AXRaise` on a *minimized* window
        answers success and leaves it minimized. The raise shortcut
        trusted that answer and returned, so `focus_window` reported True
        for a window that is not on screen and takes no keys. The window's
        own on-screen field is what settles it -- not its application's
        front window, which a sibling would satisfy.
        """
        onscreen = [w for w in self.onscreen_windows() if w["kCGWindowNumber"] != 48]
        minimized = window(48, 690, "Terminal", (153, 79, 877, 499), onscreen=None)
        backend = self.make(
            onscreen=onscreen,
            everything=onscreen + [minimized],
            applications=self.applications(),
        )
        handle = macos.Window(48, backend, pid=690)
        node = self.ax.applications[690].windows[0]
        with (
            mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}),
            self.assertRaises(CapabilityUnsupported) as refusal,
        ):
            backend.activate_window(handle)
        self.assertEqual(node.performed, ["AXRaise"], "the raise was not even tried")
        self.assertIn("does not show the window", str(refusal.exception))

    def test_activating_a_window_whose_application_shows_nothing_is_refused(self):
        """Frontmost with no window is not focused.

        A minimized or hidden window cannot be focused by bringing its
        application forward: the application takes the front with nothing
        on screen, and keys reach no window of it. `_front_of_application`
        answers None for that, which used to fall off the end of the method
        as success -- so `focus_window` returned True about a window the
        user cannot even see.
        """
        backend = self.make(
            trusted=False,
            onscreen=[],
            everything=[
                window(255, 2829, "TextEdit", (0, 300, 500, 500), onscreen=None)
            ],
        )
        with (
            mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}),
            self.assertRaises(CapabilityUnsupported) as refusal,
        ):
            backend.activate_window(macos.Window(255, backend, pid=2829))
        self.assertIn("no visible window of it", str(refusal.exception))
        self.assertIn("minimize_window", str(refusal.exception))

    def test_a_sibling_coming_forward_after_an_unreadable_list_is_retryable(self):
        """A read that failed says nothing about the application's windows.

        The same shape as the ambiguity refusal above -- a sibling takes
        the front after AppKit brings the application forward -- but the
        reason the raise could not be aimed is a `kAXWindowsAttribute` read
        that failed, which a moment later may well succeed. Reported as
        `CapabilityUnsupported` it made `Session.focus_window` give up at
        once; as a `PyGUITestError` the same call tries again.
        """
        self._give_terminal_a_twin(in_front=True)
        self.ax.applications[690].error = -25204
        with (
            mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}),
            self.assertRaises(PyGUITestError) as refusal,
        ):
            self.backend.activate_window(self.terminal)
        self.assertNotIsInstance(refusal.exception, CapabilityUnsupported)
        self.assertIn("AX window list", str(refusal.exception))
        self.assertEqual(self.node.performed, [], "raised on a guess")

    def test_an_ungranted_activation_of_a_rear_window_is_refused(self):
        """Without the grant there is no raise at all, and the same check applies.

        TextEdit has four windows up and 265 is second from the front;
        activating it grant-free brings TextEdit forward with 268 still on
        top, so 268 gets the keys. The refusal says the grant is what was
        missing, which is what a caller can act on.
        """
        backend = self.make(trusted=False, onscreen=self.onscreen_windows())
        with (
            mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}),
            self.assertRaises(CapabilityUnsupported) as refusal,
        ):
            backend.activate_window(macos.Window(265, backend, pid=2829))
        self.assertIn("Accessibility grant", str(refusal.exception))
        self.assertIn("268", str(refusal.exception))

    def test_an_ungranted_activation_of_the_front_window_succeeds(self):
        """The grant-free route keeps serving the case it can serve.

        268 *is* TextEdit's front window, so activating the application is
        activating it, several siblings or not.
        """
        backend = self.make(trusted=False, onscreen=self.onscreen_windows())
        with mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}):
            backend.activate_window(macos.Window(268, backend, pid=2829))

    def test_a_stale_rectangle_cannot_aim_a_raise_at_a_neighbour(self):
        """The activation re-reads the join like every other write does.

        The same swap as the minimize test above: doc4 listed at (205, 145),
        then doc4 and doc3 trade places. Matched against the cached listing,
        the handle for doc4 resolves to the AX window now at (205, 145) --
        doc3 -- and `AXRaise` brings the wrong document forward; worse, the
        raise having "worked" skips the front-window check that would have
        caught the sibling coming forward. Re-read first, the raise reaches
        doc4.
        """
        doc4 = next(w for w in self.backend.windows() if w.handle == 268)
        doc4_node, doc3_node = self.ax.applications[2829].windows[:2]
        doc4_node.actions.append("AXRaise")
        doc3_node.actions.append("AXRaise")
        self.quartz.onscreen[1] = window(268, 2829, "TextEdit", (600, 400, 673, 439))
        self.quartz.onscreen[2] = window(265, 2829, "TextEdit", (205, 145, 673, 439))
        doc4_node.attrs["kAXPositionAttribute"] = point(600, 400)
        doc3_node.attrs["kAXPositionAttribute"] = point(205, 145)
        with mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}):
            self.backend.activate_window(doc4)
        self.assertEqual(doc4_node.performed, ["AXRaise"])
        self.assertEqual(doc3_node.performed, [], "raised the neighbour")

    def test_a_raise_ax_refused_is_this_attempts_failure_not_the_windows(self):
        """An aimed raise AX would not complete leaves `focus_window` its retries.

        The raise reaches doc3 -- the right window, matched by its own
        rectangle -- and AX answers `-25204`, the application being busy;
        AppKit then brings TextEdit forward with 268 still on top. Before the
        front-window check existed that returned, and `focus_window` retried
        on its own focus read; refusing with `CapabilityUnsupported`, which
        `focus_window` treats as final, would have turned those retries into
        a single attempt. So it is a plain `PyGUITestError` naming AX's
        answer and the window that did come forward.
        """
        doc3 = next(w for w in self.backend.windows() if w.handle == 265)
        doc3_node = self.ax.applications[2829].windows[1]
        doc3_node.actions.append("AXRaise")
        self.ax.action_error = -25204
        with (
            mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}),
            self.assertRaises(PyGUITestError) as refusal,
        ):
            self.backend.activate_window(doc3)
        self.assertNotIsInstance(refusal.exception, CapabilityUnsupported)
        self.assertIn("AX refused to raise it", str(refusal.exception))
        self.assertIn("-25204", str(refusal.exception))
        self.assertIn("268", str(refusal.exception))
        self.assertEqual(doc3_node.performed, ["AXRaise"], "the raise was aimed")

    def test_a_successful_raise_is_trusted_over_the_window_servers_order(self):
        """When `AXRaise` was aimed and answered, the order is not re-read.

        The server's list can lag an activation; the raise is the
        measurement that the right window moved, and second-guessing it
        from a list read in the same instant would refuse working
        activations. Here the server still lists 265 behind 268 after the
        raise, and the activation is nonetheless reported as done.
        """
        doc3 = next(w for w in self.backend.windows() if w.handle == 265)
        doc3_node = self.ax.applications[2829].windows[1]
        doc3_node.actions.append("AXRaise")
        with mock.patch.dict(sys.modules, {"AppKit": self._appkit_that_activates()}):
            self.backend.activate_window(doc3)  # must not raise
        self.assertEqual(doc3_node.performed, ["AXRaise"])


class TestScreensAndThePointer(BackendTestCase):
    """The two capabilities that need no grant at all."""

    def test_a_display_is_reported_in_pixels_with_its_dpi_scale(self):
        # `base.Screen` defines width/height as physical pixels and scale as DPI/96. A
        # display whose physical size works out to 96 DPI is a scale of exactly 1.0.
        backend = self.make(
            displays=[
                display(
                    pixels=(1280, 800),
                    points=(1280.0, 800.0),
                    millimetres=(338.67, 211.67),
                )
            ]
        )
        screen = backend.screens()[0]
        self.assertEqual((screen.index, screen.width, screen.height), (0, 1280, 800))
        self.assertEqual((screen.name, screen.scale), ("main", 1.0))

    def test_the_scale_is_dpi_over_ninety_six(self):
        # 300 mm wide at 1280 pixels is 108.4 DPI, which is 1.129 of 96 -- rounded to
        # three
        # places by `_scale` rather than to a convenient-looking number.
        backend = self.make(
            displays=[display(pixels=(1280, 800), millimetres=(300.0, 190.0))]
        )
        self.assertEqual(backend.screens()[0].scale, 1.129)

    def test_a_display_with_no_physical_size_falls_back_to_its_ratio(self):
        # A virtual display reports no physical size, and the fallback is the
        # pixel-per-point ratio: 1.0 at 1x and 2.0 at 2x, which is also what the DPI
        # route gives for a typical Retina panel.
        retina = display(
            pixels=(2880, 1800), points=(1440.0, 900.0), millimetres=(0.0, 0.0)
        )
        backend = self.make(displays=[retina])
        self.assertEqual(backend.screens()[0].scale, 2.0)

    def test_only_the_main_display_is_called_main(self):
        backend = self.make(
            displays=[display(main=True), display(main=False), display(main=False)]
        )
        self.assertEqual(
            [s.name for s in backend.screens()], ["main", "display1", "display2"]
        )

    def test_one_display_means_the_region_spans_the_desktop(self):
        # desktop_region keeps the screencapture contract (the main display
        # alone), so it spans the pointer's space exactly while that is the
        # only display -- the flag the Session aim guard reads before it
        # lets that region refuse anything.
        backend = self.make(displays=[display(main=True)])
        self.assertTrue(backend.desktop_region_spans_desktop)

    def test_a_second_display_means_it_does_not(self):
        backend = self.make(displays=[display(main=True), display(main=False)])
        self.assertFalse(backend.desktop_region_spans_desktop)

    def test_an_unreadable_display_count_does_not_claim_to_span(self):
        # "Cannot count" must widen the guard that asks (it steps aside),
        # never let a main-display bound refuse a real second-display aim.
        backend = self.make(displays=[])
        self.assertFalse(backend.desktop_region_spans_desktop)

    def test_the_display_list_is_asked_for_with_a_maximum(self):
        # There is no count-only call in CoreGraphics, so the maximum is how the
        # count is obtained: `CGGetActiveDisplayList` fills up to it and answers how
        # many it used. Asking a non-existent `CGGetActiveDisplayCount` first is what
        # this replaced -- it raised `AttributeError` on the first real Mac.
        backend = self.make(displays=[display()])
        self.assertEqual(len(backend.screens()), 1)
        self.assertEqual(
            self.quartz.calls, [("CGGetActiveDisplayList", macos._MAX_ACTIVE_DISPLAYS)]
        )

    def test_no_quartz_entry_point_is_invented(self):
        """Every `self._quartz.<name>` in the module must be one it checked for.

        `available()` tests `_QUARTZ_NEEDED`, so a name outside that tuple is either a
        typo or a function the binding does not publish -- and the fake in this file
        is what decides which of the two a green suite can see.
        `CGGetActiveDisplayCount` was not in the tuple and not in Quartz, and the fake
        provided it anyway, so `screens()` passed on CI for as long as no Mac ran it.
        Reading the module's own text is the only check that scales to the next
        invented name.
        """
        import pathlib

        source = pathlib.Path(macos.__file__).read_text(encoding="utf-8")
        called = set(re.findall(r"self\._quartz\.([A-Za-z_][A-Za-z0-9_]*)", source))
        self.assertEqual(sorted(called - set(macos._QUARTZ_NEEDED)), [])

    def test_the_pointer_read_needs_no_grant(self):
        # ADR 004 §1 marks it "no grant at all", and it is the gap
        # `tests/test_macos.py` records: `macquartz` deliberately does not declare
        # `POINTER_QUERY`, and this backend is the one that does.
        backend = self.make(trusted=False)
        self.assertEqual(backend.pointer_position(), (11, 22))
        self.assertIn(Capability.POINTER_QUERY, backend.capabilities)


def counting(original, log):
    """A fake attribute read that records the name of the attribute it was asked for."""

    def read(element, attribute, out):
        log.append(attribute.name)
        return original(element, attribute, out)

    return read


def failing_once(original, code, attribute=None):
    """A fake read answering `code` once per attribute, then the real thing.

    What a *busy* application looks like from here: `-25204`
    (`kAXErrorCannotComplete`, "the messaging failed") on one attempt and the
    attribute itself on the next -- measured on the live machine from
    `kAXFocusedApplicationAttribute` on consecutive runs, which is the
    measurement `macos._AX_TRANSIENT` is built on. `attribute` narrows it to
    one name; the default fails the first read of every name it sees.
    """
    failed = set()

    def read(element, attr, out):
        if attribute in (None, attr.name) and attr.name not in failed:
            failed.add(attr.name)
            return (code, None)
        return original(element, attr, out)

    return read


class TestWindowCapture(BackendTestCase):
    """`screencapture -l`: the one route where this backend owns the pixels.

    Driven through `capture.py`'s own `_run_tool`, patched, so what is under test
    is the wiring -- which number goes to which command line, and that the grant is
    checked before the tool is spawned. The runner itself, its timeout and its two
    failure messages have their own tests in `tests/test_capture.py`.

    The question a fake cannot answer is the one this route still carries: what
    `-l` hands back for a real window -- whether the drop shadow comes with it, and
    whether the image is `geometry()`'s rectangle or the window's frame around
    that. Both are live-Mac measurements, and until one exists the image's content
    is trusted while its dimensions are not.
    """

    def make_capturing(self, granted=True, **kwargs):
        """A backend, and the argv of every tool invocation it makes.

        `granted` patches the Screen Recording preflight, for the same reason the
        AX one is patched by `make`: the real answer on anything but a Mac is no,
        and the gate is deliberately checked before the tool would run.
        """
        backend = self.make(**kwargs)
        calls = []

        def run_tool(argv):
            calls.append(argv)
            with open(argv[-1], "w", encoding="utf-8") as handle:
                handle.write("png-ish")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        patched = mock.patch.object(capture_backend, "_run_tool", run_tool)
        patched.start()
        self.addCleanup(patched.stop)
        allowed = mock.patch(
            "pyguitest.backends._macapi.screen_recording_allowed",
            return_value=granted,
        )
        allowed.start()
        self.addCleanup(allowed.stop)
        return backend, calls

    def destination(self):
        """An empty file to write a fake screenshot into, cleaned up after."""
        descriptor, path = tempfile.mkstemp(suffix=".png")
        os.close(descriptor)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        return path

    def test_the_capability_is_declared_with_and_without_the_ax_grant(self):
        # Screen Recording gates this route and Accessibility does not, so the AX
        # preflight has nothing to say about it. Declared either way, and refused at
        # the call -- ADR 004 §6 is about what AX gates and no more.
        self.assertIn(Capability.WINDOW_CAPTURE, self.make().capabilities)
        self.assertIn(Capability.WINDOW_CAPTURE, self.make(trusted=False).capabilities)

    def test_maximize_is_never_claimed(self):
        # macOS zoom is a fit-to-content, not a maximize; the Session
        # docstring promises the capability is withheld here, grant or no
        # grant, and this is the pin on that promise.
        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.make().capabilities)
        self.assertNotIn(
            Capability.WINDOW_MAXIMIZE, self.make(trusted=False).capabilities
        )

    def test_a_window_is_captured_by_the_number_it_carries(self):
        backend, calls = self.make_capturing(onscreen=self.onscreen_windows())
        window = backend.windows()[-1]  # Terminal, whose number is 48.
        path = self.destination()
        self.assertEqual(backend.capture(window=window, path=path), path)
        self.assertEqual(calls, [["screencapture", "-x", "-o", "-l", "48", path]])

    def test_a_raw_handle_is_taken_as_itself(self):
        # `_issuer` allows a caller who passed a handle rather than a Window, and
        # this is the member a composite hands such a handle to.
        backend, calls = self.make_capturing(onscreen=self.onscreen_windows())
        path = self.destination()
        backend.capture(window=265, path=path)
        self.assertEqual(calls, [["screencapture", "-x", "-o", "-l", "265", path]])

    def test_a_closed_window_is_window_not_found_and_spawns_nothing(self):
        backend, calls = self.make_capturing(onscreen=self.onscreen_windows())
        with self.assertRaises(WindowNotFound):
            backend.capture(window=999999, path=self.destination())
        self.assertEqual(calls, [])

    def test_a_window_closing_while_the_tool_runs_is_not_a_black_image(self):
        # The tool exits 0 and writes a black picture of the right size, so
        # only the window list can tell.
        backend, calls = self.make_capturing(onscreen=self.onscreen_windows())
        window = backend.windows()[-1]
        entry = backend._entry_for(window.handle)
        with mock.patch.object(backend, "_entry_for", side_effect=[entry, None]):
            with self.assertRaises(WindowNotFound):
                backend.capture(window=window, path=self.destination())
        self.assertEqual(len(calls), 1)

    def test_a_denied_grant_refuses_before_the_tool_is_spawned(self):
        # A denied Screen Recording grant is exit 0 and a black image, so the gate
        # has to come first: nothing after it could tell that the tool had failed.
        backend, calls = self.make_capturing(
            granted=False, onscreen=self.onscreen_windows()
        )
        path = self.destination()
        with self.assertRaises(PermissionRequired) as raised:
            backend.capture(window=backend.windows()[-1], path=path)
        self.assertIn("Screen Recording", str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(os.path.getsize(path), 0)

    def test_a_tool_that_writes_nothing_is_caught(self):
        # Exit 0 alone has already been measured to mean nothing on a Linux desktop;
        # this route shares that check rather than re-deriving it.
        backend = self.make(onscreen=self.onscreen_windows())
        path = self.destination()
        allowed = mock.patch(
            "pyguitest.backends._macapi.screen_recording_allowed", return_value=True
        )
        allowed.start()
        self.addCleanup(allowed.stop)
        patched = mock.patch.object(
            capture_backend,
            "_run_tool",
            lambda argv: types.SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        patched.start()
        self.addCleanup(patched.stop)
        with self.assertRaises(PyGUITestError) as raised:
            backend.capture(window=backend.windows()[-1], path=path)
        self.assertIn("exited successfully but left", str(raised.exception))

    def test_whole_screen_capture_names_the_backend_that_serves_it(self):
        # Refused naming the route that does serve it, rather than reported as a
        # capability this backend does not declare: on a Mac a missing grant and a
        # missing route are different problems, and the tool that ships with the OS
        # needs nothing from here.
        backend, calls = self.make_capturing()
        with self.assertRaises(CapabilityUnsupported) as raised:
            backend.capture(path=self.destination())
        self.assertIn("capture:screencapture", str(raised.exception))
        self.assertEqual(calls, [])

    def test_a_region_beside_a_window_is_refused(self):
        backend, calls = self.make_capturing(onscreen=self.onscreen_windows())
        with self.assertRaises(ValueError):
            backend.capture(
                window=backend.windows()[-1],
                region=(0, 0, 5, 5),
                path=self.destination(),
            )
        self.assertEqual(calls, [])

    def test_a_composite_routes_a_macos_window_here_rather_than_to_the_crop(self):
        # The reason the capability is declared on the backend that issues the
        # handles: route one of `CompositeBackend.capture` passes a window back only
        # to the member that issued it, so with the provider anywhere else this window
        # would be resolved to a rectangle and cropped out of a screen shot instead --
        # occluder and all.
        backend, calls = self.make_capturing(onscreen=self.onscreen_windows())
        tool = next(t for t in tools.CAPTURE_TOOLS if t.name == "screencapture")
        cropped = []
        composite = CompositeBackend(
            [backend, ToolCaptureBackend(tool, runner=cropped.append)]
        )
        path = self.destination()
        self.assertEqual(
            composite.capture(window=backend.windows()[-1], path=path), path
        )
        self.assertEqual(calls, [["screencapture", "-x", "-o", "-l", "48", path]])
        self.assertEqual(cropped, [])


class TestElementReading(BackendTestCase):
    """One AX element, read through the Element interface."""

    def setUp(self):
        self.backend = self.make()

    def element(self, **kwargs):
        """An Element over a fake node built from `kwargs`."""
        return macos.Element(FakeElement(**kwargs), self.backend)

    def test_a_role_is_translated_rather_than_passed_through(self):
        self.assertEqual(self.element(role="AXButton").role, Role.PUSH_BUTTON)
        self.assertEqual(self.element(role="AXTextField").role, Role.ENTRY)
        self.assertEqual(self.element(role="AXWindow").role, Role.WINDOW)

    def test_a_window_whose_subrole_says_dialog_is_a_dialog(self):
        """The one place AX publishes it, and the table used to miss it entirely.

        Measured on macOS 15.8.1: a dialog raised in the logged-in session
        read `role='AXWindow' subrole='AXSystemDialog'`, where a Terminal
        window read `AXWindow`/`AXStandardWindow`. `_AX_ROLES` has carried
        `AXDialog` and `AXSystemDialog` since this backend landed and nothing
        ever matched them -- those names arrive as a *subrole*, so every Mac
        modal was reported as a plain `window`.
        """
        for subrole in ("AXDialog", "AXSystemDialog"):
            node = self.element(role="AXWindow", attrs={"kAXSubroleAttribute": subrole})
            self.assertEqual(node.role, Role.DIALOG, subrole)

    def test_an_ordinary_windows_subrole_leaves_it_a_window(self):
        for subrole in (
            "AXStandardWindow",
            "AXFloatingWindow",
            "AXSystemFloatingWindow",
            # A subrole this table has never heard of is not evidence of
            # anything, and neither is one the element does not publish.
            "AXSomethingNew",
            "",
        ):
            node = self.element(role="AXWindow", attrs={"kAXSubroleAttribute": subrole})
            self.assertEqual(node.role, Role.WINDOW, subrole)
        self.assertEqual(self.element(role="AXWindow").role, Role.WINDOW)

    def test_a_sheet_is_still_a_dialog_by_its_role_alone(self):
        # AXSheet really is a *role*, unlike the two above, and a sheet is the
        # modal shape AppKit attaches to a window.
        self.assertEqual(self.element(role="AXSheet").role, Role.DIALOG)

    def test_a_checkbox_whose_subrole_says_switch_is_a_switch(self):
        # Measured on macOS 26 (System Settings, Desktop & Dock): eleven
        # AXCheckBox/AXSwitch toggles, one plain AXCheckBox beside them.
        node = self.element(
            role="AXCheckBox", attrs={"kAXSubroleAttribute": "AXSwitch"}
        )
        self.assertEqual(node.role, Role.SWITCH)

    def test_a_checkbox_without_the_subrole_stays_a_check_box(self):
        # The other half of the same measurement: "In Stage Manager" in that
        # pane publishes no subrole at all.
        self.assertEqual(self.element(role="AXCheckBox").role, Role.CHECK_BOX)
        node = self.element(role="AXCheckBox", attrs={"kAXSubroleAttribute": ""})
        self.assertEqual(node.role, Role.CHECK_BOX)

    def test_a_native_password_field_is_told_by_its_subrole(self):
        # NSSecureTextField, measured on macOS 26: role AXTextField. It read
        # back as `entry`, so a recorder asking "is this a password" got no.
        secret = self.element(
            role="AXTextField", attrs={"kAXSubroleAttribute": "AXSecureTextField"}
        )
        self.assertEqual(secret.role, Role.PASSWORD_TEXT)
        self.assertEqual(self.element(role="AXTextField").role, Role.ENTRY)
        for asked, found in (
            (Role.PASSWORD_TEXT, True),
            (Role.ENTRY, False),
            ("AXTextField", True),
        ):
            with self.subTest(asked=asked):
                matches = self.backend._build_predicate(asked, *[None] * 5)
                self.assertIs(matches(secret), found)

    def test_a_qt_password_field_is_told_by_its_description(self):
        # Qt 6.12 publishes no subrole, and describes the field in the words
        # AppKit has for that subrole, whatever the language.
        words = {"AXSecureTextField": "gesichertes Textfeld", None: "Textfeld"}
        appkit = types.SimpleNamespace(
            NSAccessibilityRoleDescription=lambda _role, subrole: words[subrole]
        )
        with mock.patch.dict(sys.modules, {"AppKit": appkit}):
            self.backend._secure_words = macos._secure_description()
        for described, role in (
            ("gesichertes Textfeld", Role.PASSWORD_TEXT),
            ("Textfeld", Role.ENTRY),
        ):
            with self.subTest(described=described):
                field = self.element(
                    role="AXTextField",
                    attrs={"kAXRoleDescriptionAttribute": described},
                )
                self.assertEqual(field.role, role)

    def test_a_system_with_one_description_for_both_decides_nothing_by_it(self):
        appkit = types.SimpleNamespace(
            NSAccessibilityRoleDescription=lambda _role, _subrole: "text field"
        )
        with mock.patch.dict(sys.modules, {"AppKit": appkit}):
            self.assertIsNone(macos._secure_description())

    def test_only_the_subrole_consulting_roles_pay_for_the_read(self):
        """The cost, kept where it earns itself -- as `_AX_PARENT_ROLES` does.

        A tree walk reads the role of everything; a subrole read on every one
        of those would be a second round trip per element for an answer only
        a window or a checkbox can give.
        """
        button = FakeElement(role="AXButton")
        macos.Element(button, self.backend).role
        reads = [name for name in button.attrs if name]
        self.assertNotIn("kAXSubroleAttribute", button.attrs)
        self.assertEqual(reads, ["kAXRoleAttribute"])

    def test_a_title_is_the_name_and_a_description_is_the_fallback(self):
        # Measured: a control drawn as an image has no title and publishes its label as
        # a
        # description, which is then the only name it has.
        titled = self.element(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        described = self.element(
            role="AXButton", attrs={"kAXDescriptionAttribute": "Save"}
        )
        self.assertEqual(titled.name, "Save")
        self.assertEqual(described.name, "Save")
        self.assertEqual(self.element(role="AXButton").name, "")

    def test_an_attribute_with_no_value_reads_as_empty(self):
        # -25212, measured on Finder: the attribute is there and has no value, which is
        # the same answer as not publishing it at all for a caller asking for a title.
        node = self.element(role="AXWindow", attrs={"kAXTitleAttribute": None})
        self.assertEqual(node.name, "")

    def test_an_element_that_has_gone_is_not_alive_and_has_no_role(self):
        # Measured: a dead element answers -25202 for everything, and that is the case
        # `alive` exists to turn into a clean answer instead of an exception.
        dead = FakeElement(role="AXButton")
        dead.error = -25202
        element = macos.Element(dead, self.backend)
        self.assertFalse(element.alive)
        self.assertEqual(element.role, "unknown")

    def test_a_process_that_will_not_answer_reports_not_alive(self):
        # -25204, measured on the Window Server's own pid: nothing can be read through
        # it either, so a caller holding a stale widget is better told so.
        silent = FakeElement(role="AXButton")
        silent.error = -25204
        self.assertFalse(macos.Element(silent, self.backend).alive)

    def test_a_live_element_is_alive(self):
        self.assertTrue(self.element(role="AXButton").alive)

    def test_text_is_the_string_that_attribute_holds(self):
        # Measured: a text area answers its whole document, and a static text answers
        # the
        # string it shows -- which is why a label has text here where at-spi's would be
        # None, and what `base.Element.text` asks for.
        holding = self.element(role="AXTextArea", attrs={"kAXValueAttribute": "hello"})
        self.assertEqual(holding.text, "hello")
        self.assertIsNone(self.element(role="AXTextArea").text)
        self.assertIsNone(
            self.element(role="AXSlider", attrs={"kAXValueAttribute": 3}).text
        )

    def test_a_number_is_the_value_and_a_string_is_not(self):
        # One attribute read two ways: AX puts a number in it for a slider and a string
        # for anything holding text, so what a caller gets is decided by what the
        # element
        # published. A bool is excluded even though Python counts it as an int -- a
        # check
        # box's 0/1 is `checked`'s answer.
        self.assertEqual(
            self.element(role="AXSlider", attrs={"kAXValueAttribute": 0.5}).value, 0.5
        )
        self.assertIsNone(
            self.element(role="AXSlider", attrs={"kAXValueAttribute": "0.5"}).value
        )
        self.assertIsNone(
            self.element(role="AXCheckBox", attrs={"kAXValueAttribute": True}).value
        )

    def test_a_checkbox_answers_checked_from_its_value(self):
        off = self.element(role="AXCheckBox", attrs={"kAXValueAttribute": 0})
        on = self.element(role="AXCheckBox", attrs={"kAXValueAttribute": 1})
        self.assertIs(off.checked, False)
        self.assertIs(on.checked, True)
        self.assertTrue(on.checkable)

    def test_a_switch_stays_checkable_now_that_its_subrole_refines_the_role(self):
        # The subrole turned AXCheckBox/AXSwitch's *role* into `switch`; the
        # checkable gate is on the role, so the switch had to follow it --
        # it reads and writes kAXValueAttribute exactly as a check box does.
        switch = self.element(
            role="AXCheckBox",
            attrs={"kAXSubroleAttribute": "AXSwitch", "kAXValueAttribute": 1},
        )
        self.assertEqual(switch.role, Role.SWITCH)
        self.assertTrue(switch.checkable)
        self.assertIs(switch.checked, True)

    def test_an_outline_rows_activation_is_still_its_selection(self):
        # The container refinement renamed an outline's row to `tree item`;
        # the press-is-selection set carries the new name, as data, so
        # select() on one keeps its fallback instead of a typed refusal.
        self.assertIn(Role.TREE_ITEM, macos._AX_SELECT_BY_PRESS)
        self.assertIn(Role.LIST_ITEM, macos._AX_SELECT_BY_PRESS)
        self.assertIn(Role.TABLE_ROW, macos._AX_SELECT_BY_PRESS)

    def test_a_menu_items_tick_is_its_checked_state(self):
        # AX splits what at-spi calls one state: a menu item carries a mark character
        # rather than a value, and its role is `menu item` either way -- which is
        # exactly
        # why `checkable` asks the attribute as well as the role.
        ticked = self.element(
            role="AXMenuItem", attrs={"kAXMenuItemMarkCharAttribute": "\u2713"}
        )
        clear = self.element(
            role="AXMenuItem", attrs={"kAXMenuItemMarkCharAttribute": ""}
        )
        self.assertIs(ticked.checked, True)
        self.assertIs(clear.checked, False)
        self.assertTrue(ticked.checkable)

    def test_an_element_with_nothing_to_check_answers_none(self):
        self.assertIsNone(self.element(role="AXButton").checked)
        self.assertFalse(self.element(role="AXButton").checkable)

    def test_selection_answers_from_the_attribute_being_published(self):
        # "Is it published" is the signal `select` acts on, so `selectable` and the
        # write
        # underneath it cannot disagree -- a difference from `checkable`, whose
        # role-based
        # half has no such guarantee.
        row = self.element(role="AXRow", attrs={"kAXSelectedAttribute": True})
        self.assertIs(row.selected, True)
        self.assertTrue(row.selectable)
        button = self.element(role="AXButton")
        self.assertIsNone(button.selected)
        self.assertFalse(button.selectable)

    def test_a_native_tab_says_whether_it_is_the_open_one(self):
        # Cocoa publishes no AXSelected for a tab and puts 0/1 in AXValue; Qt
        # publishes neither.
        opened, other, qt = (
            FakeElement(role="AXRadioButton", attrs=attrs)
            for attrs in ({"kAXValueAttribute": 1}, {"kAXValueAttribute": 0}, {})
        )
        FakeElement(role="AXTabGroup", children=[opened, other, qt])
        backend = self.make()
        for tab, expected in ((opened, True), (other, False), (qt, None)):
            with self.subTest(expected=expected):
                self.assertIs(macos.Element(tab, backend).selected, expected)

    def test_a_tab_that_publishes_its_selection_is_taken_at_its_word(self):
        tab = FakeElement(
            role="AXRadioButton",
            attrs={"kAXSelectedAttribute": True, "kAXValueAttribute": 0},
        )
        FakeElement(role="AXTabGroup", children=[tab])
        self.assertIs(macos.Element(tab, self.make()).selected, True)

    def test_a_radio_button_outside_a_tab_row_is_checked_not_selected(self):
        radio = macos.Element(
            FakeElement(role="AXRadioButton", attrs={"kAXValueAttribute": 1}),
            self.make(),
        )
        self.assertIs(radio.checked, True)
        self.assertIsNone(radio.selected)

    def test_disclosure_state_answers_none_where_nothing_publishes_it(self):
        # Measured, and the reason the interface asks a caller to read `expandable`
        # first: an outline row answers the attribute where the application propagates
        # it
        # and does not publish it at all where it does not.
        open_item = self.element(
            role="AXDisclosureTriangle", attrs={"kAXExpandedAttribute": True}
        )
        self.assertIs(open_item.expanded, True)
        self.assertTrue(open_item.expandable)
        self.assertIsNone(self.element(role="AXRow").expanded)
        self.assertFalse(self.element(role="AXRow").expandable)

    def test_enabled_defaults_to_true_where_nothing_answers(self):
        # The leniency uia.py shows for the same reason: a caller about to act on the
        # element is better served by trying than by a false "it is disabled".
        self.assertTrue(self.element(role="AXButton").enabled)
        disabled = self.element(role="AXButton", attrs={"kAXEnabledAttribute": False})
        self.assertFalse(disabled.enabled)

    def test_the_description_is_the_help_text_first(self):
        # `kAXHelpAttribute` is the tooltip; a Mac also publishes one description string
        # for "what this control is for", which `name` falls back to. The overlap is the
        # platform's rather than this module's.
        both = self.element(
            role="AXButton",
            attrs={"kAXHelpAttribute": "tooltip", "kAXDescriptionAttribute": "label"},
        )
        self.assertEqual(both.description, "tooltip")
        described = self.element(
            role="AXButton", attrs={"kAXDescriptionAttribute": "label"}
        )
        self.assertEqual(described.description, "label")

    def test_the_pid_comes_from_the_element(self):
        self.assertEqual(self.element(role="AXButton", pid=690).pid, 690)
        self.assertIsNone(self.element(role="AXButton").pid)

    def test_identifying_attributes_are_read_once_and_state_every_time(self):
        # The split the measured cost makes necessary: 1.83 ms per read over SSH, and a
        # search asks for an element's role twice. State is the other half of it -- a
        # remembered `checked` would describe the world before the click that changed
        # it.
        node = FakeElement(role="AXCheckBox", attrs={"kAXValueAttribute": 0})
        element = macos.Element(node, self.backend)
        reads = []
        original = self.ax.AXUIElementCopyAttributeValue
        self.ax.AXUIElementCopyAttributeValue = counting(original, reads)
        element.role, element.role
        element.name, element.name
        element.checked, element.checked
        self.assertEqual(reads.count("kAXRoleAttribute"), 1)
        self.assertEqual(reads.count("kAXTitleAttribute"), 1)
        self.assertEqual(reads.count("kAXValueAttribute"), 2)

    def test_the_value_a_control_holds_is_read_every_time(self):
        # The half of the split above that was wrong: kAXValueAttribute is state,
        # whichever property reports it. `checked` had always read it fresh, while
        # `text` and `value` memorized it -- so a field reported its contents from
        # before the application changed them, and a field a script had just
        # written through set_text read back the string from before its own write.
        field = self.element(role="AXTextField", attrs={"kAXValueAttribute": ""})
        slider = self.element(role="AXSlider", attrs={"kAXValueAttribute": 0.25})
        reads = []
        original = self.ax.AXUIElementCopyAttributeValue
        self.ax.AXUIElementCopyAttributeValue = counting(original, reads)
        self.assertEqual((field.text, field.value), ("", None))
        self.assertEqual((slider.text, slider.value), (None, 0.25))
        self.assertEqual(reads.count("kAXValueAttribute"), 4)

    def test_a_field_reports_text_the_application_changed_under_it(self):
        # Not only a write this package made: a field the user types into, or a
        # window whose document finishes loading, changes under a held element.
        field = self.element(role="AXTextField", attrs={"kAXValueAttribute": "before"})
        self.assertEqual(field.text, "before")
        field.node.attrs["kAXValueAttribute"] = "after"
        self.assertEqual(field.text, "after")

    def test_a_slider_reports_the_position_it_holds_now(self):
        slider = self.element(role="AXSlider", attrs={"kAXValueAttribute": 0.25})
        self.assertEqual(slider.value, 0.25)
        slider.node.attrs["kAXValueAttribute"] = 0.75
        self.assertEqual(slider.value, 0.75)

    def test_the_backend_is_reachable_for_what_the_interface_does_not_cover(self):
        # `node` stays public, as `atspi.Element`'s dogtail Node and `uia.Element`'s COM
        # pointer do: the interface is a subset, and the escape hatch is the reason.
        node = FakeElement(role="AXButton")
        self.assertIs(macos.Element(node, self.backend).node, node)

    def test_repr_reads_as_a_script_writes_it(self):
        self.assertEqual(
            repr(self.element(role="AXButton", attrs={"kAXTitleAttribute": "Save"})),
            "Element('push button', 'Save')",
        )


class TestOneBusyAnswerDoesNotPoisonAnElement(BackendTestCase):
    """A retryable AX failure must not be remembered as "unsupported".

    `Element._read` memoizes an attribute an element does not publish, which
    is exact -- `-25205` is not going to change while the element is alive.
    But it latched *any* failed read, and `_AX_TRANSIENT` records that
    `-25200` and `-25204` describe the attempt rather than the element: an
    application busy inside its own handler answers one of those and the next
    read succeeds. Latched, one such answer left `name`, `role` and
    `description` permanently empty for the Element wrapper's whole lifetime
    -- and `_raw_actions` memoizing `[]` the same way took the AXPress route
    away with it, so the element could no longer be clicked at all.
    """

    def setUp(self):
        self.backend = self.make()

    def test_a_busy_answer_is_asked_again_rather_than_remembered(self):
        node = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        element = macos.Element(node, self.backend)
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25204, "kAXTitleAttribute"
        )
        self.assertEqual(element.name, "")
        self.assertEqual(element.name, "Save")

    def test_a_title_that_changes_is_read_fresh_not_remembered(self):
        # An AX title is mutable -- a toggle button's kAXTitle really does
        # change from Play to Pause -- and memoized through `_read`'s
        # per-wrapper cache, a held element answered its first-read label
        # forever: wait_until(lambda: btn.name == "Pause") timed out on
        # macOS while the identical script passed on Linux and Windows,
        # whose wrappers re-read every time. The same staleness was fixed
        # once before for the text/value read; `_live` is the title's turn.
        node = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Play"})
        element = macos.Element(node, self.backend)
        self.assertEqual(element.name, "Play")
        node.attrs["kAXTitleAttribute"] = "Pause"
        self.assertEqual(element.name, "Pause")

    def test_a_description_that_changes_is_read_fresh_too(self):
        node = FakeElement(
            role="AXButton", attrs={"kAXHelpAttribute": "Start playback"}
        )
        element = macos.Element(node, self.backend)
        self.assertEqual(element.description, "Start playback")
        node.attrs["kAXHelpAttribute"] = "Pause playback"
        self.assertEqual(element.description, "Pause playback")

    def test_an_absent_title_is_still_latched_as_absent(self):
        # The half of the cache `_live` keeps: an element that does not
        # publish the attribute at all (-25205) is structural, so the
        # second question costs nothing -- an *empty* title, by contrast,
        # is a value, never latched, and can become non-empty later.
        element = macos.Element(FakeElement(role="AXButton"), self.backend)
        reads = []
        original = self.ax.AXUIElementCopyAttributeValue

        def count(node, attribute, _none):
            if str(attribute) == "kAXTitleAttribute":
                reads.append(1)
            return original(node, attribute, _none)

        self.ax.AXUIElementCopyAttributeValue = count
        self.assertEqual(element.name, "")
        self.assertEqual(element.name, "")
        self.assertEqual(len(reads), 1)

    def test_a_momentarily_empty_title_is_not_latched_as_unsupported(self):
        # -25212 (kAXErrorNoValue) answers for the *moment*, not the
        # element: a title can hold nothing between documents and hold text
        # again after. Latched into the unsupported cache -- which `_live`
        # now shares -- one empty instant left every later read blank while
        # the widget's title had long come back.
        node = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Ready"})
        element = macos.Element(node, self.backend)
        self.assertEqual(element.name, "Ready")
        node.attrs["kAXTitleAttribute"] = None  # the fake answers -25212
        self.assertEqual(element.name, "")
        node.attrs["kAXTitleAttribute"] = "Ready"
        self.assertEqual(element.name, "Ready")

    def test_the_general_failure_code_is_retried_too(self):
        # -25200 (`kAXErrorFailure`), the other member of `_AX_TRANSIENT`.
        node = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        element = macos.Element(node, self.backend)
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25200, "kAXTitleAttribute"
        )
        self.assertEqual(element.name, "")
        self.assertEqual(element.name, "Save")

    def test_a_busy_role_read_does_not_leave_the_element_unknown_forever(self):
        node = FakeElement(role="AXButton")
        element = macos.Element(node, self.backend)
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25204, "kAXRoleAttribute"
        )
        self.assertEqual(element.role, "unknown")
        self.assertEqual(element.role, Role.PUSH_BUTTON)

    def test_an_attribute_the_element_does_not_publish_is_still_remembered(self):
        # The half that must not be lost: -25205 is the ordinary answer for an
        # attribute that is simply not there, and remembering it is what the
        # cache is worth -- 1.83 ms per read, measured.
        element = macos.Element(FakeElement(role="AXButton"), self.backend)
        reads = []
        self.ax.AXUIElementCopyAttributeValue = counting(
            self.ax.AXUIElementCopyAttributeValue, reads
        )
        element.name, element.name
        self.assertEqual(reads.count("kAXTitleAttribute"), 1)

    def test_a_binding_that_refuses_is_not_retried_either(self):
        # `_copy` reports a binding that would not marshal an argument as a
        # *string* error, which is about the call and not about a busy
        # process: nothing retried will change it, so it latches like -25205.
        element = macos.Element(FakeElement(role="AXButton"), self.backend)
        reads = []

        def refusing(node, attribute, out):
            reads.append(attribute.name)
            raise TypeError("cannot marshal")

        self.ax.AXUIElementCopyAttributeValue = refusing
        element.name, element.name
        self.assertEqual(reads.count("kAXTitleAttribute"), 1)

    def test_a_busy_action_read_is_not_remembered_as_no_actions(self):
        node = FakeElement(role="AXButton", actions=("AXPress",))
        element = macos.Element(node, self.backend)
        original = self.ax.AXUIElementCopyActionNames
        attempts = []

        def once(target, out):
            attempts.append(target)
            return (-25204, None) if len(attempts) == 1 else original(target, out)

        self.ax.AXUIElementCopyActionNames = once
        self.assertEqual(element.actions, [])
        self.assertEqual(element.actions, ["click"])

    def test_a_busy_action_read_does_not_cost_the_element_its_press(self):
        # The paying half: `click` chooses its route off `_raw_actions`, so a
        # memoized `[]` meant a button with an AXPress could not be clicked
        # through it -- the refusal arrives as ElementNotActionable, naming no
        # route at all, on an element that has one.
        node = FakeElement(role="AXButton", actions=("AXPress",))
        element = macos.Element(node, self.backend)
        original = self.ax.AXUIElementCopyActionNames
        attempts = []

        def once(target, out):
            attempts.append(target)
            return (-25204, None) if len(attempts) == 1 else original(target, out)

        self.ax.AXUIElementCopyActionNames = once
        with self.assertRaises(ElementNotActionable):
            element.click()
        element.click()
        self.assertEqual(node.performed, ["AXPress"])

    def test_an_element_that_really_offers_nothing_is_asked_once(self):
        # The other half again: an empty answer that *succeeded* is the truth
        # about a text area, measured live, and it stays memoized.
        element = macos.Element(FakeElement(role="AXTextArea"), self.backend)
        attempts = []
        original = self.ax.AXUIElementCopyActionNames

        def counted(target, out):
            attempts.append(target)
            return original(target, out)

        self.ax.AXUIElementCopyActionNames = counted
        self.assertEqual(element.actions, [])
        self.assertEqual(element.actions, [])
        self.assertEqual(len(attempts), 1)


class TestVisibilityIsLenientAboutAFailedRead(BackendTestCase):
    """`visible` must not report a read it could not make as "hidden".

    `base.Element.visible` documents the leniency this backend owes: on
    Windows and macOS "a read the toolkit refuses and a join that cannot
    decide both answer True", because a caller about to act on the element is
    better served by the optimistic answer than by a confident "it is hidden"
    that is wrong. The rectangle half of the join did the opposite -- a
    geometry read that *failed* was indistinguishable from an element that
    publishes no rectangle, so one busy answer reported a perfectly visible
    button hidden, and a `visible=True` search filtered it out.

    The genuine "no rectangle" answer stays False: `Element.visible` names
    reporting a rectangle as one of the three things that can be known on a
    Mac, and an element that occupies no screen space really is not showing.
    """

    def setUp(self):
        self.backend = self.make()

    def rectangular(self):
        """A button that publishes a perfectly ordinary rectangle."""
        return FakeElement(
            role="AXButton",
            attrs={
                "kAXPositionAttribute": point(10, 20),
                "kAXSizeAttribute": size(30, 40),
            },
        )

    def test_an_element_that_publishes_no_rectangle_is_not_showing(self):
        # The signal that has to survive the fix: no geometry at all is one of
        # the three things a Mac lets this be inferred from.
        element = macos.Element(FakeElement(role="AXButton"), self.backend)
        self.assertFalse(element.visible)

    def test_a_busy_position_read_answers_the_lenient_visible(self):
        element = macos.Element(self.rectangular(), self.backend)
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25204, "kAXPositionAttribute"
        )
        self.assertTrue(element.visible)

    def test_a_busy_size_read_answers_the_lenient_visible_too(self):
        element = macos.Element(self.rectangular(), self.backend)
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25200, "kAXSizeAttribute"
        )
        self.assertTrue(element.visible)

    def test_a_hidden_element_is_still_hidden(self):
        # `kAXHiddenAttribute` is read before any of this and still decides.
        node = self.rectangular()
        node.attrs["kAXHiddenAttribute"] = True
        self.assertFalse(macos.Element(node, self.backend).visible)

    def test_a_busy_read_does_not_overrule_a_window_that_is_not_on_screen(self):
        # Leniency is for what cannot be decided, not a veto over what can:
        # the window join still answers, and an element in a window the
        # window server is not showing is not showing either.
        child = self.rectangular()
        window_node = FakeElement(
            role="AXWindow",
            attrs={
                "kAXPositionAttribute": point(0, 0),
                "kAXSizeAttribute": size(400, 300),
            },
            children=[child],
            pid=2829,
        )
        listed = window(1, 2829, "TextEdit", (0, 0, 400, 300), onscreen=False)
        backend = self.make(
            applications={2829: window_node}, onscreen=[listed], everything=[listed]
        )
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25204, "kAXPositionAttribute"
        )
        self.assertFalse(macos.Element(child, backend).visible)

    def _in_a_window(self, minimized, onscreen):
        """A button inside one window, which is or is not in the on-screen list."""
        child = self.rectangular()
        attrs = {
            "kAXPositionAttribute": point(0, 0),
            "kAXSizeAttribute": size(400, 300),
        }
        if minimized is not None:
            attrs["kAXMinimizedAttribute"] = minimized
        window_node = FakeElement(
            role="AXWindow", attrs=attrs, children=[child], pid=2829
        )
        listed = window(1, 2829, "TextEdit", (0, 0, 400, 300))
        backend = self.make(
            applications={2829: window_node},
            onscreen=[listed] if onscreen else [],
            everything=[listed],
        )
        return child, backend

    def test_an_element_in_a_minimized_window_is_not_showing(self):
        # The on-screen list is built on-screen-only, so a minimized window
        # is absent from it rather than listed as off screen. Measured live:
        # a held button went on answering visible across minimize_window.
        child, backend = self._in_a_window(minimized=True, onscreen=False)
        self.assertFalse(macos.Element(child, backend).visible)

    def test_a_visible_search_leaves_a_minimized_windows_elements_out(self):
        child, backend = self._in_a_window(minimized=True, onscreen=False)
        child.attrs["kAXTitleAttribute"] = "Save"
        self.assertEqual(backend.find_elements(role=Role.PUSH_BUTTON, visible=True), [])
        found = backend.find_elements(role=Role.PUSH_BUTTON)
        self.assertEqual([element.name for element in found], ["Save"])

    def test_a_window_missing_from_the_list_for_another_reason_stays_lenient(self):
        # Not minimized, and a window that says nothing either way: still
        # undecided, still answered visible.
        for minimized in (False, None):
            with self.subTest(minimized=minimized):
                child, backend = self._in_a_window(minimized=minimized, onscreen=False)
                self.assertTrue(macos.Element(child, backend).visible)

    def test_a_window_on_screen_is_showing_whatever_it_says_about_minimized(self):
        child, backend = self._in_a_window(minimized=False, onscreen=True)
        self.assertTrue(macos.Element(child, backend).visible)

    def test_a_search_filtering_on_visible_keeps_the_busy_element(self):
        # The paying half: `_build_predicate` reads `visible`, so the false
        # "hidden" took the element out of the results of every
        # `visible=True` search -- `gui.element(..., visible=True)` raising
        # ElementNotFound for a button plainly on screen.
        button = self.rectangular()
        button.attrs["kAXTitleAttribute"] = "Save"
        app = FakeElement(role="AXApplication", children=[button], pid=2829)
        listed = window(1, 2829, "TextEdit", (0, 0, 400, 300))
        backend = self.make(
            applications={2829: app}, onscreen=[listed], everything=[listed]
        )
        self.ax.AXUIElementCopyAttributeValue = failing_once(
            self.ax.AXUIElementCopyAttributeValue, -25204, "kAXPositionAttribute"
        )
        found = backend.find_elements(role=Role.PUSH_BUTTON, visible=True)
        self.assertEqual([element.name for element in found], ["Save"])


class TestActionsAndClicks(BackendTestCase):
    """Doing things to an element, and refusing to pretend."""

    def setUp(self):
        self.backend = self.make()

    def element(self, **kwargs):
        """An Element over a fake node built from `kwargs`."""
        return macos.Element(FakeElement(**kwargs), self.backend)

    def test_a_click_is_the_action_ax_publishes(self):
        button = self.element(role="AXButton", actions=("AXPress",))
        button.click()
        self.assertEqual(button.node.performed, ["AXPress"])

    def test_a_click_does_not_fall_through_a_refused_press(self):
        # The choice uia.py makes for the same reason: an element can publish a press
        # and
        # be disabled, and turning "this button is disabled" into a click reported as
        # successful is the one failure this package will not trade for a convenience.
        self.ax.action_error = -25204
        checkbox = self.element(
            role="AXCheckBox", attrs={"kAXValueAttribute": 0}, actions=("AXPress",)
        )
        with self.assertRaises(CapabilityUnsupported) as caught:
            checkbox.click()
        self.assertIn("-25204", str(caught.exception))
        self.assertEqual(checkbox.node.written, [])

    def test_a_checkable_with_no_press_is_toggled_through_its_value(self):
        # What at-spi's `click` does for the same roles, and the route that makes a Mac
        # check box clickable at all: measured, a check box's state is its AXValue.
        checkbox = self.element(role="AXCheckBox", attrs={"kAXValueAttribute": 0})
        checkbox.click()
        self.assertEqual(checkbox.node.written, [("kAXValueAttribute", True)])

    def test_a_selectable_with_no_press_is_selected(self):
        row = self.element(role="AXRow", attrs={"kAXSelectedAttribute": False})
        row.click()
        self.assertEqual(row.node.written, [("kAXSelectedAttribute", True)])

    def test_a_click_on_something_with_no_route_is_a_typed_refusal(self):
        # The same typed answer the other two backends give, with this platform's
        # reason in it -- and, for an element with no session behind it, the way
        # out named as well: the coordinate click is a call the caller can make.
        label = self.element(role="AXStaticText")
        with self.assertRaises(ElementNotActionable) as caught:
            label.click()
        self.assertIn("gui.click_element(element)", str(caught.exception))

    def test_a_click_with_no_route_goes_to_the_pointer_through_the_session(self):
        # Measured shape on a Mac too: AX publishes no action for a static text
        # or a table cell, and the element stays the locator while the gesture
        # falls back to the session's pointer.
        label = self.element(role="AXStaticText")
        session = mock.Mock(click_via="auto")
        label._bind_session(session)
        label.click()
        session.click_element.assert_called_once_with(label)

    def test_a_click_with_no_route_and_no_rectangle_stays_not_actionable(self):
        # With a rectangle there is somewhere to aim; without one the typed
        # refusal is the honest answer rather than a click somewhere arbitrary.
        label = self.element(role="AXStaticText")
        session = mock.Mock(click_via="auto")
        session.extents.return_value = None
        label._bind_session(session)
        with self.assertRaises(ElementNotActionable) as caught:
            label.click()
        self.assertIn("no rectangle", str(caught.exception))
        session.click_element.assert_not_called()

    def test_a_refused_press_is_not_fallen_through_to_the_pointer(self):
        # The same policy as uia.py: a press that was published and failed is
        # reported, never turned into a coordinate click that would look like a
        # success.
        self.ax.action_error = -25204
        button = self.element(role="AXButton", actions=("AXPress",))
        session = mock.Mock(click_via="auto")
        button._bind_session(session)
        with self.assertRaises(PyGUITestError):
            button.click()
        session.click_element.assert_not_called()

    def test_click_via_action_only_uses_the_press(self):
        button = self.element(role="AXButton", actions=("AXPress",))
        button.click(via="action")
        self.assertEqual(button.node.performed, ["AXPress"])

    def test_click_via_action_with_no_action_is_a_typed_refusal(self):
        # via="action" forbids the pointer fallback, so an actionless element
        # raises instead of being clicked by coordinate.
        label = self.element(role="AXStaticText")
        with self.assertRaises(ElementNotActionable) as caught:
            label.click(via="action")
        self.assertIn("forbids the pointer", str(caught.exception))

    def test_click_via_pointer_skips_the_published_press(self):
        # via="pointer" is the user pathway only: even an element that
        # publishes a press is clicked by coordinate instead.
        button = self.element(role="AXButton", actions=("AXPress",))
        session = mock.Mock(click_via="auto")
        button._bind_session(session)
        button.click(via="pointer")
        session.click_element.assert_called_once_with(button)
        self.assertEqual(button.node.performed, [])

    def test_double_click_via_action_is_a_refusal(self):
        # No toolkit publishes a double-click action, so via="action" is an
        # honest refusal instead of the silent pointer click that the default
        # performs.
        button = self.element(role="AXButton")
        with self.assertRaises(ElementNotActionable):
            button.double_click(via="action")

    def test_do_action_accepts_the_spellings_the_other_desktops_use(self):
        button = self.element(role="AXButton", actions=("AXPress",))
        for spelling in ("click", "press", "activate", "AXPress"):
            button.node.performed.clear()
            button.do_action(spelling)
            self.assertEqual(button.node.performed, ["AXPress"])

    def test_every_action_an_element_publishes_is_performed_by_that_name(self):
        # Measured on a native scroll area: its four paging actions have no
        # entry in `_AX_ACTIONS`, so `actions` spelled them out in words and
        # `do_action` refused each of those words as no action at all.
        pane = self.element(
            role="AXScrollArea",
            actions=(
                "AXScrollLeftByPage",
                "AXScrollRightByPage",
                "AXScrollUpByPage",
                "AXScrollDownByPage",
                "AXPress",
            ),
        )
        self.assertIn("scroll left by page", pane.actions)
        for published, raw in zip(pane.actions, pane.node.actions, strict=True):
            with self.subTest(action=published):
                pane.node.performed.clear()
                pane.do_action(published)
                self.assertEqual(pane.node.performed, [raw])

    def test_a_paging_scroll_appkit_performs_is_not_reported_as_refused(self):
        # Measured live: each of the four moved the view by a page and
        # answered -25205 while doing it.
        pane = self.element(role="AXScrollArea", actions=("AXScrollLeftByPage",))
        self.ax.AXUIElementPerformAction = mock.Mock(return_value=-25205)
        pane.do_action("scroll left by page")
        self.ax.AXUIElementPerformAction.assert_called_once_with(
            pane.node, "AXScrollLeftByPage"
        )

    def test_any_other_error_from_a_paging_scroll_still_raises(self):
        pane = self.element(role="AXScrollArea", actions=("AXScrollLeftByPage",))
        self.ax.AXUIElementPerformAction = mock.Mock(return_value=-25202)
        with self.assertRaises(CapabilityUnsupported):
            pane.do_action("scroll left by page")

    def _unanswered(self, application_answers):
        """A button whose press gets no reply in time, as a modal alert causes."""
        button = self.element(role="AXButton", actions=("AXPress",))
        self.ax.AXUIElementPerformAction = mock.Mock(return_value=-25204)
        backend = button._backend
        real = backend._copy
        application = object()
        self.ax.AXUIElementCreateApplication = mock.Mock(return_value=application)

        def copy(node, attribute):
            if node is application:
                return (0, "AXApplication") if application_answers else (-25204, None)
            return real(node, attribute)

        backend._copy = copy
        backend._pid = lambda node: 42
        return button

    def test_a_press_that_opened_a_modal_alert_is_not_reported_as_refused(self):
        self._unanswered(application_answers=True).click()
        self.assertEqual(self.ax.AXUIElementPerformAction.call_count, 1)

    def test_only_a_missing_reply_says_an_application_does_not_answer(self):
        for error, answers in ((0, True), (-25205, True), (-25204, False)):
            with self.subTest(error=error):
                application = FakeElement(role="AXApplication", pid=690)
                application.error = error
                self.ax.applications[690] = application
                self.assertIs(self.backend.application_answers(690), answers)

    def test_a_press_on_an_application_that_hung_still_raises(self):
        with self.assertRaises(CapabilityUnsupported) as caught:
            self._unanswered(application_answers=False).click()
        self.assertIn("-25204", str(caught.exception))

    def test_the_same_code_from_any_other_action_still_raises(self):
        button = self.element(role="AXButton", actions=("AXPress",))
        self.ax.AXUIElementPerformAction = mock.Mock(return_value=-25205)
        with self.assertRaises(CapabilityUnsupported):
            button.do_action("click")

    def test_do_action_on_a_name_it_never_performs_lists_what_is_offered(self):
        # What `press_key` does with an unknown key, and far more useful than doing
        # nothing: the answer is the typo *and* the list to fix it from.
        button = self.element(role="AXButton", actions=("AXPress",))
        with self.assertRaises(ValueError) as caught:
            button.do_action("frobnicate")
        self.assertIn("click", str(caught.exception))

    def test_do_action_on_a_real_action_this_element_lacks_is_a_typed_refusal(self):
        # A caller can tell "typo" from "this widget cannot", which is the whole reason
        # `ElementNotActionable` exists beside the ValueError above.
        label = self.element(role="AXStaticText")
        with self.assertRaises(ElementNotActionable) as caught:
            label.do_action("click")
        self.assertIn("no actions at all", str(caught.exception))

    def test_set_text_writes_the_value(self):
        field = self.element(role="AXTextField")
        field.set_text("hello")
        self.assertEqual(field.node.written[0], ("kAXValueAttribute", "hello"))

    def test_set_text_leaves_the_caret_after_the_text(self):
        # Counted as AX counts, in UTF-16: an emoji is two.
        for text, end in (("hello", 5), ("", 0), ("a\U0001f600", 3)):
            with self.subTest(text=text):
                field = self.element(role="AXTextArea")
                field.set_text(text)
                attribute, caret = field.node.written[1]
                self.assertEqual(attribute, "kAXSelectedTextRangeAttribute")
                self.assertEqual(caret.value, (end, 0))

    def test_a_field_reads_back_the_text_set_text_wrote(self):
        # The failure the first live run of this backend found: `text` was read
        # through the memoizing `_read`, so a field given a string answered with
        # the string from before the write -- measured as "" for a field that had
        # just been written. A script checking its own work got the wrong answer,
        # and this suite agreed with it, because the fake recorded writes without
        # applying them.
        field = self.element(role="AXTextField")
        self.assertIsNone(field.text)
        field.set_text("hello")
        self.assertEqual(field.text, "hello")

    def test_a_refused_write_says_what_was_attempted(self):
        self.ax.set_error = -25205
        field = self.element(role="AXStaticText")
        with self.assertRaises(CapabilityUnsupported) as caught:
            field.set_text("hello")
        self.assertIn("replace the text of", str(caught.exception))
        self.assertIn("-25205", str(caught.exception))

    def test_a_refused_write_leaves_what_the_field_held(self):
        # The fake applies a write only where AX accepted it, so a refusal cannot
        # be mistaken for one that landed: `set_text` raises and the field still
        # reads back what it held, rather than the string the write was refused.
        self.ax.set_error = -25205
        field = self.element(role="AXTextField", attrs={"kAXValueAttribute": "before"})
        with self.assertRaises(CapabilityUnsupported):
            field.set_text("hello")
        self.assertEqual(field.node.written, [("kAXValueAttribute", "hello")])
        self.assertEqual(field.text, "before")

    def test_focus_writes_the_focused_attribute(self):
        field = self.element(role="AXTextField")
        field.focus()
        self.assertEqual(field.node.written, [("kAXFocusedAttribute", True)])

    def test_selection_refuses_rather_than_doing_nothing(self):
        # A caller who asked for a selection and got nothing has no way to tell that
        # apart from a selection that happened, so the refusal is the useful answer.
        with self.assertRaises(CapabilityUnsupported):
            self.element(role="AXButton").select()
        row = self.element(role="AXRow", attrs={"kAXSelectedAttribute": False})
        row.select()
        self.assertEqual(row.node.written, [("kAXSelectedAttribute", True)])

    def test_expanding_is_a_no_op_where_it_is_already_open(self):
        # AX's disclosure state is written rather than toggled, so this is about the two
        # backends agreeing on the idempotence rather than about a write that would
        # flip. The check is on the state *read back*: an element already in the
        # requested state is left alone, so nothing is written and the fake has
        # nothing to apply.
        already_open = self.element(
            role="AXDisclosureTriangle", attrs={"kAXExpandedAttribute": True}
        )
        already_open.expand()
        self.assertEqual(already_open.node.written, [])
        already_closed = self.element(
            role="AXDisclosureTriangle", attrs={"kAXExpandedAttribute": False}
        )
        already_closed.collapse()
        self.assertEqual(already_closed.node.written, [])

    def test_expand_and_collapse_write_the_state_they_asked_for(self):
        closed = self.element(
            role="AXDisclosureTriangle", attrs={"kAXExpandedAttribute": False}
        )
        closed.expand()
        self.assertEqual(closed.node.written, [("kAXExpandedAttribute", True)])
        opened = self.element(
            role="AXDisclosureTriangle", attrs={"kAXExpandedAttribute": True}
        )
        opened.collapse()
        self.assertEqual(opened.node.written, [("kAXExpandedAttribute", False)])

    def test_expanding_something_with_no_disclosure_state_refuses(self):
        with self.assertRaises(ElementNotActionable):
            self.element(role="AXRow").expand()
        with self.assertRaises(ElementNotActionable):
            self.element(role="AXRow").collapse()

    def test_double_click_needs_a_session_to_delegate_to(self):
        # An AX reference knows nothing of the session above it, and the pointer is the
        # session's, so an element taken straight from a backend says so rather than
        # doing
        # nothing at all.
        element = self.element(role="AXButton")
        with self.assertRaises(PyGUITestError) as caught:
            element.double_click()
        self.assertIn("gui.double_click_element", str(caught.exception))

    def test_double_click_delegates_to_the_session_holding_the_pointer(self):
        element = self.element(role="AXButton")
        session = mock.Mock(click_via="auto")
        element._bind_session(session)
        element.double_click()
        session.double_click_element.assert_called_once_with(element)

    def test_choosing_presses_the_control_then_selects_the_option(self):
        # Two real steps, because AX has no value setter for a popup button: press the
        # control -- its menu usually does not exist in the tree until it opens -- then
        # select or click the item. The press is allowed to fail silently, because a
        # popup
        # that is already open treats a second press as the close it looks like.
        item = FakeElement(
            role="AXMenuItem",
            attrs={"kAXTitleAttribute": "Large", "kAXSelectedAttribute": False},
        )
        menu = FakeElement(role="AXMenu", children=[item])
        popup = FakeElement(role="AXPopUpButton", children=[menu], actions=("AXPress",))
        macos.Element(popup, self.backend).choose("Large")
        self.assertEqual(popup.performed, ["AXPress"])
        self.assertEqual(item.written, [("kAXSelectedAttribute", True)])

    def test_choosing_presses_an_option_that_offers_a_press(self):
        # A native NSPopUpButton's entries, as measured live: AXPress and
        # AXPick *and* a writable selection. On a menu the selection is the
        # highlight -- writing it lit the entry up, left the menu open and
        # the control on its old value -- so the press is what chooses.
        item = FakeElement(
            role="AXMenuItem",
            attrs={"kAXTitleAttribute": "Gamma", "kAXSelectedAttribute": False},
            actions=("AXCancel", "AXPress", "AXPick"),
        )
        menu = FakeElement(role="AXMenu", children=[item])
        popup = FakeElement(
            role="AXPopUpButton", children=[menu], actions=("AXShowMenu", "AXPress")
        )
        macos.Element(popup, self.backend).choose("Gamma")
        self.assertEqual(item.performed, ["AXPress"])
        self.assertEqual(item.written, [])

    def test_choosing_something_that_is_not_there_is_element_not_found(self):
        popup = FakeElement(role="AXPopUpButton", actions=("AXPress",))
        with self.assertRaises(ElementNotFound):
            macos.Element(popup, self.backend).choose("Nonexistent")

    def test_options_prefers_menu_items_over_list_items(self):
        # Matching `atspi.Element.options`, and an empty list is a truthful answer about
        # a
        # popup whose menu has not been opened.
        menu_item = FakeElement(role="AXMenuItem", attrs={"kAXTitleAttribute": "a"})
        list_item = FakeElement(role="AXRow", attrs={"kAXTitleAttribute": "b"})
        popup = FakeElement(role="AXPopUpButton", children=[list_item, menu_item])
        found = macos.Element(popup, self.backend).options()
        self.assertEqual([element.role for element in found], [Role.MENU_ITEM])
        empty = macos.Element(FakeElement(role="AXPopUpButton"), self.backend)
        self.assertEqual(empty.options(), [])


class TestSearch(BackendTestCase):
    """The breadth-first walk, which is the only way to find anything through AX."""

    def setUp(self):
        self.button = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        self.entry = FakeElement(
            role="AXTextField", attrs={"kAXTitleAttribute": "Name"}
        )
        self.label = FakeElement(
            role="AXStaticText",
            attrs={"kAXTitleAttribute": "Tip", "kAXDescriptionAttribute": "a tooltip"},
        )
        self.disabled = FakeElement(
            role="AXButton",
            attrs={"kAXTitleAttribute": "Gone", "kAXEnabledAttribute": False},
        )
        self.hidden = FakeElement(
            role="AXButton",
            attrs={"kAXTitleAttribute": "Hidden", "kAXHiddenAttribute": True},
        )
        self.window = FakeElement(
            role="AXWindow",
            attrs={"kAXTitleAttribute": "doc"},
            children=[self.button, self.entry, self.label, self.disabled, self.hidden],
        )
        self.app = FakeElement(
            role="AXApplication",
            attrs={"kAXTitleAttribute": "TextEdit"},
            children=[self.window],
            pid=2829,
        )
        # A window entry so the application is reachable at all: `_applications` asks
        # the
        # window server which processes have AX trees, and a process that owns no window
        # and is not a regular application would be answered wrongly by a fixture that
        # named it in the AX fake alone.
        listed = window(1, 2829, "TextEdit", (0, 0, 400, 300))
        self.backend = self.make(
            applications={2829: self.app}, onscreen=[listed], everything=[listed]
        )

    def elements(self):
        """Every element under the application, whatever its role."""
        return self.backend.find_elements(within=macos.Element(self.app, self.backend))

    def test_a_role_is_translated_before_it_is_compared(self):
        found = self.backend.find_elements(role=Role.PUSH_BUTTON)
        self.assertEqual(
            [element.name for element in found], ["Save", "Gone", "Hidden"]
        )

    def test_the_atspi_spelling_of_a_role_matches_too(self):
        self.assertEqual(len(self.backend.find_elements(role="button")), 3)

    def test_role_accepts_several_roles_at_once(self):
        # role=(...) matches any of them in one search -- see roles.spellings,
        # which _ax_roles resolves through for exactly this reason.
        found = self.backend.find_elements(role=(Role.PUSH_BUTTON, Role.ENTRY))
        self.assertEqual(
            {element.name for element in found}, {"Save", "Gone", "Hidden", "Name"}
        )

    def test_a_name_matches_exactly_or_as_a_regular_expression(self):
        exact = self.backend.find_elements(name="Save")
        pattern = self.backend.find_elements(name=re.compile("^Sa"))
        self.assertEqual([element.name for element in exact], ["Save"])
        self.assertEqual([element.name for element in pattern], ["Save"])
        self.assertEqual(self.backend.find_elements(name="save"), [])

    def test_a_state_filter_selects_on_what_the_element_answers(self):
        found = self.backend.find_elements(role=Role.PUSH_BUTTON, enabled=False)
        self.assertEqual([element.name for element in found], ["Gone"])

    def test_a_hidden_element_is_not_visible(self):
        # `kAXHiddenAttribute` is the one visibility signal AX publishes, and it is what
        # `Element.visible` reads before going looking for a window to join against.
        found = {element.name: element for element in self.elements()}
        self.assertFalse(found["Hidden"].visible)

    def test_a_description_filter_matches_the_help_text(self):
        found = self.backend.find_elements(description="a tooltip")
        self.assertEqual([element.name for element in found], ["Tip"])

    def test_a_predicate_is_the_escape_hatch(self):
        found = self.backend.find_elements(
            role=Role.PUSH_BUTTON,
            predicate=lambda element: element.name.startswith("S"),
        )
        self.assertEqual([element.name for element in found], ["Save"])

    def test_a_search_inside_an_element_starts_below_it(self):
        # `within` is the search root, so the element itself is not a candidate -- which
        # is
        # what makes `gui.find_element(...).find(...)` mean "inside this".
        within = macos.Element(self.window, self.backend)
        found = self.backend.find_elements(role=Role.PUSH_BUTTON, within=within)
        self.assertEqual(len(found), 3)
        self.assertNotIn(Role.WINDOW, [element.role for element in found])

    def test_find_element_answers_the_first_match_or_none(self):
        self.assertEqual(self.backend.find_element(role=Role.PUSH_BUTTON).name, "Save")
        self.assertIsNone(self.backend.find_element(name="Nothing"))

    def test_the_walk_finds_an_application_through_the_synthetic_root(self):
        found = self.backend.find_elements(role="application")
        self.assertEqual([element.name for element in found], ["TextEdit"])

    def test_an_element_found_by_a_search_carries_the_backend_that_found_it(self):
        self.assertIs(
            self.backend.find_element(role=Role.PUSH_BUTTON)._backend, self.backend
        )

    def test_a_search_stops_at_the_node_budget(self):
        # AX has no server-side search, so the walk needs a ceiling: measured, 1.83 ms
        # per
        # node over SSH, which makes 20 000 nodes a budget rather than a limit.
        deep = FakeElement(role="AXGroup")
        node = deep
        for _ in range(5):
            child = FakeElement(role="AXGroup")
            node.children = [child]
            node = child
        node.children = [
            FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Deep"})
        ]
        within = macos.Element(deep, self.backend)
        self.assertEqual(
            len(self.backend.find_elements(role=Role.PUSH_BUTTON, within=within)), 1
        )
        with mock.patch.object(macos, "_MAX_NODES", 3):
            self.assertEqual(
                self.backend.find_elements(role=Role.PUSH_BUTTON, within=within), []
            )

    def test_a_search_stops_at_the_depth_budget(self):
        # The other ceiling, and the one that keeps a cycle from spinning: a tree 26
        # levels
        # deep is walked to 24 and no further.
        node = FakeElement(role="AXGroup")
        current = node
        for _ in range(macos._MAX_DEPTH + 2):
            child = FakeElement(role="AXGroup")
            current.children = [child]
            current = child
        current.children = [
            FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "TooDeep"})
        ]
        within = macos.Element(node, self.backend)
        self.assertEqual(
            self.backend.find_elements(role=Role.PUSH_BUTTON, within=within), []
        )

    def test_searching_needs_the_grant(self):
        backend = self.make(trusted=False)
        with self.assertRaises(CapabilityUnsupported):
            backend.find_elements(role=Role.PUSH_BUTTON)


class TestTreesThatLie(BackendTestCase):
    """Trees whose shape and properties are not what they claim to be.

    The adversarial half of the search and read paths -- the same set of shapes
    `tests/test_uia_backend.py::TestTreesThatLie` walks on Windows: a container
    whose children are all at the origin, one name in two windows of one
    process, a title that is not text, a child list that will not answer, an
    element whose application has gone, a tree that reports an ancestor as its
    own child, and the two budgets a merely enormous tree has to stop at.
    Writing them found the cycle case: an element that reported an ancestor as
    its child was reported once per depth level the loop could carry it to, so
    one element came back as a dozen matches. See the CHANGELOG.
    """

    def test_a_cycle_in_the_tree_is_not_walked_into_itself(self):
        # A broken application, or a stale reference: the pane lists the
        # application it belongs to as one of its own children.
        application = FakeElement(
            role="AXApplication", attrs={"kAXTitleAttribute": "Editor"}, pid=2829
        )
        pane = FakeElement(role="AXGroup", attrs={"kAXTitleAttribute": "pane"})
        application.children = [pane]
        pane.children = [application]
        backend = self.make(applications={2829: application})
        found = backend.find_elements(
            role="panel", within=macos.Element(application, backend)
        )
        self.assertEqual([element.name for element in found], ["pane"])

    def test_one_name_in_two_windows_of_one_process_is_found_once_per_window(self):
        # The shape an editor produces with two documents open: one process, two
        # windows, a Save in each. An unscoped search sees both in tree order,
        # and a search scoped to one window sees that one's.
        save_first = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        save_second = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        first = FakeElement(role="AXWindow", children=[save_first])
        second = FakeElement(role="AXWindow", children=[save_second])
        application = FakeElement(
            role="AXApplication", children=[first, second], pid=2829
        )
        backend = self.make(applications={2829: application})
        both = backend.find_elements(
            role="button", within=macos.Element(application, backend)
        )
        self.assertEqual([element.name for element in both], ["Save", "Save"])
        scoped = backend.find_elements(
            role="button", name="Save", within=macos.Element(second, backend)
        )
        self.assertEqual([element.node for element in scoped], [save_second])

    def test_every_child_at_the_origin_is_not_a_place_to_click(self):
        # The GTK4 shape, as far as this backend can meet it. The hit test is
        # AX's own rather than a descent over rectangles, so a lying child is
        # never walked into -- and its own rectangle is still refused, which is
        # what keeps a coordinate click from landing on the origin.
        lying = FakeElement(
            role="AXGroup",
            attrs={"kAXPositionAttribute": point(0, 0), "kAXSizeAttribute": size(0, 0)},
        )
        backend = self.make()
        self.ax.at_position = lying
        self.assertEqual(backend.element_at(640, 400).node, lying)
        self.assertIsNone(backend.extents(macos.Element(lying, backend)))

    def test_a_title_that_is_not_text_is_not_a_name(self):
        # AX hands back whatever type an application published, so a title can
        # be a number: it is not a name, and a regex filter over it is "no
        # match" rather than a TypeError raised out of a search.
        liar = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": 17})
        holder = FakeElement(role="AXGroup", children=[liar])
        backend = self.make()
        self.assertEqual(macos.Element(liar, backend).name, "")
        self.assertEqual(
            backend.find_elements(
                name=re.compile("1"), within=macos.Element(holder, backend)
            ),
            [],
        )

    def test_a_child_list_that_will_not_answer_is_no_children(self):
        # A process that will not be interviewed: every read fails, and the
        # element still answers with what can honestly be said about it.
        gone = FakeElement(role="AXApplication", pid=2829)
        gone.error = -25204
        backend = self.make(applications={2829: gone})
        element = macos.Element(gone, backend)
        self.assertEqual(element.children, [])
        self.assertEqual(element.name, "")
        self.assertFalse(element.alive)

    def test_an_element_whose_process_has_gone_is_not_clicked_at_a_stale_place(self):
        # kAXErrorInvalidUIElement: the widget is gone, so there is no action to
        # perform and no rectangle to aim at, and the coordinate fallback
        # refuses rather than clicking where it used to be.
        dead = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "Save"})
        dead.error = -25202
        backend = self.make()
        element = macos.Element(dead, backend)
        self.assertIsNone(backend.extents(element))
        with self.assertRaises(ElementNotActionable):
            element.click()

    def test_the_node_budget_stops_a_tree_that_is_merely_enormous(self):
        # `_MAX_NODES` is a budget rather than a suggestion: a tree bigger than
        # it is truncated rather than walked forever, and the walk still answers
        # -- patched down here to something a test can build in one go.
        children = [
            FakeElement(role="AXButton", attrs={"kAXTitleAttribute": f"b{index}"})
            for index in range(10)
        ]
        holder = FakeElement(role="AXGroup", children=children)
        backend = self.make()
        with (
            mock.patch.object(macos, "_MAX_NODES", 4),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            found = backend.find_elements(
                role="button", within=macos.Element(holder, backend)
            )
        self.assertEqual([element.name for element in found], ["b0", "b1", "b2"])
        # And it says so. A truncated answer is indistinguishable from a
        # complete one at the call site, which is what let `find_element`
        # raise ElementNotFound for an element that is really there.
        self.assertEqual(len(caught), 1)
        self.assertIn("stopped early", str(caught[0].message))

    def test_the_depth_limit_stops_a_chain_that_keeps_going(self):
        # `_MAX_DEPTH` is the other budget: a chain deeper than any real window
        # is not followed to the end, and the walk does not raise on the way.
        deep = FakeElement(role="AXButton", attrs={"kAXTitleAttribute": "deep"})
        chain = [deep]
        for _ in range(macos._MAX_DEPTH + 4):
            chain.insert(0, FakeElement(role="AXGroup", children=chain[:1]))
        backend = self.make()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            found = backend.find_elements(
                role="button", within=macos.Element(chain[0], backend)
            )
        self.assertEqual(found, [])
        # The depth bound truncates with an *empty* queue, so the warning has
        # to notice the cut-off branch rather than leftover work -- and this
        # is the case that proves it does: an empty result here means the
        # button below the limit was never reached.
        self.assertEqual(len(caught), 1)
        self.assertIn("depth limit", str(caught[0].message))

    def test_a_cycle_at_the_depth_limit_is_not_called_truncation(self):
        """A node at the bound whose only child is its own ancestor.

        The walk already refuses such a child -- following it would revisit
        the same subtree forever -- so nothing was cut off and the answer is
        complete. The first version of the depth check asked `_children`
        directly, without that filter, and warned that a complete search was
        partial: a caller treating the warning as "retry with a narrower
        scope" would have been sent after nothing. Both the check and the
        walk go through `_unvisited_children` now, so they cannot disagree.
        """
        top = FakeElement(role="AXGroup")
        chain = [top]
        for _ in range(macos._MAX_DEPTH):
            node = FakeElement(role="AXGroup")
            chain[-1].children = [node]
            chain.append(node)
        # The node sitting exactly on the bound points back at the root.
        chain[-1].children = [top]
        backend = self.make()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            found = backend.find_elements(
                role="button", within=macos.Element(top, backend)
            )
        self.assertEqual(found, [])
        self.assertEqual(
            [str(warning.message) for warning in caught],
            [],
            "a complete search reported itself truncated",
        )


class TestGeometryAndHitTesting(BackendTestCase):
    """`extents` and `element_at`, in one global display space."""

    def test_extents_are_the_elements_rectangle(self):
        backend = self.make()
        node = FakeElement(
            role="AXButton",
            attrs={
                "kAXPositionAttribute": point(10, 20),
                "kAXSizeAttribute": size(30, 40),
            },
        )
        self.assertEqual(
            backend.extents(macos.Element(node, backend)), (10, 20, 30, 40)
        )

    def test_an_element_with_no_rectangle_answers_none(self):
        # An ordinary answer about an element that occupies no screen space, which is
        # what
        # `base.GUIBackend.extents` documents, rather than a missing capability.
        backend = self.make()
        node = FakeElement(role="AXButton")
        self.assertIsNone(backend.extents(macos.Element(node, backend)))

    def test_an_empty_rectangle_is_none_rather_than_a_raise(self):
        backend = self.make()
        node = FakeElement(
            role="AXButton",
            attrs={"kAXPositionAttribute": point(0, 0), "kAXSizeAttribute": size(0, 0)},
        )
        self.assertIsNone(backend.extents(macos.Element(node, backend)))

    def test_a_document_rectangle_is_reported_as_it_is(self):
        # Measured live: the text area at (640, 400) reported its whole document -- 860
        # x
        # 7217 at y = -6638 -- so a rectangle from here can be far larger than the
        # screen
        # and its centre can be off it.
        backend = self.make()
        node = FakeElement(
            role="AXTextArea",
            attrs={
                "kAXPositionAttribute": point(154, -6638),
                "kAXSizeAttribute": size(860, 7217),
            },
        )
        self.assertEqual(
            backend.extents(macos.Element(node, backend)), (154, -6638, 860, 7217)
        )

    def test_a_hit_test_answers_the_deepest_element(self):
        backend = self.make()
        backend._ax.at_position = FakeElement(
            role="AXTextArea", pid=690, attrs={"kAXTitleAttribute": "shell"}
        )
        element = backend.element_at(640, 400)
        self.assertEqual(
            (element.role, element.name, element.pid), (Role.TEXT, "shell", 690)
        )

    def test_a_hit_test_prefers_the_frontmost_window(self):
        # Terminal (pid 690) is the front-most window at (640, 400); TextEdit
        # (pid 2829) is stacked underneath it. The system-wide hit test carries
        # no stacking order and answers with the underneath window's element, so
        # element_at must hit-test within the front-most window instead.
        backend = self.make(
            onscreen=self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        underneath = FakeElement(role="AXTextArea", pid=2829)
        front = FakeElement(role="AXButton", pid=690)
        backend._ax.position_by_element = {
            backend._ax.system_wide: (0, underneath),
            # The *application* element, which is the only scope the AX call
            # accepts -- see the application-scoped test below.
            backend._ax.applications[690]: (0, front),
        }
        element = backend.element_at(640, 400)
        self.assertEqual((element.role, element.pid), (Role.PUSH_BUTTON, 690))

    def _tab_bar(self, backend):
        """A tab bar with a scroll button drawn over the end of its last tab."""

        def placed(role, title, x, width):
            return FakeElement(
                role=role,
                pid=690,
                attrs={
                    "kAXTitleAttribute": title,
                    "kAXPositionAttribute": point(x, 60),
                    "kAXSizeAttribute": size(width, 30),
                },
            )

        tab = placed("AXRadioButton", "Kitchen Sink", 900, 120)
        button = placed("AXButton", "Scroll Right", 940, 40)
        FakeElement(role="AXTabGroup", children=[tab, button])
        # AX names the tab for every point over it, button or not.
        backend._ax.at_position = tab
        return tab, button

    def test_a_hit_test_names_the_scroll_button_drawn_over_a_tab(self):
        backend = self.make()
        self._tab_bar(backend)
        self.assertEqual(backend.element_at(960, 75).name, "Scroll Right")
        # Beside the button, the tab still answers.
        self.assertEqual(backend.element_at(910, 75).name, "Kitchen Sink")

    def test_an_application_scoped_hit_test_names_that_button_too(self):
        backend = self.make(
            onscreen=self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        tab, button = self._tab_bar(backend)
        backend._ax.at_position = None
        for node in (tab, button):
            node.attrs["kAXPositionAttribute"] = point(620, 390)
        backend._ax.position_by_element = {backend._ax.applications[690]: (0, tab)}
        self.assertEqual(backend.element_at(640, 400).name, "Scroll Right")

    def test_a_hit_test_keeps_the_tab_under_anything_but_a_button(self):
        backend = self.make()
        _tab, button = self._tab_bar(backend)
        button.attrs["kAXRoleAttribute"] = "AXStaticText"
        self.assertEqual(backend.element_at(960, 75).name, "Kitchen Sink")

    def test_a_hit_test_keeps_a_control_that_is_not_a_tab(self):
        backend = self.make()
        tab, _button = self._tab_bar(backend)
        tab.attrs["kAXRoleAttribute"] = "AXCheckBox"
        self.assertEqual(backend.element_at(960, 75).name, "Kitchen Sink")

    def test_a_hit_test_where_ax_declines_answers_none(self):
        backend = self.make()
        self.assertIsNone(backend.element_at(0, 0))

    def test_the_owning_application_is_what_gets_hit_tested(self):
        # Measured on macOS 26.7: AXUIElementCopyElementAtPosition does not
        # accept a *window*. A window-scoped call answers -25201 and no
        # element for a point in the middle of that very window, while the
        # same point asked of the application element answers correctly. The
        # window decides whose tree to ask; the application element is asked.
        backend = self.make(
            onscreen=self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        underneath = FakeElement(role="AXTextArea", pid=2829)
        front = FakeElement(role="AXButton", pid=690)
        backend._ax.position_by_element = {
            backend._ax.system_wide: (0, underneath),
            backend._ax.applications[690]: (0, front),
        }
        element = backend.element_at(640, 400)
        self.assertEqual((element.role, element.pid), (Role.PUSH_BUTTON, 690))

    def test_an_application_that_declines_the_point_is_the_final_answer(self):
        # The stacking-order mistake this method exists to avoid, reached the
        # other way: the application owning the front-most window at the
        # point says nothing of its own is there, so the only thing the
        # system-wide call can add is an element from *behind* that window.
        backend = self.make(
            onscreen=self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        underneath = FakeElement(role="AXTextArea", pid=2829)
        backend._ax.position_by_element = {
            backend._ax.system_wide: (0, underneath),
            backend._ax.applications[690]: (0, None),
        }
        self.assertIsNone(backend.element_at(640, 400))

    def test_a_covering_menu_is_asked_before_the_window_it_covers(self):
        # The macOS twin of the X11 popup bug fixed in 0.33.0: an open menu
        # is not a layer-0/8 window, so the window_at filter walks straight
        # past it and names the visible window underneath, whose application
        # then answers its own *occluded* widget. The on-screen list is front
        # to back across every layer and the menu entry carries its owner's
        # pid, so the covering surface's own application is the tree asked.
        menu_app = FakeElement(role="AXApplication", pid=7001)
        menu = window(99, 7001, "AppWithMenu", (600, 380, 200, 120), layer=101)
        backend = self.make(
            onscreen=[menu] + self.onscreen_windows(),
            applications={**BackendTestCase.applications(), 7001: menu_app},
        )
        occluded = FakeElement(role="AXButton", pid=690)
        menu_item = FakeElement(role="AXMenuItem", pid=7001)
        backend._ax.position_by_element = {
            backend._ax.applications[690]: (0, occluded),
            menu_app: (0, menu_item),
        }
        element = backend.element_at(640, 400)
        self.assertEqual((element.role, element.pid), (Role.MENU_ITEM, 7001))

    def test_a_full_screen_surface_with_no_elements_does_not_swallow_the_desktop(self):
        # The live-safety half of the fix, and the reason the walk does not
        # stop at the top-most surface: measured, the Dock's on-screen entry
        # is at layer 20 *and* the Dock answers `kAXWindowsAttribute` with
        # zero AX windows (see the module docstring), so a full-screen Dock
        # entry covers every point on the desktop while owning an element at
        # none of them. Committed to as "the surface at the point", it would
        # make element_at answer None everywhere. A surface with nothing of
        # its own here is walked past instead.
        dock = window(12, 416, "Dock", (0, 0, 1280, 800), layer=20)
        backend = self.make(
            onscreen=[dock] + self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        beneath = FakeElement(role="AXButton", pid=690)
        backend._ax.position_by_element = {
            # The Dock declines, as a process with no AX windows does.
            backend._ax.applications[416]: (0, None),
            backend._ax.applications[690]: (0, beneath),
        }
        element = backend.element_at(640, 400)
        self.assertEqual((element.role, element.pid), (Role.PUSH_BUTTON, 690))

    def test_a_surface_whose_process_will_not_answer_is_walked_past_too(self):
        # The same walk, reached by the other failure: the Window Server's own
        # process answers -25204 for everything, measured, and its menu-bar
        # strips are on screen. One of those over a window must not cost the
        # window its own hit test.
        strip = window(99, 199, "Window Server", (600, 380, 200, 120), layer=101)
        backend = self.make(
            onscreen=[strip] + self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        beneath = FakeElement(role="AXButton", pid=690)
        backend._ax.position_by_element = {
            backend._ax.applications[690]: (0, beneath),
        }
        element = backend.element_at(640, 400)
        self.assertEqual((element.role, element.pid), (Role.PUSH_BUTTON, 690))

    def test_an_unowned_surface_above_the_windows_is_walked_past(self):
        # An entry the window server names with no owning process leaves no
        # application element to ask, which says nothing either way about the
        # window under it -- so the window still gets asked.
        anonymous = window(99, None, "Unowned", (600, 380, 200, 120), layer=101)
        backend = self.make(
            onscreen=[anonymous] + self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        beneath = FakeElement(role="AXButton", pid=690)
        backend._ax.position_by_element = {
            backend._ax.applications[690]: (0, beneath),
        }
        element = backend.element_at(640, 400)
        self.assertEqual((element.role, element.pid), (Role.PUSH_BUTTON, 690))

    def test_a_window_with_no_owning_process_falls_through(self):
        # The documented fall-through, kept: the *window* at the point has no
        # pid, so there is no application element to ask and nothing has been
        # asked yet -- which is the one case where the system-wide call can
        # still add something rather than something underneath.
        unowned = window(48, None, "Unowned", (0, 0, 1280, 800))
        backend = self.make(
            onscreen=[unowned], applications=BackendTestCase.applications()
        )
        somewhere = FakeElement(role="AXMenuItem", pid=2829)
        backend._ax.position_by_element = {backend._ax.system_wide: (0, somewhere)}
        element = backend.element_at(640, 400)
        self.assertEqual(element.role, Role.MENU_ITEM)

    def test_a_window_server_list_that_refuses_still_falls_through(self):
        # The hedge the old code had and the covering-surface rewrite dropped
        # by accident: `element_at` used to ask `window_at` inside a
        # try/except and fall through to the system-wide hit test if the
        # window-server list would not answer. The rewrite walks
        # `_onscreen()` directly, so a refusal from the enumeration became an
        # exception out of a public method where it used to degrade to the
        # one route that needs no window list at all.
        #
        # Nothing in the backend is known to raise here -- WINDOW_AT_POINT is
        # ungated and Quartz is required to construct the backend at all --
        # so this pins the tolerance rather than a reachable fault: the
        # system-wide call is a genuinely independent route, and losing the
        # window list is no reason to refuse the point.
        backend = self.make(
            onscreen=self.onscreen_windows(),
            applications=BackendTestCase.applications(),
        )
        somewhere = FakeElement(role="AXMenuItem", pid=2829)
        backend._ax.position_by_element = {backend._ax.system_wide: (0, somewhere)}

        def refuse(*_args, **_kwargs):
            raise OSError("the window server would not answer")

        backend._quartz.CGWindowListCopyWindowInfo = refuse
        backend._forget_windows()
        self.assertEqual(backend.element_at(640, 400).role, Role.MENU_ITEM)

    def test_geometry_and_hit_testing_need_the_grant(self):
        backend = self.make(trusted=False)
        with self.assertRaises(CapabilityUnsupported):
            backend.extents(macos.Element(FakeElement(role="AXButton"), backend))
        with self.assertRaises(CapabilityUnsupported):
            backend.element_at(1, 1)


class TestTheDesktopRoot(BackendTestCase):
    """The synthetic root, which exists because a Mac has no desktop-wide AX tree."""

    def setUp(self):
        self.backend = self.make(
            onscreen=self.onscreen_windows(),
            everything=self.everything_windows(),
            applications=self.applications(),
        )

    def test_the_root_reports_the_atspi_role_for_a_desktop(self):
        # Measured: the system-wide element publishes exactly four attributes and
        # answers
        # `kAXChildrenAttribute` with -25205, so it cannot be searched from. `desktop
        # frame` is at-spi's name for the element that can be.
        root = self.backend.root_element()
        self.assertEqual(root.role, "desktop frame")
        self.assertEqual(str(root), "Element('desktop frame', '')")

    def test_the_roots_children_are_the_applications(self):
        # In the window server's order, so the front-most application comes first -- and
        # including the Dock, which owns an on-screen window and a real AX tree.
        # Measured:
        # the live run's seven applications included Dock and Control Center, and
        # reporting
        # them is honest rather than sloppy.
        names = [child.name for child in self.backend.root_element().children]
        self.assertEqual(names, ["Terminal", "TextEdit", "Dock"])

    def test_an_application_answers_with_its_windows(self):
        terminal = self.backend.root_element().children[0]
        self.assertEqual(terminal.role, "application")
        self.assertEqual(
            [child.name for child in terminal.children], ["pyguitest - caffeinate"]
        )

    def test_the_root_refuses_a_click_asked_for_by_route(self):
        # `Element.click` takes `via`, so `gui.root_element().click(via=...)`
        # is a call the protocol allows -- and it died with a TypeError here
        # instead of the typed refusal every other desktop call gives,
        # because these two omitted the parameter. A caller catching
        # CapabilityUnsupported to fall back could not catch that.
        root = self.backend.root_element()
        for call, argument in (
            (root.click, "action"),
            (root.click, "pointer"),
            (root.double_click, "action"),
            (root.double_click, "pointer"),
        ):
            with self.subTest(call=call.__name__, via=argument):
                with self.assertRaises(CapabilityUnsupported):
                    call(via=argument)
                with self.assertRaises(CapabilityUnsupported):
                    call(argument)

    def test_every_method_takes_the_parameters_the_protocol_declares(self):
        # The guard for the class of bug above: a desktop root that drops a
        # parameter raises the wrong type for a call the interface says is
        # fine. Names and defaults only -- this module carries no annotations,
        # which is its own style rather than a mismatch.
        from pyguitest.backends import base

        for name in dir(base.Element):
            if name.startswith("_"):
                continue
            declared = getattr(base.Element, name)
            if isinstance(declared, property) or not callable(declared):
                continue
            with self.subTest(method=name):
                ours = inspect.signature(getattr(macos._Desktop, name))
                theirs = inspect.signature(declared)
                self.assertEqual(
                    [(p.name, p.default) for p in ours.parameters.values()],
                    [(p.name, p.default) for p in theirs.parameters.values()],
                )

    def test_the_root_refuses_every_action(self):
        # There is nothing behind it to act on, and a click that silently did nothing
        # would
        # be worse than a refusal -- the argument `atspi.Element.click` makes about an
        # element with no action.
        root = self.backend.root_element()
        for call in (root.click, root.focus, root.select, root.expand, root.collapse):
            with self.assertRaises(CapabilityUnsupported):
                call()

    def test_the_root_answers_the_read_only_members_sensibly(self):
        root = self.backend.root_element()
        self.assertEqual((root.name, root.pid, root.parent), ("", None, None))
        self.assertEqual((root.actions, root.options()), ([], []))
        self.assertTrue(root.visible)
        self.assertTrue(root.enabled)
        self.assertIsNone(root.text)
        self.assertIsNone(root.value)
        self.assertIsNone(root.checked)
        self.assertIsNone(root.expanded)

    def test_anything_else_is_below_the_root(self):
        # Worth being plain about rather than walking: the applications are the root's
        # own
        # children by construction, and no AX element links back to a desktop that does
        # not
        # exist as one.
        root = self.backend.root_element()
        self.assertTrue(root.is_ancestor_of(root.children[0]))
        self.assertFalse(root.is_ancestor_of(root))

    def test_the_root_can_be_searched_from_directly(self):
        found = self.backend.root_element().find(role=Role.WINDOW)
        self.assertEqual(found[0].name, "pyguitest - caffeinate")
        self.assertEqual(len(found), 5)

    def test_a_child_of_the_root_is_the_first_match_or_none(self):
        root = self.backend.root_element()
        self.assertEqual(root.child(role="application").name, "Terminal")
        self.assertIsNone(root.child(role="application", name="Nonexistent"))


class TestTheApplicationOrderIsFrontMostFirst(BackendTestCase):
    """`_Desktop.children` promises front-most first, and the BFS leans on it.

    `find_elements` walks breadth first *so that* a front-most application's
    shallow elements are found before a background one's deep ones, which is
    only true if the applications themselves arrive in stacking order. They
    came from `_pids`, which read the all-windows list --
    the one `_onscreen` measured as *not* front to back: in that list
    Terminal's window sat behind four TextEdit windows while the desktop
    showed it in front of them. So the tie-break ran backwards, and
    `find_element` could answer with the background application's match.

    The fixtures below pin that inversion: the two lists name the same
    processes in opposite orders, which is the shape the live machine
    reported.
    """

    def make_inverted(self, extra_everything=(), applications=None, app_pids=()):
        """A backend whose two window lists disagree about the order."""
        terminal = window(48, 690, "Terminal", (153, 79, 877, 499))
        textedit = window(268, 2829, "TextEdit", (205, 145, 673, 439))
        return self.make(
            # Front to back, which is what the on-screen list is.
            onscreen=[terminal, textedit],
            # The measured inversion: Terminal behind TextEdit here.
            everything=[textedit, terminal, *extra_everything],
            applications=applications or self.applications(),
            app_pids=app_pids,
        )

    @staticmethod
    def _regular_only(pid, name):
        """An AX application for a pid no window-server list mentions.

        Registered, because `_applications` reads `kAXRoleAttribute` off every
        candidate and the fake answers -25204 for a pid no fixture named --
        modelling the Window Server, which is the one process that refuses.
        An unregistered pid is therefore dropped before the order is even
        decided, and a test about ordering would pass for the wrong reason.
        """
        return FakeElement(
            role="AXApplication",
            attrs={"kAXTitleAttribute": name},
            children=[],
            pid=pid,
        )

    def test_an_application_only_nsworkspace_knows_about_comes_last(self):
        # The second source, and the ordering claim nothing tested: every
        # *regular* application NSWorkspace reports is searched, which is how
        # one whose windows are all closed stays reachable -- but that list
        # carries no stacking order at all, so its pids are appended after
        # the window server's rather than leading or interleaving. Preview
        # here is in neither window list, so it can only have come from
        # NSWorkspace, and it must still arrive behind what is on screen.
        #
        # `_pids` has the measurement that forced the on-screen list to lead;
        # this is the other half of that promise, and `_Desktop.children`'s
        # "front-most first" is only true if both halves hold.
        backend = self.make_inverted(
            applications={
                **self.applications(),
                1234: self._regular_only(1234, "Preview"),
            },
            app_pids=[1234],
        )
        names = [child.name for child in backend.root_element().children]
        self.assertEqual(names, ["Terminal", "TextEdit", "Preview"])

    def test_nsworkspace_does_not_reorder_what_is_on_screen(self):
        # And it cannot push in front even when it names a pid the window
        # server already listed: TextEdit is on screen *and* regular, and
        # dedup keeps it in its on-screen position rather than moving it to
        # the NSWorkspace tail or duplicating it.
        backend = self.make_inverted(app_pids=[2829, 690])
        names = [child.name for child in backend.root_element().children]
        self.assertEqual(names, ["Terminal", "TextEdit"])

    def test_the_applications_arrive_in_the_on_screen_lists_order(self):
        backend = self.make_inverted()
        names = [child.name for child in backend.root_element().children]
        self.assertEqual(names, ["Terminal", "TextEdit"])

    def test_an_application_with_nothing_on_screen_comes_after_them(self):
        # The two-source union is the point of `_pids` reading both and has to
        # survive the reordering: an application whose windows are all closed
        # or minimized is still searchable, just not ahead of what is showing.
        minimized = window(255, 2829, "TextEdit", (0, 300, 500, 500), onscreen=None)
        preview = window(300, 1234, "Preview", (10, 10, 200, 200), onscreen=None)
        applications = {
            **self.applications(),
            1234: FakeElement(
                role="AXApplication",
                attrs={"kAXTitleAttribute": "Preview"},
                children=[],
                pid=1234,
            ),
        }
        backend = self.make_inverted(
            extra_everything=[minimized, preview], applications=applications
        )
        names = [child.name for child in backend.root_element().children]
        self.assertEqual(names, ["Terminal", "TextEdit", "Preview"])

    def test_each_process_appears_once_however_many_windows_it_has(self):
        # The dedup, which the reordering must not lose: TextEdit owns four
        # windows on the live machine and is one application.
        extra = [
            window(265, 2829, "TextEdit", (176, 116, 673, 439)),
            window(263, 2829, "TextEdit", (147, 87, 673, 439)),
        ]
        backend = self.make_inverted(extra_everything=extra)
        names = [child.name for child in backend.root_element().children]
        self.assertEqual(names, ["Terminal", "TextEdit"])

    def test_the_front_applications_match_is_the_one_a_search_answers_with(self):
        # The paying consequence: `find_element` is documented to answer with
        # "the thing a person would point at", and that is the front-most
        # application's Save, not the one behind it.
        def app(pid, name):
            button = FakeElement(
                role="AXButton", attrs={"kAXTitleAttribute": "Save"}, pid=pid
            )
            return FakeElement(
                role="AXApplication",
                attrs={"kAXTitleAttribute": name},
                children=[FakeElement(role="AXWindow", children=[button], pid=pid)],
                pid=pid,
            )

        backend = self.make_inverted(
            applications={690: app(690, "Terminal"), 2829: app(2829, "TextEdit")}
        )
        found = backend.find_element(role=Role.PUSH_BUTTON, name="Save")
        self.assertEqual(found.pid, 690)


class TestRolesReadInContext(BackendTestCase):
    """The two AX roles whose meaning depends on their container.

    AX gives a tab and a list row the same role names it gives a radio button
    and a table row, with no subrole to tell them apart -- measured on a Qt
    window, where every subrole was empty. So the container is the only
    signal, and `role="page tab"` matched nothing at all on a Mac before this.
    """

    def _window(self):
        """A window holding a tab group and a list, shaped as AX reports them."""
        tabs = FakeElement(
            role="AXTabGroup",
            attrs={"kAXTitleAttribute": "Main Tabs"},
            children=[
                FakeElement(
                    role="AXRadioButton",
                    attrs={"kAXTitleAttribute": name},
                    actions=["AXPress"],
                )
                for name in ("Controls", "Choices")
            ],
        )
        # A standalone radio group: the same AX role, a different container,
        # so it must keep reading as a radio button.
        options = FakeElement(
            role="AXGroup",
            children=[
                FakeElement(
                    role="AXRadioButton",
                    attrs={"kAXTitleAttribute": "Option B"},
                    actions=["AXPress"],
                )
            ],
        )
        rows = FakeElement(
            role="AXList",
            attrs={"kAXTitleAttribute": "Row List"},
            children=[
                FakeElement(
                    role="AXRow",
                    children=[
                        FakeElement(
                            role="AXStaticText", attrs={"kAXTitleAttribute": "Row Two"}
                        )
                    ],
                )
            ],
        )
        table_row = FakeElement(
            role="AXTable",
            children=[FakeElement(role="AXRow")],
        )
        # An outline: the same AXRow again, in the third container that
        # changes its meaning -- what at-spi and UIA both call a tree item.
        outline = FakeElement(
            role="AXOutline",
            attrs={"kAXTitleAttribute": "File Tree"},
            children=[
                FakeElement(
                    role="AXRow",
                    children=[
                        FakeElement(
                            role="AXStaticText",
                            attrs={"kAXTitleAttribute": "Branch One"},
                        )
                    ],
                )
            ],
        )
        return FakeElement(
            role="AXWindow",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[tabs, options, rows, table_row, outline],
        )

    def _backend(self):
        app = FakeElement(
            role="AXApplication",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[self._window()],
            pid=4242,
        )
        listed = window(1, 4242, "PortFixture", (0, 0, 980, 620))
        return self.make(
            applications={4242: app}, onscreen=[listed], everything=[listed]
        )

    def test_a_radio_button_in_a_tab_group_is_a_page_tab(self):
        backend = self._backend()
        tab = backend.find_element(role=Role.PAGE_TAB, name="Choices")
        self.assertEqual(tab.role, Role.PAGE_TAB)

    def test_a_radio_button_outside_a_tab_group_stays_a_radio_button(self):
        # The half that makes the rule a rule rather than a rename.
        backend = self._backend()
        radio = backend.find_element(role=Role.RADIO_BUTTON, name="Option B")
        self.assertEqual(radio.role, Role.RADIO_BUTTON)

    def test_a_page_tab_search_does_not_return_ordinary_radio_buttons(self):
        # `_ax_roles` widens the walk to AXRadioButton so tabs are visited at
        # all; the predicate is what keeps Option B out of the results.
        backend = self._backend()
        names = {e.name for e in backend.find_elements(role=Role.PAGE_TAB)}
        self.assertEqual(names, {"Controls", "Choices"})

    def test_a_radio_button_search_does_not_return_the_tabs(self):
        backend = self._backend()
        names = {e.name for e in backend.find_elements(role=Role.RADIO_BUTTON)}
        self.assertEqual(names, {"Option B"})

    def test_a_row_in_a_list_is_a_list_item(self):
        backend = self._backend()
        row = backend.find_element(role=Role.LIST_ITEM, name="Row Two")
        self.assertEqual(row.role, Role.LIST_ITEM)

    def test_a_row_in_a_table_stays_a_table_row(self):
        # Exactly one: the outline's row is a tree item and must not be here.
        backend = self._backend()
        rows = backend.find_elements(role=Role.TABLE_ROW)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].role, Role.TABLE_ROW)

    def test_a_row_in_an_outline_is_a_tree_item(self):
        # What at-spi and UIA both call an outline's row; `role="tree item"`
        # matched nothing at all on a Mac before this.
        backend = self._backend()
        row = backend.find_element(role=Role.TREE_ITEM, name="Branch One")
        self.assertEqual(row.role, Role.TREE_ITEM)

    def test_a_table_row_search_does_not_return_the_outlines_rows(self):
        backend = self._backend()
        names = {e.name for e in backend.find_elements(role=Role.TABLE_ROW)}
        self.assertNotIn("Branch One", names)

    def test_a_row_takes_its_name_from_its_cells(self):
        # A Qt list row reaches AX with an empty title, description and value;
        # the text a person reads is on an AXStaticText child. Without this the
        # row has no name at all and cannot be found by one.
        backend = self._backend()
        row = backend.find_element(role=Role.LIST_ITEM, name="Row Two")
        self.assertEqual(row.name, "Row Two")

    def test_an_element_with_its_own_title_does_not_borrow_one(self):
        backend = self._backend()
        tab = backend.find_element(role=Role.PAGE_TAB, name="Controls")
        self.assertEqual(tab.name, "Controls")


class TestUnmappedRoleSpellings(BackendTestCase):
    """The bridge that keeps a `_camel_words` role searchable, end to end."""

    def _backend(self):
        win = FakeElement(
            role="AXWindow",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[
                FakeElement(
                    role="AXTable",
                    children=[
                        FakeElement(
                            role="AXRow",
                            children=[
                                FakeElement(
                                    role="AXCell",
                                    attrs={"kAXTitleAttribute": "Cell A"},
                                )
                            ],
                        )
                    ],
                ),
                FakeElement(role="AXHeading", attrs={"kAXTitleAttribute": "Section"}),
                # An acronym-cased unmapped role: `_camel_words` lowercases
                # the acronym ("html content"), which the inverse bridge
                # cannot rebuild, so the forward match in the predicate is
                # the only thing that finds it.
                FakeElement(
                    role="AXHTMLContent", attrs={"kAXTitleAttribute": "Article"}
                ),
            ],
        )
        app = FakeElement(
            role="AXApplication",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[win],
            pid=4242,
        )
        listed = window(1, 4242, "PortFixture", (0, 0, 980, 620))
        return self.make(
            applications={4242: app}, onscreen=[listed], everything=[listed]
        )

    def test_a_cell_reads_and_searches_as_a_table_cell(self):
        backend = self._backend()
        cell = backend.find_element(role=Role.TABLE_CELL, name="Cell A")
        self.assertEqual(cell.role, Role.TABLE_CELL)

    def test_the_old_camel_spelling_still_finds_the_cell(self):
        # A recording made before AXCell was mapped carries role="cell";
        # the bridge keeps it replayable.
        backend = self._backend()
        cell = backend.find_element(role="cell", name="Cell A")
        self.assertIsNotNone(cell)

    def test_an_unmapped_role_is_searchable_by_the_words_it_reads_back_as(self):
        # `Element.role` says "heading" (AXHeading through `_camel_words`);
        # a search for exactly those words has to find it, or this backend
        # names roles no search can ask for.
        backend = self._backend()
        heading = backend.find_element(role=Role.HEADING, name="Section")
        self.assertEqual(heading.role, Role.HEADING)

    def test_an_acronym_cased_unmapped_role_is_found_by_its_read_back_words(self):
        # The bridge rebuilds "html content" as AXHtmlContent, which never
        # matches the live AXHTMLContent; the predicate's forward match on
        # the role each element reads back is what finds it. The reconstructed
        # name genuinely misses, so this is the only path.
        self.assertNotIn("AXHTMLContent", macos._ax_roles("html content"))
        backend = self._backend()
        article = backend.find_element(role="html content", name="Article")
        self.assertIsNotNone(article)
        self.assertEqual(article.role, "html content")

    def test_a_search_for_an_unmapped_role_no_element_has_is_empty(self):
        # The forward match must not turn an absent role into a false hit.
        backend = self._backend()
        self.assertEqual(backend.find_elements(role="color well"), [])


class TestSwitchSubroleSearches(BackendTestCase):
    """Both directions of the switch rule, through a real search.

    The measured pane shape: switches and a plain checkbox side by side,
    so each search has something it must find and something it must not.
    """

    def _backend(self):
        win = FakeElement(
            role="AXWindow",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[
                FakeElement(
                    role="AXCheckBox",
                    attrs={
                        "kAXTitleAttribute": "Wi-Fi",
                        "kAXSubroleAttribute": "AXSwitch",
                    },
                ),
                FakeElement(
                    role="AXCheckBox",
                    attrs={"kAXTitleAttribute": "In Stage Manager"},
                ),
            ],
        )
        app = FakeElement(
            role="AXApplication",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[win],
            pid=4242,
        )
        listed = window(1, 4242, "PortFixture", (0, 0, 980, 620))
        return self.make(
            applications={4242: app}, onscreen=[listed], everything=[listed]
        )

    def test_a_switch_search_finds_only_the_switch(self):
        backend = self._backend()
        names = {e.name for e in backend.find_elements(role=Role.SWITCH)}
        self.assertEqual(names, {"Wi-Fi"})

    def test_a_check_box_search_rejects_the_switch(self):
        backend = self._backend()
        names = {e.name for e in backend.find_elements(role=Role.CHECK_BOX)}
        self.assertEqual(names, {"In Stage Manager"})


class TestSelectFallsBackToClicking(BackendTestCase):
    """`select()` where AX publishes no selection to write.

    A Qt tab publishes no `kAXSelectedAttribute` and a Qt list row publishes
    neither that nor a press -- measured. Refusing both would mean a recorded
    tab or row click could never replay on a Mac, so for the roles whose
    activation *is* their selection `select()` ends at `click()`.
    """

    def _backend(
        self, *, actions=(), selected=None, role="AXRadioButton", parent="AXTabGroup"
    ):
        attrs = {"kAXTitleAttribute": "Choices"}
        if selected is not None:
            attrs["kAXSelectedAttribute"] = selected
        self.target = FakeElement(role=role, attrs=attrs, actions=list(actions))
        container = FakeElement(role=parent, children=[self.target])
        top = FakeElement(
            role="AXWindow",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[container],
        )
        app = FakeElement(
            role="AXApplication",
            attrs={"kAXTitleAttribute": "PortFixture"},
            children=[top],
            pid=99,
        )
        listed = window(1, 99, "PortFixture", (0, 0, 980, 620))
        return self.make(applications={99: app}, onscreen=[listed], everything=[listed])

    def test_a_published_selection_is_still_written(self):
        backend = self._backend(selected=False)
        backend.find_element(role=Role.PAGE_TAB, name="Choices").select()
        self.assertIn(
            ("kAXSelectedAttribute", True),
            [(name, value) for name, value in self.target.written],
        )

    def test_a_tab_with_no_selection_attribute_is_pressed_instead(self):
        backend = self._backend(actions=["AXPress"])
        backend.find_element(role=Role.PAGE_TAB, name="Choices").select()
        self.assertIn("AXPress", self.target.performed)

    def test_a_tab_with_only_a_writable_value_is_set_not_toggled(self):
        # The tab's raw role is AXRadioButton, so before it was read in
        # context as PAGE_TAB it reached the check-box toggle and worked by
        # accident. Reading it as a tab left it with no value route at all:
        # an action-only click raised instead of activating it.
        backend = self._backend()
        self.target.attrs["kAXValueAttribute"] = 0
        tab = backend.find_element(role=Role.PAGE_TAB, name="Choices")
        tab.click(via="action")
        self.assertIn(("kAXValueAttribute", True), self.target.written)

    def test_selecting_an_already_selected_tab_does_not_clear_it(self):
        # `not checked` wrote False to a tab already reading 1, so choosing
        # the open tab closed it. Selection has to be idempotent.
        backend = self._backend()
        self.target.attrs["kAXValueAttribute"] = 1
        backend.find_element(role=Role.PAGE_TAB, name="Choices").select()
        self.assertEqual(self.target.written, [("kAXValueAttribute", True)])

    def test_selecting_an_already_checked_radio_does_not_clear_it(self):
        # The same write, reached the other way: a radio button with no
        # AXSelected and no AXPress, where select() delegates to click().
        backend = self._backend(role="AXRadioButton", parent="AXGroup")
        self.target.attrs["kAXValueAttribute"] = 1
        radio = backend.find_element(role=Role.RADIO_BUTTON, name="Choices")
        radio.select()
        self.assertEqual(self.target.written, [("kAXValueAttribute", True)])

    def test_a_check_box_is_still_toggled_rather_than_set(self):
        # The other half of the split: a check box is not a selection, and
        # clicking a ticked one has to clear it.
        backend = self._backend(role="AXCheckBox", parent="AXGroup")
        self.target.attrs["kAXValueAttribute"] = 1
        box = backend.find_element(role=Role.CHECK_BOX, name="Choices")
        box.click(via="action")
        self.assertEqual(self.target.written, [("kAXValueAttribute", False)])

    def test_a_push_button_still_refuses_to_be_selected(self):
        # The guard that keeps this a rule about selection rather than a
        # silent alias for clicking: pressing a button is not selecting it.
        backend = self._backend(actions=["AXPress"], role="AXButton", parent="AXGroup")
        button = backend.find_element(role=Role.PUSH_BUTTON, name="Choices")
        with self.assertRaises(CapabilityUnsupported):
            button.select()
        self.assertEqual(self.target.performed, [])


class TestASearchThatStoppedEarlySaysSo(unittest.TestCase):
    """The bounded walk is the one that can return a partial answer silently.

    macOS bounds its search at `_MAX_DEPTH` levels and `_MAX_NODES` nodes;
    AT-SPI and UIA bound theirs not at all. The loop used to just exit and
    return what it had, so `find_element` raised ElementNotFound for an
    element that is really there and `elements()` quietly returned a subset.

    Measured on a stock macOS 26.7 desktop, the deepest window nested 5
    levels against the 24-level bound, so nothing ordinary reaches this --
    `macos.py`'s own note names a browser or Electron tree as what does.
    That is why it warns rather than raises: the elements found are genuine,
    and failing the call would break working scripts to report a limit.
    """

    def _chain(self, length):
        """A single branch `length` deep, so only the depth bound can bite."""
        from pyguitest.backends import macos

        nodes = [mock.Mock(name=f"n{i}") for i in range(length)]

        class _Backend(macos.MacosBackend):
            def __init__(inner):
                # The trust gate `find_elements` passes through before it
                # walks; everything else it needs is overridden below.
                inner._trusted = True

            def root_element(inner):
                return nodes[0]

            def _children(inner, item):
                index = nodes.index(item) if item in nodes else None
                if index is None or index + 1 >= len(nodes):
                    return []
                return [nodes[index + 1]]

            def _same(inner, a, b):
                return a is b

            def _build_predicate(inner, *args, **kwargs):
                return lambda element: False

        return _Backend()

    def test_a_walk_that_exhausts_the_tree_is_silent(self):
        backend = self._chain(4)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            backend.find_elements(role="button")
        self.assertEqual([str(w.message) for w in caught], [])

    def test_a_walk_stopped_by_the_node_budget_warns(self):
        from pyguitest.backends import macos

        backend = self._chain(macos._MAX_NODES + 50)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            backend.find_elements(role="button")
        self.assertEqual(len(caught), 1)
        message = str(caught[0].message)
        self.assertIn("stopped early", message)
        self.assertIn("partial answer", message)

    def test_a_walk_stopped_by_the_depth_bound_warns_too(self):
        # The case the first version of this missed: a deep *single branch*
        # is cut off by the depth limit and leaves the queue EMPTY, so a
        # check for leftover branches alone never fires.
        from pyguitest.backends import macos

        backend = self._chain(macos._MAX_DEPTH + 10)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            backend.find_elements(role="button")
        self.assertEqual(len(caught), 1)
        message = str(caught[0].message)
        self.assertIn("depth limit", message)
        self.assertIn("partial answer", message)

    def test_a_branch_ending_exactly_on_the_depth_bound_is_silent(self):
        # Nothing was cut off: the node at the limit has no children, so the
        # answer is complete and must not be reported as partial.
        from pyguitest.backends import macos

        backend = self._chain(macos._MAX_DEPTH + 1)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            backend.find_elements(role="button")
        self.assertEqual([str(w.message) for w in caught], [])


if __name__ == "__main__":
    unittest.main()
