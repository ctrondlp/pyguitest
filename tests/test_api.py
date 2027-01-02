"""The user-facing convenience layer on Session."""

import ast
import ctypes
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

import pyguitest
from pyguitest import (
    AccessibilityViolation,
    BackendCallTimeout,
    Capability,
    CapabilityUnsupported,
    ClipboardMismatch,
    ElementGone,
    ElementNotActionable,
    ElementNotFound,
    FocusMismatch,
    ImageMatch,
    ImageNotFound,
    PortalTimeout,
    PyGUITestError,
    Role,
    WindowNotFound,
)
from pyguitest import png as _png
from pyguitest.backends.base import GUIBackend, Window
from pyguitest.capabilities import CapabilitySet
from pyguitest.session import Compositor, Environment, SessionType


class TestAClosedWindowIsNotShowing(unittest.TestCase):
    """`is_window_viewable` answers the same on every backend."""

    def test_false_where_the_backend_raises(self):
        class Bare(GUIBackend):
            name = "bare"
            capabilities = CapabilitySet()

        backend = Bare()
        gui = pyguitest.Session(backend, mock.Mock())
        with mock.patch.object(
            backend, "is_window_viewable", side_effect=pyguitest.WindowNotFound("gone")
        ):
            self.assertIs(gui.is_window_viewable(Window(1, backend)), False)
            with self.assertRaises(pyguitest.WindowNotFound):
                gui.is_window_viewable(Window(1, Bare()))


class FakeElement:
    def __init__(
        self,
        role,
        name,
        *,
        enabled=True,
        visible=True,
        description="",
        checkable=False,
        selectable=False,
        focused=False,
        actions=(),
        parent=None,
        children=(),
        expandable=False,
        expanded=None,
        reveals=(),
        pid=None,
    ):
        self.role = role
        self.name = name
        self.pid = pid
        self.clicked = False
        self.text = None
        self.chosen = None
        self.checked = False
        self.enabled = enabled
        self.visible = visible
        self.description = description
        self.checkable = checkable
        self.selected = False
        self.selectable = selectable
        self.focused = focused
        self.actions = list(actions)
        self.parent = parent
        self.children_reads = 0
        self.children = children
        self.expandable = expandable
        self.expanded = expanded
        self.reveals = list(reveals)
        self.expand_calls = 0

    def click(self):
        self.clicked = True

    @property
    def children(self):
        """This element's children, as a fresh list on every read.

        Fresh on purpose, and the reason the flat shape needed the fake
        changed at all: `atspi.Element.children` and `uia.Element.children`
        each enumerate the live tree and build a new list per access, so a
        list already handed out never grows. A fake returning one shared
        list would let a walk holding its pre-expansion snapshot see the
        rows GTK appends to its container -- passing here and finding
        nothing at all on a real desktop.
        """
        self.children_reads += 1
        return list(self._children)

    @children.setter
    def children(self, value):
        self._children = list(value)

    def add(self, *children):
        """Append children, pointing their `parent` back at this element."""
        for child in children:
            child.parent = self
            self._children.append(child)

    def reveal_beside(self, row, rows):
        """Publish `rows` as siblings of `row`, immediately after it.

        The container's half of GTK's shape: a real GtkTreeView puts a
        branch's revealed rows in its own child list rather than under the
        branch, which is the opposite of what UI Automation does. Called
        from `expand()` below, on whichever element `row.parent` is.
        """
        at = self._children.index(row) + 1
        for revealed in rows:
            revealed.parent = self
        self._children[at:at] = rows

    def expand(self):
        self.expand_calls += 1
        self.expanded = True
        # GTK's shape, not UIA's: what this reveals goes in the *container's*
        # child list rather than here, which is the whole of the bug
        # TestTreeItems exists to pin.
        if self.parent is not None and self.reveals:
            self.parent.reveal_beside(self, self.reveals)
            self.reveals = []

    def focus(self):
        self.focused = True

    def set_text(self, text):
        self.text = text

    def choose(self, option):
        self.chosen = option

    def _bind_session(self, session):
        """Mirror atspi.Element: record the session that handed this out."""
        self._session = session

    def double_click(self):
        """Mirror atspi.Element: the session owns the gesture, not the element."""
        self._session.double_click_element(self)


class FakeBackend(GUIBackend):
    name = "fake"

    def __init__(self):
        self.elements = [
            FakeElement(Role.PUSH_BUTTON, "OK"),
            FakeElement(Role.PUSH_BUTTON, "Cancel", enabled=False),
            FakeElement(Role.ENTRY, "Name"),
            FakeElement(Role.COMBO_BOX, "Country"),
            FakeElement(Role.CHECK_BOX, "Remember me"),
            FakeElement(
                Role.PUSH_BUTTON, "Save", visible=False, description="Save the file"
            ),
            FakeElement(Role.FRAME, "Preferences"),
        ]
        self._windows = [
            Window("a", self, title="Document - Editor", app_id="org.editor.Editor"),
            Window("b", self, title="Firefox", app_id="firefox"),
        ]

    @property
    def capabilities(self):
        return CapabilitySet(
            {Capability.ELEMENT_TREE, Capability.ELEMENT_ACTION, Capability.WINDOW_LIST}
        )

    def find_elements(
        self,
        role=None,
        name=None,
        within=None,
        enabled=None,
        visible=None,
        description=None,
        predicate=None,
    ):
        def matches_text(value, wanted):
            if hasattr(wanted, "search"):
                return wanted.search(value or "") is not None
            return value == wanted

        return [
            e
            for e in self.elements
            if (role is None or e.role == role)
            and (name is None or matches_text(e.name, name))
            and (enabled is None or e.enabled == enabled)
            and (visible is None or e.visible == visible)
            and (description is None or matches_text(e.description, description))
            and (predicate is None or predicate(e))
        ]

    def windows(self):
        return self._windows


def session():
    return pyguitest.Session(FakeBackend(), pyguitest.detect())


class FakeClipboardBackend(GUIBackend):
    """Two independent selections in memory: clipboard and PRIMARY."""

    name = "fake-clipboard"

    def __init__(self, clipboard="", primary=""):
        self._store = {False: clipboard, True: primary}

    @property
    def capabilities(self):
        return CapabilitySet({Capability.CLIPBOARD})

    def get_clipboard(self, primary=False):
        return self._store[primary]

    def set_clipboard(self, text, primary=False):
        self._store[primary] = text


class TestClipboardAssertion(unittest.TestCase):
    def test_a_matching_clipboard_passes(self):
        gui = pyguitest.Session(FakeClipboardBackend("hello"), pyguitest.detect())
        gui.assert_clipboard("hello")

    def test_a_mismatch_raises_naming_both_values(self):
        gui = pyguitest.Session(FakeClipboardBackend("hello"), pyguitest.detect())
        with self.assertRaises(ClipboardMismatch) as caught:
            gui.assert_clipboard("goodbye")
        message = str(caught.exception)
        self.assertIn("goodbye", message)
        self.assertIn("hello", message)

    def test_it_checks_primary_when_asked(self):
        # The clipboard and PRIMARY are independent selections -- checking
        # one must not accidentally read the other.
        gui = pyguitest.Session(
            FakeClipboardBackend(clipboard="clip", primary="middle-click"),
            pyguitest.detect(),
        )
        gui.assert_clipboard("middle-click", primary=True)
        with self.assertRaises(ClipboardMismatch):
            gui.assert_clipboard("clip", primary=True)

    def test_a_partial_match_is_not_good_enough(self):
        # set_clipboard() replaces rather than appends, so a caller checking
        # the round trip wants an exact match, not "contains".
        gui = pyguitest.Session(FakeClipboardBackend("hello world"), pyguitest.detect())
        with self.assertRaises(ClipboardMismatch):
            gui.assert_clipboard("hello")

    def test_the_mismatch_message_names_which_selection(self):
        gui = pyguitest.Session(FakeClipboardBackend(primary="x"), pyguitest.detect())
        with self.assertRaises(ClipboardMismatch) as caught:
            gui.assert_clipboard("y", primary=True)
        self.assertIn("PRIMARY", str(caught.exception))


class TestAccessibilityAssertions(unittest.TestCase):
    """Missing and ambiguous accessible names.

    The same defect shows up twice: a control with no name is read out by a
    screen reader as just "button", and cannot be found by
    `gui.button("Save")` either -- so it is worth catching in a GUI test
    rather than only in an audit.
    """

    def _gui(self, *elements):
        gui = session()
        gui.backend.elements = list(elements)
        return gui

    def test_an_unnamed_button_is_reported(self):
        gui = self._gui(FakeElement(Role.PUSH_BUTTON, ""))
        with self.assertRaises(AccessibilityViolation) as caught:
            gui.assert_no_missing_accessible_names()
        self.assertIn("push button", str(caught.exception))

    def test_named_controls_pass(self):
        gui = self._gui(
            FakeElement(Role.PUSH_BUTTON, "Save"),
            FakeElement(Role.ENTRY, "Name"),
        )
        gui.assert_no_missing_accessible_names()

    def test_content_and_structural_roles_are_not_required_to_have_names(self):
        # The line NAMED_ROLES draws. A label carries its text as content
        # and a panel is furniture; demanding names of these would make the
        # assertion unusable on any real application.
        gui = self._gui(
            FakeElement(Role.LABEL, ""),
            FakeElement(Role.PANEL, ""),
            FakeElement(Role.SEPARATOR, ""),
            FakeElement(Role.ICON, ""),
            FakeElement(Role.TABLE_CELL, ""),
        )
        gui.assert_accessible()

    def test_an_invisible_unnamed_control_is_not_reported(self):
        # Nobody can reach it, so it is not a labelling problem -- and a
        # hidden dialog's worth of them would bury the real findings.
        gui = self._gui(FakeElement(Role.PUSH_BUTTON, "", visible=False))
        gui.assert_no_missing_accessible_names()

    def test_two_buttons_with_one_name_are_ambiguous(self):
        gui = self._gui(
            FakeElement(Role.PUSH_BUTTON, "Delete"),
            FakeElement(Role.PUSH_BUTTON, "Delete"),
        )
        with self.assertRaises(AccessibilityViolation) as caught:
            gui.assert_no_duplicate_accessible_names()
        self.assertIn("Delete", str(caught.exception))

    def test_one_name_across_two_roles_is_ordinary(self):
        # A "Save" button beside a "Save" menu item is normal, and flagging
        # it would be noise -- so duplicates are counted per role.
        gui = self._gui(
            FakeElement(Role.PUSH_BUTTON, "Save"),
            FakeElement(Role.MENU_ITEM, "Save"),
        )
        gui.assert_no_duplicate_accessible_names()

    def test_unnamed_controls_are_not_counted_as_duplicates(self):
        # Two unnamed buttons are one problem, not two: the missing-name
        # check owns them, and reporting "'' used twice" as well would be
        # the same finding wearing a worse message.
        gui = self._gui(
            FakeElement(Role.PUSH_BUTTON, ""),
            FakeElement(Role.PUSH_BUTTON, ""),
        )
        gui.assert_no_duplicate_accessible_names()

    def test_assert_accessible_reports_missing_names_first(self):
        gui = self._gui(
            FakeElement(Role.PUSH_BUTTON, ""),
            FakeElement(Role.ENTRY, "Name"),
            FakeElement(Role.ENTRY, "Name"),
        )
        with self.assertRaises(AccessibilityViolation) as caught:
            gui.assert_accessible()
        self.assertIn("no accessible name", str(caught.exception))

    def test_the_role_set_can_be_narrowed_or_widened(self):
        gui = self._gui(FakeElement(Role.LABEL, ""))
        gui.assert_no_missing_accessible_names()  # not in NAMED_ROLES
        with self.assertRaises(AccessibilityViolation):
            gui.assert_no_missing_accessible_names(roles=[Role.LABEL])


class TestWindowIdentity(unittest.TestCase):
    """A Window is a snapshot; these are the ways to ask about *now*.

    The three failures behind this, all from one live run: a handle that
    went stale mid-script ("no window with id 106" from geometry()), a
    title that changed underneath a captured Window because the editor
    renamed itself once it had content, and no way to ask whether two
    Windows were the same one -- which is what pushed that script into
    comparing titles, the thing that produced the first two problems.
    """

    def test_two_objects_for_one_window_are_equal(self):
        # Built by hand rather than by looking twice: the fake backend hands
        # back the same object both times, where a real one constructs a new
        # Window per call -- which is the case that has to compare equal.
        gui = session()
        first = gui.find_window("Firefox")
        again = Window(first.handle, first.backend, title=first.title)
        self.assertIsNot(first, again)
        self.assertEqual(first, again)

    def test_a_different_window_is_not_equal(self):
        gui = session()
        self.assertNotEqual(gui.find_window("Firefox"), gui.find_window("Editor"))

    def test_equal_handles_from_different_backends_are_not_the_same_window(self):
        # Two members of one composite can both hand out "a" as a handle.
        # Comparing handles alone would call those the same window.
        one, two = FakeBackend(), FakeBackend()
        self.assertNotEqual(
            Window("a", one, title="Document - Editor"),
            Window("a", two, title="Document - Editor"),
        )

    def test_a_window_survives_a_set(self):
        gui = session()
        windows = set(gui.windows())
        self.assertIn(gui.find_window("Firefox"), windows)
        self.assertEqual(len(windows | set(gui.windows())), len(windows))

    def test_comparing_against_a_non_window_is_not_an_error(self):
        self.assertNotEqual(session().find_window("Firefox"), "Firefox")

    def test_refresh_window_reports_the_title_as_it_is_now(self):
        # The editor-renamed-itself case. The handle is unchanged, so it is
        # still the same window -- but the snapshot's title is stale.
        gui = session()
        stale = gui.find_window("Firefox")
        gui.backend._windows[1] = Window("b", gui.backend, title="Firefox - Private")

        fresh = gui.refresh_window(stale)
        self.assertEqual(fresh, stale)
        self.assertEqual(fresh.title, "Firefox - Private")
        self.assertEqual(stale.title, "Firefox")

    def test_refresh_window_reports_a_closed_window_as_gone(self):
        gui = session()
        window = gui.find_window("Firefox")
        gui.backend._windows = [w for w in gui.backend._windows if w != window]
        self.assertIsNone(gui.refresh_window(window))

    def test_is_window_open_follows_the_list(self):
        gui = session()
        window = gui.find_window("Firefox")
        self.assertTrue(gui.is_window_open(window))
        gui.backend._windows = [w for w in gui.backend._windows if w != window]
        self.assertFalse(gui.is_window_open(window))


class TestWindowFinders(unittest.TestCase):
    def test_find_windows_matches_a_regex(self):
        self.assertEqual(len(session().find_windows("Editor")), 1)
        self.assertEqual(len(session().find_windows(re.compile("."))), 2)

    def test_find_windows_treats_a_plain_string_literally(self):
        # A plain string is escaped before matching (as elements()/element()
        # already do for name/description), so a title containing regex
        # metacharacters can be round-tripped back in and still match
        # itself. Found live: GNOME Text Editor's own default title, "New
        # Document (Draft) - Text Editor", does not match itself unescaped,
        # since "(Draft)" reads as a capture group. "." has no special
        # meaning here unless the caller opts in with re.compile.
        self.assertEqual(session().find_windows("."), [])
        gui = session()
        gui.backend._windows.append(Window("c", gui.backend, title="Q&A (Draft)"))
        self.assertEqual(
            [w.title for w in gui.find_windows("Q&A (Draft)")], ["Q&A (Draft)"]
        )

    def test_find_window_returns_the_first_match(self):
        self.assertEqual(session().find_window("Fire").title, "Firefox")

    def test_missing_window_raises_rather_than_returning_none(self):
        with self.assertRaises(WindowNotFound):
            session().find_window("NoSuchApp")

    def test_find_window_by_app_id_alone(self):
        self.assertEqual(session().find_window(app_id="firefox").title, "Firefox")

    def test_app_id_is_an_exact_match_not_a_substring(self):
        # "fire" is a substring, not the whole app_id -- unlike a plain
        # string title, which matches as a literal substring (or pass a
        # compiled regex for full pattern power).
        self.assertEqual(session().find_windows(app_id="fire"), [])

    def test_title_and_app_id_together_both_must_match(self):
        gui = session()
        self.assertEqual(
            gui.find_windows("Firefox", app_id="firefox")[0].title, "Firefox"
        )
        self.assertEqual(gui.find_windows("Firefox", app_id="org.editor.Editor"), [])

    def test_neither_title_nor_app_id_is_an_error(self):
        with self.assertRaises(ValueError):
            session().find_windows()
        with self.assertRaises(ValueError):
            session().find_window()

    def test_empty_app_id_matches_nothing_rather_than_every_unset_window(self):
        # A window whose backend never fills app_id defaults to "" -- that
        # is "unset", not a real identifier, so it must not be findable by
        # asking for app_id="".
        gui = session()
        gui.backend._windows.append(Window("c", gui.backend, title="Untitled"))
        self.assertEqual(gui.find_windows(app_id=""), [])

    def test_app_id_may_be_several_ids_and_matches_any_of_them(self):
        gui = session()
        both = gui.find_windows(app_id=("firefox", "org.editor.Editor"))
        self.assertEqual([w.title for w in both], ["Document - Editor", "Firefox"])
        self.assertEqual(gui.find_window(app_id=("nope", "firefox")).title, "Firefox")

    def test_the_other_protocols_spelling_is_what_finds_the_window(self):
        # One window, two possible ids, neither derivable from the other:
        # the class half of WM_CLASS here, the Wayland app id a replay on
        # that protocol would report. Asking for the wrong one alone finds
        # nothing; naming both finds it.
        gui = session()
        gui.backend._windows.append(
            Window("c", gui.backend, title="Draft", app_id="gnome-text-editor")
        )
        self.assertEqual(gui.find_windows(app_id="org.gnome.TextEditor"), [])
        found = gui.find_windows(app_id=("org.gnome.TextEditor", "gnome-text-editor"))
        self.assertEqual([w.title for w in found], ["Draft"])

    def test_an_empty_sequence_of_app_ids_matches_nothing(self):
        # Same reading as app_id="": nothing named, nothing found -- rather
        # than the filter being dropped and every window coming back.
        self.assertEqual(session().find_windows(app_id=()), [])

    def test_expect_window_takes_several_app_ids_too(self):
        found = session().expect_window(app_id=("nope", "firefox"), timeout=0.1)
        self.assertEqual(found.title, "Firefox")


class TestWaitForWindow(unittest.TestCase):
    """The generic fallback: polling find_windows when there is no event feed.

    FakeBackend declares WINDOW_LIST but not WINDOW_EVENTS, so every case
    here exercises the poll loop, not backend delegation -- that path is
    covered separately below.
    """

    def test_returns_immediately_when_already_open(self):
        gui = session()
        window = gui.wait_for_window("Editor", timeout=1, interval=0.01)
        self.assertEqual(window.title, "Document - Editor")

    def test_returns_none_on_timeout_rather_than_raising(self):
        gui = session()
        self.assertIsNone(
            gui.wait_for_window("NoSuchWindow", timeout=0.05, interval=0.01)
        )

    def test_keeps_polling_until_the_window_actually_appears(self):
        gui = session()
        all_windows = gui.backend._windows
        gui.backend._windows = []
        calls = []

        def flaky_windows():
            calls.append(None)
            if len(calls) >= 3:
                gui.backend._windows = all_windows
            return gui.backend._windows

        gui.backend.windows = flaky_windows
        window = gui.wait_for_window("Editor", timeout=2, interval=0.01)
        self.assertEqual(window.title, "Document - Editor")
        self.assertGreaterEqual(len(calls), 3)

    def test_delegates_to_the_backend_when_window_events_is_supported(self):
        class EventBackend(FakeBackend):
            def __init__(self):
                super().__init__()
                self.asked = None

            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def wait_for_window(self, title, timeout):
                self.asked = (title, timeout)
                return self.windows()[0]

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        window = gui.wait_for_window("Editor", timeout=5)
        # In slices, so a window that appears between the backend's check and
        # its subscription costs one slice rather than the whole wait.
        self.assertEqual(gui.backend.asked, ("Editor", pyguitest._EVENT_SLICE))
        self.assertEqual(window.title, "Document - Editor")

    def test_the_fast_path_normalizes_a_window_across_composite_members(self):
        # Live-found through pyguitest-recorder on COSMIC+XWayland: the
        # member serving WINDOW_EVENTS (no WINDOW_PLACEMENT there) is not
        # always the one geometry()/move_window() get routed to. Without
        # CompositeBackend._normalize_window, this returns a Window whose
        # handle only the events member understands, and the next
        # window-family call on it crashes in a different backend entirely.
        # See TestNormalizeWindowAcrossEventsAndPlacement in
        # test_composite.py for the unit-level coverage of the mechanism
        # itself; this confirms Session.wait_for_window actually uses it.
        #
        # KDE's shape rather than COSMIC's, for the reason that unit test
        # gives: `_WINDOW_AUTHORITY` now leaves the window family with
        # `cosmic` itself, so there the events member and the family provider
        # are the same backend and nothing needs re-homing. `kwinevents`
        # serves WINDOW_EVENTS and nothing else, with the family on
        # `kdotool`, so the split this covers is still real there.
        from pyguitest.backends.composite import CompositeBackend

        class EventsOnly(GUIBackend):
            name = "kwinevents"
            capabilities = CapabilitySet({Capability.WINDOW_EVENTS})

            def __init__(self, issued):
                self._issued = issued

            def wait_for_window(self, title, timeout):
                return self._issued

        class PlacementOnly(GUIBackend):
            name = "kdotool"
            capabilities = CapabilitySet(
                {
                    Capability.WINDOW_LIST,
                    Capability.WINDOW_STATE,
                    Capability.WINDOW_GEOMETRY,
                    Capability.WINDOW_ACTIVATE,
                    Capability.WINDOW_PLACEMENT,
                }
            )

            def __init__(self, issued):
                self._issued = issued

            def windows(self):
                return [self._issued]

        events = EventsOnly(None)
        placement = PlacementOnly(None)
        events._issued = Window(handle=0xFF000001, backend=events, title="Editor")
        placement._issued = Window(handle=object(), backend=placement, title="Editor")
        composite = CompositeBackend([events, placement])
        gui = pyguitest.Session(composite, pyguitest.detect())

        window = gui.wait_for_window("Editor", timeout=5)
        self.assertIs(window.backend, placement)

    def test_a_window_the_subscription_missed_is_found_by_the_next_slice(self):
        class EventBackend(FakeBackend):
            def __init__(self):
                super().__init__()
                self.slices = 0

            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def wait_for_window(self, title, timeout):
                # The first slice checks, subscribes, and sees no event -- the
                # window opened in the gap between. The second slice's check
                # finds it.
                self.slices += 1
                if self.slices == 1:
                    return None
                return self.windows()[0]

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        with mock.patch.object(pyguitest, "_EVENT_SLICE", 0.01):
            window = gui.wait_for_window("Editor", timeout=None)
        self.assertIsNotNone(window)
        self.assertEqual(gui.backend.slices, 2)

    def test_an_attempt_that_ends_early_sleeps_out_the_rest_of_its_slice(self):
        # Nothing promises an event stream lasts as long as it was given:
        # SwayCLI._stream ends when its subprocess closes the socket, so a
        # fruitless attempt can answer in microseconds. Without the sleep,
        # `timeout=None` turned this loop into a spin -- a wait that looked
        # like a hang while burning a core and re-subscribing thousands of
        # times a second.
        class EventBackend(FakeBackend):
            def __init__(self):
                super().__init__()
                self.slices = 0

            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def wait_for_window(self, title, timeout):
                self.slices += 1
                return None if self.slices < 3 else self.windows()[0]

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        slept: list[float] = []
        with (
            mock.patch.object(pyguitest, "_EVENT_SLICE", 0.05),
            mock.patch.object(pyguitest.time, "sleep", slept.append),
        ):
            window = gui.wait_for_window("Editor", timeout=None)
        self.assertIsNotNone(window)
        self.assertEqual(gui.backend.slices, 3)
        # One nap per fruitless slice, each very nearly the whole slice --
        # the attempt itself returned immediately.
        self.assertEqual(len(slept), 2)
        self.assertTrue(all(nap > 0.04 for nap in slept), slept)

    def test_a_slice_that_runs_its_full_length_is_not_slept_on_top(self):
        # The sleep is the slice's *unused* remainder, so a stream that
        # really does wait out its slice must not have another one added.
        class EventBackend(FakeBackend):
            def __init__(self):
                super().__init__()
                self.slices = 0

            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def wait_for_window(self, title, timeout):
                self.slices += 1
                time.sleep(timeout)
                return None if self.slices < 2 else self.windows()[0]

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        slept: list[float] = []
        real_sleep = time.sleep

        def record(seconds):
            slept.append(seconds)
            real_sleep(seconds)

        with (
            mock.patch.object(pyguitest, "_EVENT_SLICE", 0.02),
            mock.patch.object(pyguitest.time, "sleep", record),
        ):
            self.assertIsNotNone(gui.wait_for_window("Editor", timeout=None))
        # Both real naps are the backend's own, one per slice; the loop added
        # no slice of its own, because the attempt consumed the whole thing.
        #
        # Bounded rather than compared exactly: Windows' clock granularity is
        # about 15 ms, so a 20 ms sleep can measure as marginally short and
        # leave the loop a remainder of a few microseconds to sleep out. That
        # dust is not the regression this test is about -- a *whole extra
        # slice* is -- and an `assertEqual` on the list failed on Win10 under
        # suite load while passing on its own.
        naps = [nap for nap in slept if nap >= 0.01]
        self.assertEqual(naps, [0.02, 0.02], slept)
        self.assertLess(sum(nap for nap in slept if nap < 0.01), 0.01, slept)

    def test_a_compiled_title_reaches_the_backend_with_its_flags(self):
        # Its `.pattern` string would drop re.IGNORECASE: found live on
        # Windows, where find_windows matched and this path timed out.
        class EventBackend(FakeBackend):
            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def wait_for_window(self, title, timeout):
                pattern = re.compile(title)
                found = [w for w in self.windows() if pattern.search(w.title)]
                return found[-1] if found else None

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        window = gui.wait_for_window(re.compile("editor", re.I), timeout=1)
        self.assertIsNotNone(window)
        self.assertEqual(window.title, "Document - Editor")

    def test_app_id_always_polls_even_when_window_events_is_supported(self):
        # The event-driven backends only ever learned to match a title, so
        # naming app_id -- with or without a title -- must not reach them.
        class EventBackend(FakeBackend):
            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def wait_for_window(self, title, timeout):
                raise AssertionError("app_id must not delegate to the backend")

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        window = gui.wait_for_window(app_id="firefox", timeout=1, interval=0.01)
        self.assertEqual(window.title, "Firefox")

    def test_by_app_id_alone(self):
        gui = session()
        window = gui.wait_for_window(app_id="firefox", timeout=1, interval=0.01)
        self.assertEqual(window.title, "Firefox")

    def test_title_and_app_id_together_both_must_match(self):
        gui = session()
        self.assertIsNone(
            gui.wait_for_window(
                "Firefox", app_id="org.editor.Editor", timeout=0.05, interval=0.01
            )
        )

    def test_neither_title_nor_app_id_is_an_error(self):
        with self.assertRaises(ValueError):
            session().wait_for_window()


class FocusBackend(FakeBackend):
    """A FakeBackend that can also answer `active_window`.

    A controllable, poppable sequence of answers -- WINDOW_STATE is
    otherwise undeclared on FakeBackend, so `wait_window_focus` has nothing
    to poll.
    """

    def __init__(self, focus_sequence=(None,)):
        super().__init__()
        self._focus_sequence = list(focus_sequence)
        self.calls = 0

    @property
    def capabilities(self):
        return CapabilitySet(
            set(FakeBackend.capabilities.fget(self)) | {Capability.WINDOW_STATE}
        )

    def active_window(self):
        self.calls += 1
        if len(self._focus_sequence) > 1:
            return self._focus_sequence.pop(0)
        return self._focus_sequence[0]


class TestWaitWindowFocus(unittest.TestCase):
    def test_returns_true_immediately_when_already_focused(self):
        backend = FocusBackend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        target = backend._windows[0]
        backend._focus_sequence = [target]
        self.assertTrue(gui.wait_window_focus(target, timeout=1, interval=0.01))
        self.assertEqual(backend.calls, 1)

    def test_polls_until_the_window_actually_gains_focus(self):
        backend = FocusBackend(focus_sequence=[None, None, None])
        gui = pyguitest.Session(backend, pyguitest.detect())
        target = backend._windows[0]
        backend._focus_sequence = [None, None, target]
        self.assertTrue(gui.wait_window_focus(target, timeout=2, interval=0.01))
        self.assertGreaterEqual(backend.calls, 3)

    def test_returns_false_on_timeout_rather_than_raising(self):
        backend = FocusBackend(focus_sequence=[None])
        gui = pyguitest.Session(backend, pyguitest.detect())
        target = backend._windows[0]
        self.assertFalse(gui.wait_window_focus(target, timeout=0.05, interval=0.01))

    def test_a_different_window_holding_focus_does_not_count(self):
        backend = FocusBackend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        target, other = backend._windows
        backend._focus_sequence = [other]
        self.assertFalse(gui.wait_window_focus(target, timeout=0.05, interval=0.01))


class SettlingBackend(FocusBackend):
    """A FocusBackend that also answers geometry() and activate_window().

    Geometry is fixed (already settled); activate_window() records each
    call and the *next* active_window() answer only changes once enough
    calls have been made, so a test can assert the request was retried
    rather than trusted the first time.
    """

    def __init__(self, activations_needed=1):
        super().__init__(focus_sequence=[None])
        self.activations_needed = activations_needed
        self.activate_calls = 0

    @property
    def capabilities(self):
        return CapabilitySet(
            set(FocusBackend.capabilities.fget(self))
            | {Capability.WINDOW_GEOMETRY, Capability.WINDOW_ACTIVATE}
        )

    def geometry(self, window):
        return (0, 0, 100, 100)

    def activate_window(self, window):
        self.activate_calls += 1
        if self.activate_calls >= self.activations_needed:
            self._focus_sequence = [window]


class TestExpectWindow(unittest.TestCase):
    """expect_window: wait_for_window's raising sibling, and nothing more."""

    def test_returns_the_window_once_found(self):
        gui = session()
        window = gui.expect_window("Editor", timeout=1)
        self.assertEqual(window.title, "Document - Editor")

    def test_raises_window_not_found_instead_of_returning_none(self):
        gui = session()
        with self.assertRaises(WindowNotFound):
            gui.expect_window("NoSuchWindow", timeout=0.05)

    def test_raises_by_app_id_too(self):
        gui = session()
        with self.assertRaises(WindowNotFound):
            gui.expect_window(app_id="no.such.app", timeout=0.05)

    def test_does_not_activate_the_window_it_finds(self):
        # Regression, found live on MATE: expect_window used to activate
        # every window it found. Binding the desktop while an application
        # menu was open raised the desktop, dismissed the menu, and left
        # every click that followed landing on nothing. A lookup must stay
        # a lookup.
        backend = SettlingBackend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.expect_window("Editor", timeout=1)
        self.assertEqual(backend.activate_calls, 0)


class FlakyActivationBackend(SettlingBackend):
    """Activation that raises on its first `fail_times` attempts, then works.

    The shape `focus_window`'s retry exists for: a window manager that drops
    or mishandles the first request rather than one that cannot honour it at
    all. `BackendCallTimeout` because it is the real-world instance -- a
    window-manager call that hung and was abandoned -- and because it is a
    `PyGUITestError` rather than a capability refusal, which is the
    distinction `focus_window` now draws.
    """

    def __init__(self, fail_times=1, activations_needed=1):
        super().__init__(activations_needed=activations_needed)
        self.fail_times = fail_times
        self.failures = 0

    def activate_window(self, window):
        if self.failures < self.fail_times:
            self.failures += 1
            self.activate_calls += 1
            # Both arguments, or this constructs nothing: BackendCallTimeout
            # takes (what, timeout), so the one-argument form raised
            # TypeError instead -- which focus_window's broad `except` also
            # catches, so these tests passed while never once exercising the
            # backend-timeout path they exist for.
            raise BackendCallTimeout("activate_window", 5.0)
        return super().activate_window(window)


class TestFocusWindow(unittest.TestCase):
    """focus_window: the activation expect_window deliberately does not do."""

    def test_retries_activation_until_it_actually_takes(self):
        backend = SettlingBackend(activations_needed=3)
        gui = pyguitest.Session(backend, pyguitest.detect())
        target = backend._windows[0]
        self.assertTrue(gui.focus_window(target))
        self.assertGreaterEqual(backend.activate_calls, 3)

    def test_returns_false_when_activation_never_takes(self):
        backend = SettlingBackend(activations_needed=99)
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertFalse(gui.focus_window(backend._windows[0], attempts=2))
        self.assertEqual(backend.activate_calls, 2)

    def test_reports_false_rather_than_raising_without_the_capabilities(self):
        # FakeBackend declares neither WINDOW_GEOMETRY nor WINDOW_ACTIVATE:
        # not being able to ask is not a different answer from "it did not
        # take", and must not become an exception out of a best-effort call.
        gui = session()
        self.assertFalse(gui.focus_window(gui.find_window("Editor")))

    def test_a_transient_activation_failure_does_not_abandon_the_retry(self):
        """One failed attempt must not consume the other four.

        Regression: the retry loop caught every exception and returned False,
        so a `BackendCallTimeout` on the first pass -- a window-manager call
        that hung and was abandoned, the archetypal transient failure -- gave
        up immediately on the one call whose whole purpose is to out-wait a
        window manager that grants focus late.
        """
        backend = FlakyActivationBackend(fail_times=1)
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertTrue(gui.focus_window(backend._windows[0], attempts=3))
        self.assertEqual(backend.failures, 1)

    def test_a_capability_refusal_still_gives_up_at_once(self):
        """The other half: retrying what cannot be asked is wasted work.

        FakeBackend declares no WINDOW_ACTIVATE, so `activate_window` refuses
        identically every time. That must cost one refusal, not `attempts` of
        them -- which is what separates it from the transient case above.
        """
        calls = []
        gui = session()
        window = gui.find_window("Editor")

        def refuse(_window):
            calls.append(_window)
            raise CapabilityUnsupported(
                Capability.WINDOW_ACTIVATE, "fake", "no activation here"
            )

        with mock.patch.object(gui, "activate_window", refuse):
            self.assertFalse(gui.focus_window(window, attempts=5))
        self.assertEqual(len(calls), 1, "a refusal should not be retried")

    def test_returns_false_when_every_attempt_fails_transiently(self):
        """Exhausting the retries is still a False, never a raised error."""
        backend = FlakyActivationBackend(fail_times=99)
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertFalse(gui.focus_window(backend._windows[0], attempts=3))
        self.assertEqual(backend.failures, 3, "should have used every attempt")


class TestWaitWindowClose(unittest.TestCase):
    def test_returns_true_immediately_if_already_closed(self):
        gui = session()
        ghost = Window("gone", gui.backend, title="Ghost")
        self.assertTrue(gui.wait_window_close(ghost, timeout=1, interval=0.01))

    def test_polls_until_the_window_disappears(self):
        gui = session()
        target = gui.find_window("Editor")
        calls = []

        def flaky_windows():
            calls.append(None)
            if len(calls) >= 3:
                return [w for w in gui.backend._all if w.handle != target.handle]
            return gui.backend._all

        gui.backend._all = gui.backend._windows
        gui.backend.windows = flaky_windows
        self.assertTrue(gui.wait_window_close(target, timeout=2, interval=0.01))
        self.assertGreaterEqual(len(calls), 3)

    def test_returns_false_on_timeout_while_still_open(self):
        gui = session()
        target = gui.find_window("Editor")
        self.assertFalse(gui.wait_window_close(target, timeout=0.05, interval=0.01))

    def test_matches_by_handle_not_by_title(self):
        # Two windows can share a title; a title can also change before the
        # window actually closes. Only the handle identifies it reliably.
        gui = session()
        target = gui.find_window("Editor")
        gui.backend._windows = [w for w in gui.backend._windows if w is not target]
        self.assertTrue(gui.wait_window_close(target, timeout=1, interval=0.01))

    def test_delegates_to_window_events_when_supported(self):
        from pyguitest.backends.windows import WindowEvent

        class EventBackend(FakeBackend):
            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def window_events(self, timeout=None):
                closing = self._windows[0]
                yield WindowEvent(change="close", window=closing)

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        target = gui.find_window("Editor")
        self.assertTrue(gui.wait_window_close(target, timeout=1))

    def test_a_close_the_subscription_missed_does_not_hang(self):
        # The window closes after the open check and before the subscription
        # exists, so no close event ever arrives. With timeout=None this used
        # to block for good.
        class EventBackend(FakeBackend):
            @property
            def capabilities(self):
                return CapabilitySet(
                    set(FakeBackend.capabilities.fget(self))
                    | {Capability.WINDOW_EVENTS}
                )

            def window_events(self, timeout=None):
                # A real subscription asked for no timeout never ends when the
                # event it waits for has already happened.
                if timeout is None:
                    raise AssertionError("an unbounded subscription blocks forever")
                self._windows = []  # closed, silently
                time.sleep(timeout)
                return iter(())

        gui = pyguitest.Session(EventBackend(), pyguitest.detect())
        target = gui.find_window("Editor")
        with mock.patch.object(pyguitest, "_EVENT_SLICE", 0.01):
            self.assertTrue(gui.wait_window_close(target, timeout=None))


class TestPollUntil(unittest.TestCase):
    """The private primitive every wait_* method below is now built on."""

    def test_returns_the_producers_actual_value_not_just_true(self):
        # wait_until only ever reports True/False -- this is the one place
        # that hands back what was actually found (a Window, an Element, a
        # pid), which is what makes wait_for_window et al. buildable on it.
        gui = session()
        self.assertEqual(gui._poll_until(lambda: "found it", 1, 0.01), "found it")

    def test_returns_none_on_timeout_rather_than_the_last_falsy_value(self):
        gui = session()
        self.assertIsNone(gui._poll_until(lambda: None, 0.05, 0.01))

    def test_stops_polling_the_moment_the_producer_turns_truthy(self):
        gui = session()
        calls = []

        def producer():
            calls.append(None)
            return "done" if len(calls) >= 3 else None

        self.assertEqual(gui._poll_until(producer, 2, 0.01), "done")
        self.assertEqual(len(calls), 3)

    def test_the_sleep_is_clamped_to_what_is_left_of_the_timeout(self):
        # The deadline was checked before the sleep and the sleep was the
        # full interval, so the last pass overshot the caller's own timeout
        # by up to one interval: timeout=0.05 with interval=1.0 blocked for
        # a full second, a twentyfold overrun of a bound every public
        # wait_*/expect_* documents in seconds.
        gui = session()
        started = time.monotonic()
        self.assertIsNone(gui._poll_until(lambda: None, 0.05, 1.0))
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5, f"overshot the 0.05s timeout by {elapsed:.3f}s")

    def test_a_falsy_answer_can_still_count_as_found(self):
        # `found` exists for wait_for_process, whose real answer can be pid
        # 0 -- Windows' System Idle Process. Plain truthiness read that as
        # "nothing yet" and polled the whole timeout out.
        gui = session()
        self.assertEqual(
            gui._poll_until(lambda: 0, 0.05, 0.01, found=lambda v: v is not None), 0
        )

    def test_truthiness_is_still_the_default_so_wait_until_keeps_working(self):
        # wait_until passes a predicate whose False means "not yet": the
        # default must not treat that as an answer.
        gui = session()
        self.assertIsNone(gui._poll_until(lambda: False, 0.05, 0.01))


class TestWaitUntil(unittest.TestCase):
    def test_returns_true_immediately_when_predicate_is_already_true(self):
        gui = session()
        self.assertTrue(gui.wait_until(lambda: True, timeout=1, interval=0.01))

    def test_returns_false_on_timeout_rather_than_raising(self):
        gui = session()
        self.assertFalse(gui.wait_until(lambda: False, timeout=0.05, interval=0.01))

    def test_keeps_polling_until_element_state_actually_changes(self):
        gui = session()
        button = gui.button("OK")
        button.enabled = False
        calls = []

        def became_enabled():
            calls.append(None)
            if len(calls) >= 3:
                button.enabled = True
            return button.enabled

        self.assertTrue(gui.wait_until(became_enabled, timeout=2, interval=0.01))
        self.assertGreaterEqual(len(calls), 3)


class TestWaitForElement(unittest.TestCase):
    def test_returns_immediately_when_already_present(self):
        gui = session()
        element = gui.wait_for_element(
            role=Role.PUSH_BUTTON, name="OK", timeout=1, interval=0.01
        )
        self.assertEqual(element.name, "OK")

    def test_returns_none_on_timeout_rather_than_raising(self):
        gui = session()
        self.assertIsNone(
            gui.wait_for_element(name="NoSuchElement", timeout=0.05, interval=0.01)
        )

    def test_keeps_polling_until_the_element_actually_appears(self):
        gui = session()
        all_elements = gui.backend.elements
        gui.backend.elements = [e for e in all_elements if e.name != "OK"]
        calls = []

        def flaky_find_elements(role=None, name=None, within=None):
            calls.append(None)
            if len(calls) >= 3:
                gui.backend.elements = all_elements
            return [
                e
                for e in gui.backend.elements
                if (role is None or e.role == role) and (name is None or e.name == name)
            ]

        gui.backend.find_elements = flaky_find_elements
        element = gui.wait_for_element(
            role=Role.PUSH_BUTTON, name="OK", timeout=2, interval=0.01
        )
        self.assertEqual(element.name, "OK")
        self.assertGreaterEqual(len(calls), 3)


class TestExpectElement(unittest.TestCase):
    """expect_element: wait_for_element's raising sibling."""

    def test_returns_the_element_once_found(self):
        gui = session()
        element = gui.expect_element(role=Role.PUSH_BUTTON, name="OK", timeout=1)
        self.assertEqual(element.name, "OK")

    def test_raises_element_not_found_instead_of_returning_none(self):
        gui = session()
        with self.assertRaises(ElementNotFound):
            gui.expect_element(name="NoSuchElement", timeout=0.05)


class TestExpectText(unittest.TestCase):
    def test_passes_when_the_text_already_matches(self):
        gui = session()
        gui.element(name="Name").set_text("hello")
        gui.expect_text(name="Name", equals="hello", timeout=0.2)

    def test_raises_a_readable_assertion_error_otherwise(self):
        gui = session()
        with self.assertRaisesRegex(AssertionError, "expected 'Name' to read 'hello'"):
            gui.expect_text(name="Name", equals="hello", timeout=0.05)

    def test_the_failure_reports_what_the_last_poll_saw(self):
        # Reading once more after the deadline can find the very text that
        # was wanted, and say "expected 'hello' ... but it reads 'hello'".
        gui = session()
        texts = iter(["stale", "hello"])
        element = mock.Mock()
        type(element).text = mock.PropertyMock(side_effect=lambda: next(texts))
        with mock.patch.object(type(gui), "expect_element", return_value=element):
            with self.assertRaisesRegex(AssertionError, "but it reads 'stale'"):
                gui.expect_text(name="Name", equals="hello", timeout=0)


class TestExpectationsFollowARebuiltWidget(unittest.TestCase):
    """The state read is that of the element there now, not of the first found.

    A wrapper whose widget was destroyed keeps answering -- `checked` and
    `enabled` False, `text` None -- which passed for "unchecked" and
    "disabled" on GTK 3, GTK 4 and Qt 6 (measured 2026-12-27).
    """

    def _rebuilding(self, replacement):
        """A session whose "Autosave" box is swapped out after the first read."""
        gui = session()
        original = FakeElement(Role.CHECK_BOX, "Autosave")
        original.checked = True
        gui.backend.elements.append(original)

        def destroy_and_replace():
            original.checked = original.enabled = False
            gui.backend.elements.remove(original)
            if replacement is not None:
                gui.backend.elements.append(replacement)

        return gui, destroy_and_replace

    def _after_the_first_poll(self, act):
        """Patch the poll's sleep so `act` runs once, between two polls."""
        pending = [act]
        real_sleep = time.sleep

        def sleep(seconds):
            if pending:
                pending.pop()()
            real_sleep(min(seconds, 0.005))

        return mock.patch.object(pyguitest.time, "sleep", side_effect=sleep)

    def test_the_replacement_is_what_gets_judged(self):
        replacement = FakeElement(Role.CHECK_BOX, "Autosave")
        replacement.checked = True
        gui, rebuild = self._rebuilding(replacement)
        with self._after_the_first_poll(rebuild):
            with self.assertRaisesRegex(AssertionError, "but it is checked"):
                gui.expect_checked(name="Autosave", checked=False, timeout=0.1)

    def test_waiting_for_disabled_does_not_pass_on_a_destroyed_control(self):
        replacement = FakeElement(Role.CHECK_BOX, "Autosave")
        gui, rebuild = self._rebuilding(replacement)
        with self._after_the_first_poll(rebuild):
            with self.assertRaisesRegex(AssertionError, "but it is enabled"):
                gui.expect_disabled(name="Autosave", timeout=0.1)

    def test_the_replacement_reaching_the_state_passes(self):
        replacement = FakeElement(Role.CHECK_BOX, "Autosave")
        replacement.checked = False
        gui, rebuild = self._rebuilding(replacement)
        with self._after_the_first_poll(rebuild):
            gui.expect_checked(name="Autosave", checked=False, timeout=1)

    def test_a_control_that_never_comes_back_is_not_found(self):
        gui, rebuild = self._rebuilding(None)
        with self._after_the_first_poll(rebuild):
            with self.assertRaisesRegex(ElementNotFound, "'Autosave'.* left the tree"):
                gui.expect_checked(name="Autosave", checked=False, timeout=0.1)

    def _renaming(self, change):
        """A session whose "Play" button is altered after the first read."""
        gui = session()
        button = FakeElement(Role.PUSH_BUTTON, "Play")
        gui.backend.elements.append(button)
        return gui, lambda: change(button)

    def test_a_control_that_renames_itself_is_still_followed(self):
        # A Play button that reads Pause once it is checked, a label named
        # after its own text.
        def pressed(button):
            button.name, button.checked = "Pause", True

        gui, press = self._renaming(pressed)
        with self._after_the_first_poll(press):
            gui.expect_checked(name="Play", checked=True, timeout=1)

    def test_a_renamed_control_in_the_wrong_state_is_a_failed_expectation(self):
        gui, rename = self._renaming(lambda b: setattr(b, "name", "Pause"))
        with self._after_the_first_poll(rename):
            with self.assertRaisesRegex(AssertionError, "but it is unchecked"):
                gui.expect_checked(name="Play", checked=True, timeout=0.1)

    def test_a_destroyed_control_is_not_taken_for_a_renamed_one(self):
        # What a destroyed widget's wrapper answers: no name (Qt), or a name
        # with nothing on screen, or an error (GTK).
        class Raising(FakeElement):
            gone = False

            @property
            def name(self):
                if self.gone:
                    raise RuntimeError("atspi_error: no such object")
                return self._name

            @name.setter
            def name(self, value):
                self._name = value

        def blank(element):
            element.name, element.enabled = "", False

        def hidden(element):
            element.name, element.visible, element.enabled = "Other", False, False

        def raises(element):
            element.gone, element.enabled = True, False

        for destroy in (blank, hidden, raises):
            with self.subTest(destroy=destroy.__name__):
                gui = session()
                element = Raising(Role.PUSH_BUTTON, "Play")
                gui.backend.elements.append(element)

                def leave(element=element, gui=gui, destroy=destroy):
                    destroy(element)
                    gui.backend.elements.remove(element)

                with self._after_the_first_poll(leave):
                    with self.assertRaises(ElementNotFound):
                        gui.expect_disabled(name="Play", timeout=0.1)

    def test_a_hung_or_vanished_application_says_so(self):
        for error in (BackendCallTimeout("name", 5.0), ElementGone("gone")):
            with self.subTest(error=type(error).__name__):
                gui = session()
                element = mock.Mock()
                type(element).name = mock.PropertyMock(side_effect=error)
                with self.assertRaises(type(error)):
                    gui._was_renamed(element, "Play")

    def test_a_state_already_right_costs_one_search(self):
        gui, _ = self._rebuilding(None)
        with mock.patch.object(
            gui.backend, "find_elements", wraps=gui.backend.find_elements
        ) as search:
            gui.expect_checked(name="Autosave", checked=True, timeout=1)
        self.assertEqual(search.call_count, 1)


class TestExpectChecked(unittest.TestCase):
    def test_passes_when_already_in_the_wanted_state(self):
        gui = session()
        gui.expect_checked(name="Remember me", checked=False, timeout=0.2)

    def test_raises_a_readable_assertion_error_otherwise(self):
        gui = session()
        with self.assertRaisesRegex(AssertionError, "expected .* to be checked"):
            gui.expect_checked(name="Remember me", checked=True, timeout=0.05)


class TestExpectShowing(unittest.TestCase):
    def test_passes_when_already_visible(self):
        gui = session()
        gui.expect_showing(name="OK", timeout=0.2)

    def test_raises_a_readable_assertion_error_when_not_visible(self):
        gui = session()
        with self.assertRaisesRegex(AssertionError, "expected .* to be showing"):
            gui.expect_showing(role=Role.PUSH_BUTTON, name="Save", timeout=0.05)


class TestExpectEnabled(unittest.TestCase):
    def test_passes_when_already_enabled(self):
        gui = session()
        gui.expect_enabled(name="OK", timeout=0.2)

    def test_passes_when_disabled_and_disabled_expected(self):
        gui = session()
        gui.expect_enabled(name="Cancel", enabled=False, timeout=0.2)
        gui.expect_disabled(name="Cancel", timeout=0.2)

    def test_raises_a_readable_error_when_not_enabled(self):
        gui = session()
        with self.assertRaisesRegex(
            AssertionError, "expected 'Cancel' to be enabled, but it is disabled"
        ):
            gui.expect_enabled(name="Cancel", timeout=0.05)

    def test_expect_disabled_raises_when_the_control_is_enabled(self):
        gui = session()
        with self.assertRaisesRegex(
            AssertionError, "expected 'OK' to be disabled, but it is enabled"
        ):
            gui.expect_disabled(name="OK", timeout=0.05)

    def test_a_role_only_call_names_the_role(self):
        gui = session()
        with self.assertRaisesRegex(
            AssertionError, "expected the 'push button' element to be disabled"
        ):
            gui.expect_disabled(role=Role.PUSH_BUTTON, timeout=0.05)


class TestExpectValue(unittest.TestCase):
    def test_passes_when_the_value_matches(self):
        gui = session()
        element = FakeElement(Role.PROGRESS_BAR, "Copying")
        element.value = 100.0
        gui.backend.elements.append(element)
        gui.expect_value(name="Copying", equals=100.0, timeout=0.2)

    def test_raises_a_readable_error_on_mismatch(self):
        gui = session()
        element = FakeElement(Role.PROGRESS_BAR, "Copying")
        element.value = 40.0
        gui.backend.elements.append(element)
        with self.assertRaisesRegex(
            AssertionError,
            "expected 'Copying' to have value 100.0, but it reads 40.0",
        ):
            gui.expect_value(name="Copying", equals=100.0, timeout=0.05)

    def test_a_valueless_control_fails_rather_than_matching(self):
        # None publishes no value and matches no `equals`, so it fails rather
        # than passing by accident.
        gui = session()
        element = FakeElement(Role.PUSH_BUTTON, "Plain")
        element.value = None
        gui.backend.elements.append(element)
        with self.assertRaises(AssertionError):
            gui.expect_value(name="Plain", equals=0.0, timeout=0.05)


class TestTheTwoPhaseExpectations(unittest.TestCase):
    """What the expect_* family shares.

    Each is two sequential waits -- find the element, then watch its state --
    and both are handed the same `timeout`. That is documented on all of them
    because it surprises people twice: the budget is twice what the argument
    reads as, and the two phases fail with different exception types.
    """

    CALLS = (
        ("expect_text", {"name": "Name", "equals": "nope"}),
        ("expect_checked", {"name": "Remember me", "checked": True}),
        ("expect_showing", {"role": Role.PUSH_BUTTON, "name": "Save"}),
        ("expect_enabled", {"name": "Save", "enabled": False}),
        ("expect_value", {"name": "Save", "equals": 99.0}),
    )

    def test_both_phases_are_given_the_whole_timeout(self):
        """So the worst case is 2x `timeout`, not `timeout`."""

        class Recorder:
            """Stands in for both phases, noting the timeout each was handed."""

            def __init__(self, element):
                self.element = element
                self.handed = []

            def expect_element(self, **kwargs):
                self.handed.append(("expect_element", kwargs.get("timeout")))
                return self.element

            def wait_until(self, predicate, timeout=None):
                self.handed.append(("wait_until", timeout))
                return False

        for method, kwargs in self.CALLS:
            with self.subTest(method=method):
                gui = session()
                found = FakeElement(Role.PUSH_BUTTON, "Save", visible=False)
                found.checked = False
                found.text = "actual"
                found.value = 1.0
                recorder = Recorder(found)
                with (
                    mock.patch.object(
                        pyguitest.Session,
                        "expect_element",
                        side_effect=recorder.expect_element,
                    ),
                    mock.patch.object(
                        pyguitest.Session,
                        "wait_until",
                        side_effect=recorder.wait_until,
                    ),
                    self.assertRaises(AssertionError),
                ):
                    getattr(gui, method)(timeout=7, **kwargs)
                self.assertEqual(
                    recorder.handed,
                    [("expect_element", 7), ("wait_until", 7)],
                    method,
                )

    def test_a_missing_element_fails_differently_from_a_wrong_state(self):
        """Phase 1 raises ElementNotFound; only phase 2 asserts.

        The distinction a suite acts on: "there is no such control" is a
        locator or a bridge problem, where "the control never reached that
        state" is the application's.
        """
        for method, kwargs in self.CALLS:
            with self.subTest(method=method):
                gui = session()
                with self.assertRaises(ElementNotFound):
                    getattr(gui, method)(
                        timeout=0.05,
                        **{**kwargs, "name": "NoSuchElementAnywhere"},
                    )

    def test_expect_checked_on_a_state_free_control_reports_the_state_unknown(self):
        """The documented trap, pinned so the wording stays honest.

        `Element.checked` is None where the toolkit publishes no such state,
        which equals neither True nor False -- so the wait runs to its
        deadline either way. The message now says the state is *unknown*
        rather than calling None "unchecked" because None is falsey: that
        collapse read as a real state, and for checked=False produced the
        self-contradictory "expected X to be unchecked, but it is
        unchecked". `Element.checkable` is still the programmatic read that
        tells the two apart.
        """
        gui = session()
        gui.element(name="Remember me").checked = None
        for wanted, word in ((True, "checked"), (False, "unchecked")):
            with self.assertRaisesRegex(
                AssertionError,
                f"expected 'Remember me' to be {word}, "
                "but it is in an unknown checked state",
            ):
                gui.expect_checked(name="Remember me", checked=wanted, timeout=0.05)

    def test_a_role_only_expectation_names_the_role_not_none(self):
        # A role-only lookup gives no name to interpolate; the failure
        # message used to read "expected None to be checked".
        gui = session()
        with self.assertRaisesRegex(
            AssertionError,
            "expected the 'check box' element to be checked",
        ):
            gui.expect_checked(role=Role.CHECK_BOX, checked=True, timeout=0.05)


class TestWaitUntilGone(unittest.TestCase):
    def test_returns_true_immediately_if_already_absent(self):
        gui = session()
        self.assertTrue(
            gui.wait_until_gone(name="NoSuchElement", timeout=1, interval=0.01)
        )

    def test_returns_false_on_timeout_while_still_present(self):
        gui = session()
        self.assertFalse(
            gui.wait_until_gone(
                role=Role.PUSH_BUTTON, name="OK", timeout=0.05, interval=0.01
            )
        )

    def test_polls_until_the_element_actually_disappears(self):
        gui = session()
        calls = []

        def flaky_find_elements(role=None, name=None, within=None):
            calls.append(None)
            elements = gui.backend.elements
            if len(calls) >= 3:
                elements = [e for e in elements if e.name != "OK"]
            return [
                e
                for e in elements
                if (role is None or e.role == role) and (name is None or e.name == name)
            ]

        gui.backend.find_elements = flaky_find_elements
        self.assertTrue(
            gui.wait_until_gone(
                role=Role.PUSH_BUTTON, name="OK", timeout=2, interval=0.01
            )
        )
        self.assertGreaterEqual(len(calls), 3)

    def test_a_still_present_but_invisible_match_counts_as_gone(self):
        # Measured live, GTK4 under X11: closing a popover with Escape and
        # asking immediately found the menu's own node still answering to
        # role="menu", `showing` False, for long enough that a 2-second
        # wait_until_gone(role="menu") had something to find on its first
        # several polls. A caller watching a toast or a spinner disappear
        # means "is it gone from my screen", not "has the toolkit finished
        # tearing down every trace of its accessible node" -- the fixture's
        # own "Save" button is already built invisible-but-present for
        # exactly this case (see FakeBackend.elements above).
        gui = session()
        self.assertTrue(
            gui.wait_until_gone(
                role=Role.PUSH_BUTTON, name="Save", timeout=1, interval=0.01
            )
        )

    def test_a_visible_match_is_not_mistaken_for_gone(self):
        # The other direction, so the fix above is not simply "always
        # return True": a genuinely visible, present match must still make
        # this time out.
        gui = session()
        self.assertFalse(
            gui.wait_until_gone(
                role=Role.PUSH_BUTTON, name="OK", timeout=0.05, interval=0.01
            )
        )

    def test_a_dead_node_that_cannot_answer_visible_also_counts_as_gone(self):
        # A node that raises merely being asked whether it is visible is
        # not one a caller is waiting to see disappear -- treating that
        # read failing as "gone" rather than letting it raise out of a
        # polling loop matches how similar stale-node reads degrade
        # everywhere else in this package. A standalone object rather than
        # a FakeElement subclass/monkeypatch, so nothing here can leak a
        # class-level change into any other test.
        class _StaleNode:
            role = Role.PUSH_BUTTON
            name = "Transient"
            enabled = True
            description = ""

            @property
            def visible(self):
                raise RuntimeError("node is dead")

        gui = session()
        stale = _StaleNode()
        gui.backend.elements.append(stale)
        self.addCleanup(gui.backend.elements.remove, stale)
        self.assertTrue(
            gui.wait_until_gone(
                role=Role.PUSH_BUTTON, name="Transient", timeout=1, interval=0.01
            )
        )


class FakeImageBackend(GUIBackend):
    name = "fake-image"

    def __init__(
        self,
        match=None,
        geometry_result=(10, 20, 100, 50),
        image_size=None,
        desktop=None,
    ):
        self.captured_paths = []
        self.capture_calls = []
        self.geometry_calls = []
        self.locate_calls = []
        self._match = match
        self._geometry_result = geometry_result
        # A real PNG of this size is written where one is asked for, so the
        # scale locate_image reads off the image has something to read.
        self._image_size = image_size
        self._desktop = desktop

    def desktop_region(self):
        return self._desktop

    @property
    def capabilities(self):
        return CapabilitySet(
            {
                Capability.SCREEN_CAPTURE,
                Capability.SCREEN_INFO,
                Capability.WINDOW_GEOMETRY,
                Capability.IMAGE_LOCATE,
            }
        )

    def capture(self, window=None, path=None, region=None):
        if path is None:
            descriptor, path = tempfile.mkstemp(suffix=".png")
            os.close(descriptor)
        else:
            open(path, "wb").close()
        if self._image_size is not None:
            width, height = self._image_size
            _png.write_rgb(path, width, height, [bytes(width * 3)] * height)
        self.captured_paths.append(path)
        self.capture_calls.append({"window": window, "region": region})
        return path

    def geometry(self, window):
        self.geometry_calls.append(window)
        return self._geometry_result

    def locate(self, haystack, template, region=None, **kwargs):
        self.locate_calls.append((haystack, template, region))
        return self._match


class TestWaitForFile(unittest.TestCase):
    def test_returns_true_immediately_when_the_file_already_exists(self):
        descriptor, path = tempfile.mkstemp()
        os.close(descriptor)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        self.assertTrue(session().wait_for_file(path, timeout=1, interval=0.01))

    def test_returns_false_on_timeout_when_it_never_appears(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: os.rmdir(directory))
        path = os.path.join(directory, "never-written")
        self.assertFalse(session().wait_for_file(path, timeout=0.05, interval=0.01))


POSIX_PROCESS_TABLE = unittest.skipIf(
    sys.platform == "win32",
    "/proc and `ps` are the POSIX routes to the process table; Windows reaches "
    "it through CreateToolhelp32Snapshot and never runs this code",
)
"""Skips a test that pins the /proc or `ps` implementation specifically.

Not a blanket Windows skip: `_process_cpu_seconds` and `_process_table` both
have a Windows branch that is tested beside these, and those run everywhere.
What is skipped is the POSIX *route*, which on Windows is unreachable rather
than broken.
"""

PROC_PROCESS_TABLE = unittest.skipUnless(
    pyguitest._have_proc(),
    "these two read /proc directly, and a Mac has no /proc while a FreeBSD box "
    "without linprocfs cannot read the one it has. Both reach the process table "
    "through `ps` instead, which TestProcessTableFallsBackToPs covers -- so what "
    "is skipped here is a route, not a behaviour",
)
"""Skips a test that pins the /proc *implementation* rather than the behaviour.

Narrower than `POSIX_PROCESS_TABLE` on purpose, because "POSIX" is not the
condition these two need. `_process_table` reaches `_proc_pids` and
`_process_cmdline` only when `_have_proc()` is true, so on macOS neither helper
is ever called by a caller -- and a test that called them anyway failed there
with `FileNotFoundError: '/proc'` on the first run the suite ever had on a Mac,
which is exactly the sort of over-broad guard this exists to stop.
"""


class TestElementWaitsTakeElementsFilters(unittest.TestCase):
    """What elements() can be asked, its waiting forms can too."""

    def test_each_filter_reaches_the_search(self):
        filters = {
            "enabled": True,
            "description": "the one",
            "predicate": lambda e: True,
        }
        gui = session()
        for name in ("wait_for_element", "expect_element", "wait_until_gone"):
            given = dict(filters)
            if name != "wait_until_gone":
                given["visible"] = True
            found = [] if name == "wait_until_gone" else [mock.sentinel.element]
            with (
                self.subTest(call=name),
                mock.patch.object(gui, "elements", return_value=found) as elements,
            ):
                getattr(gui, name)(role="push button", timeout=0, **given)
                asked = elements.call_args.kwargs
                self.assertEqual({key: asked[key] for key in given}, given)

    def test_expect_window_takes_an_interval(self):
        gui = session()
        with mock.patch.object(gui, "wait_for_window") as wait:
            gui.expect_window("Editor", timeout=1, interval=0.05)
        self.assertEqual(wait.call_args.kwargs["interval"], 0.05)


class TestWaitForProcess(unittest.TestCase):
    def test_this_process_and_its_ancestors_never_match(self):
        # `python test_editor.py` has "editor" in its own command line, and
        # answered with its own pid before the editor had started.
        gui = session()
        with mock.patch(
            "pyguitest._process_table",
            return_value={
                os.getpid(): "python test_zzeditor.py",
                os.getppid(): "sh -c run zzeditor",
                99999999: "/usr/bin/zzeditor",
            },
        ):
            self.assertEqual(gui.wait_for_process("zzeditor", timeout=0), 99999999)

    @unittest.skipIf(sys.platform == "win32", "Windows keeps only the parent's pid")
    def test_the_lineage_reaches_past_the_parent(self):
        script = "import pyguitest as p; print(sorted(p._own_lineage()))"
        # Quoted so that the shell stays: `exit` keeps it from exec-ing python.
        found = subprocess.run(
            ["sh", "-c", f'"{sys.executable}" -c "{script}"; exit 0'],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        ).stdout
        self.assertIn(os.getpid(), ast.literal_eval(found))

    @unittest.skipIf(
        sys.platform == "win32",
        "matches against a token in the command line, which Windows does not "
        "expose: Toolhelp reports the executable filename only, and "
        "wait_for_process documents that cut",
    )
    def test_finds_a_running_process_by_cmdline(self):
        # Three things here are deliberate, and this test taught each the
        # hard way -- it failed with "31880 != 32032", having matched
        # somebody else's process, and it later found nothing at all:
        #
        #   * The pattern is unique to this run. Searching for "sleep"
        #     searches the whole process table for a word that any machine
        #     has several of at any moment, so it found a `sleep` belonging
        #     to an unrelated shell loop and reported its pid.
        #   * The process outlives the search rather than racing it. The
        #     original slept for 0.3s and allowed 1s to be found in, which
        #     is a bet that the machine schedules both promptly.
        #   * The token sits at the *end* of a command line longer than the
        #     width `ps` decides to print, and that is what caught `ps`
        #     truncating `args`: the token was the part cut off, so a
        #     process that was running matched nothing. Do not shorten this
        #     line to make it fit. The width is pinned in
        #     test_the_real_ps_call_finds_a_long_command_line, which runs
        #     the real `ps` rather than trusting whatever window this one
        #     happens to run in.
        # Python rather than `sh -c "sleep 30 # token"`: a shell given a
        # single command execs it, which replaces argv and takes the token
        # with it, leaving nothing to search for.
        gui = session()
        token = f"pyguitest-waitfor-{uuid.uuid4().hex[:8]}"
        code = f"import time; time.sleep(30)  # {token}"
        with gui.start_app([sys.executable, "-c", code]) as app:
            pid = gui.wait_for_process(token, timeout=10, interval=0.01)
            self.assertEqual(pid, app.pid)

    def test_returns_none_on_timeout_when_nothing_matches(self):
        gui = session()
        self.assertIsNone(
            gui.wait_for_process("no-such-process-xyz", timeout=0.05, interval=0.01)
        )

    def test_a_plain_string_matches_itself_literally(self):
        # The docstring promises find_window-style matching, so a plain
        # string goes through _title_pattern's re.escape. Compiled raw,
        # "notepad++" raised re.error('multiple repeat') instead of
        # waiting, and "run (dev).sh" read `(dev)` as a capture group --
        # matching a command line that does not exist and timing out on
        # the one that does.
        gui = session()
        table = {41: "/usr/bin/notepad++ --profile", 42: "bash run (dev).sh now"}
        with mock.patch("pyguitest._process_table", return_value=table):
            self.assertEqual(
                gui.wait_for_process("notepad++", timeout=0.05, interval=0.01), 41
            )
            self.assertEqual(
                gui.wait_for_process("run (dev).sh", timeout=0.05, interval=0.01), 42
            )
            # `(dev)` must not match as a regex group would ("run dev.sh").
            self.assertIsNone(
                gui.wait_for_process("run dev.sh", timeout=0.05, interval=0.01)
            )

    def test_a_compiled_pattern_keeps_real_regex_power(self):
        gui = session()
        table = {7: "bash run-dev.sh now"}
        with mock.patch("pyguitest._process_table", return_value=table):
            self.assertEqual(
                gui.wait_for_process(
                    re.compile(r"run-\w+\.sh"), timeout=0.05, interval=0.01
                ),
                7,
            )


class TestWaitForIdle(unittest.TestCase):
    """Driven entirely against a mocked _process_cpu_seconds.

    Real CPU load would make this slow and flaky, and the streak/threshold
    logic does not need a real process to exercise it.
    """

    def test_a_pid_that_has_already_exited_is_immediately_idle(self):
        with mock.patch("pyguitest._process_cpu_seconds", return_value=None):
            self.assertTrue(session().wait_for_idle(99999, timeout=1))

    def test_becomes_idle_once_consecutive_samples_show_no_cpu_growth(self):
        # Two big jumps (busy), then three readings essentially unchanged
        # (idle) -- idle only once the streak of `samples` (default 3)
        # flat readings is reached.
        readings = [
            (seconds, 0.01)
            for seconds in (0.0, 5.0, 10.0, 10.000001, 10.000002, 10.000003)
        ]
        with mock.patch("pyguitest._process_cpu_seconds", side_effect=readings):
            self.assertTrue(
                session().wait_for_idle(1234, timeout=5, interval=0.01, samples=3)
            )

    def test_times_out_while_still_busy(self):
        # Reporting wall-clock time as "CPU seconds consumed" simulates a
        # process pinned at ~100% CPU -- always well over the 1% threshold.
        with mock.patch(
            "pyguitest._process_cpu_seconds",
            side_effect=lambda pid: (time.monotonic(), 0.01),
        ):
            self.assertFalse(session().wait_for_idle(1234, timeout=0.05, interval=0.01))

    def test_the_timeout_is_not_overshot_by_a_sleeping_interval(self):
        # The same defect `_poll_until`'s docstring records fixing: a full
        # interval slept on the last pass overshot the documented bound by
        # up to one interval -- timeout=0.05 against interval=1.0 returned
        # after ~1s, a twentyfold overrun. No room for one full sampling
        # window means False now; a truncated window is no use, since the
        # delta divides by `interval` and would under-read a busy process
        # as idle.
        with mock.patch(
            "pyguitest._process_cpu_seconds",
            side_effect=lambda pid: (time.monotonic(), 0.01),
        ):
            # Built outside the timed window: session() runs real
            # environment detection, which on a bare Wayland session can
            # ask the bus with a multi-second timeout of its own -- time
            # only the call under test.
            gui = session()
            started = time.monotonic()
            self.assertFalse(gui.wait_for_idle(1234, timeout=0.05, interval=1.0))
            self.assertLess(time.monotonic() - started, 0.5)


class TestIdleIsHonestAboutWhatItCanMeasure(unittest.TestCase):
    """The defect this was written for, and the one it must not reintroduce.

    wait_for_idle used to read "cannot tell" as "idle", so a process pinned
    at 100% on a machine with an unreadable /proc was reported idle -- a
    test that should have failed passing instead. It is the only place in
    the package that failed dishonestly, and not FreeBSD-only: a container
    with hidepid=2 hits the same guard on Linux.
    """

    def test_an_unreadable_cpu_time_raises_rather_than_reporting_idle(self):
        with mock.patch(
            "pyguitest._process_cpu_seconds",
            side_effect=pyguitest.PyGUITestError("cannot read CPU time"),
        ):
            with self.assertRaises(pyguitest.PyGUITestError):
                session().wait_for_idle(1234, timeout=1)

    def test_a_clock_coarser_than_the_interval_raises(self):
        # `ps` on procps reports whole seconds. Sampled 0.2s apart, a process
        # using a whole core accumulates 0.2s of CPU and the clock cannot
        # show it -- so everything reads idle, which is the original defect
        # one layer down.
        with mock.patch("pyguitest._process_cpu_seconds", return_value=(3.0, 1.0)):
            with self.assertRaises(pyguitest.PyGUITestError) as caught:
                session().wait_for_idle(1234, timeout=1)
        message = str(caught.exception)
        self.assertIn("nearest 1s", message)
        self.assertIn("at least 1s", message)  # what would actually work

    def test_the_ordinary_proc_configuration_is_not_refused(self):
        # Regression guard: an earlier version of the check compared the
        # resolution against cpu_threshold * interval, which refused /proc's
        # own 0.01s tick at the shipped defaults -- breaking plain Linux.
        readings = [(10.0, 0.01)] * 6
        with (
            mock.patch("pyguitest._process_cpu_seconds", side_effect=readings),
            mock.patch("pyguitest.time.sleep"),
        ):
            self.assertTrue(session().wait_for_idle(1234, timeout=5))

    def test_a_coarse_resolution_is_fine_when_the_question_is_coarse_too(self):
        # Same 1s resolution, but asking about 50% of a core over 5s, which
        # it can genuinely answer.
        readings = [(10.0, 1.0)] * 4
        with (
            mock.patch("pyguitest._process_cpu_seconds", side_effect=readings),
            mock.patch("pyguitest.time.sleep"),  # the logic, not the waiting
        ):
            self.assertTrue(
                session().wait_for_idle(
                    1234, timeout=60, interval=5.0, samples=2, cpu_threshold=0.5
                )
            )


class TestCpuTimeParsing(unittest.TestCase):
    """Both `ps` formats, with the resolution derived rather than assumed."""

    def test_procps_whole_seconds(self):
        self.assertEqual(pyguitest._parse_cpu_time("00:00:02"), (2.0, 1.0))
        self.assertEqual(pyguitest._parse_cpu_time("01:02:03"), (3723.0, 1.0))

    def test_freebsd_centiseconds(self):
        seconds, resolution = pyguitest._parse_cpu_time("0:00.03")
        self.assertAlmostEqual(seconds, 0.03)
        self.assertAlmostEqual(resolution, 0.01)

    def test_days_are_carried(self):
        seconds, _ = pyguitest._parse_cpu_time("2-03:00:00")
        self.assertEqual(seconds, 2 * 86400 + 3 * 3600)


def _ps_result(stdout, returncode=0):
    """Build a subprocess result standing in for a real `ps` run."""
    return subprocess.CompletedProcess(["ps"], returncode, stdout, "")


class _RecordingButtons(GUIBackend):
    """A backend that records only the button events sent to it."""

    name = "buttons"

    def __init__(self):
        self.events = []

    @property
    def capabilities(self):
        return CapabilitySet({Capability.POINTER_BUTTON})

    def press_button(self, button):
        self.events.append(("press", button))

    def release_button(self, button):
        self.events.append(("release", button))


class TestDoubleClick(unittest.TestCase):
    """double_click sends four button events with no pause between them."""

    def _session(self, event_delay=0.0):
        backend = _RecordingButtons()
        gui = pyguitest.Session(backend, pyguitest.detect(), event_delay=event_delay)
        return gui, backend

    def test_it_sends_press_and_release_twice(self):
        gui, backend = self._session()
        gui.double_click()
        self.assertEqual(
            backend.events,
            [("press", 1), ("release", 1), ("press", 1), ("release", 1)],
        )

    def test_it_passes_the_button_through(self):
        gui, backend = self._session()
        gui.double_click(button=3)
        self.assertEqual([button for _, button in backend.events], [3, 3, 3, 3])

    def test_event_delay_does_not_separate_the_two_clicks(self):
        # Calling click() twice would pause four times, leaving 2 x
        # event_delay between the presses -- 400ms at the common 0.2s
        # setting, which is exactly the GTK/Qt double-click threshold. One
        # pause, and it comes after the pair.
        gui, _ = self._session(event_delay=0.05)
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.double_click()
        self.assertEqual(slept.call_count, 1)


class _RecordingPointerAndExtents(_RecordingButtons):
    """_RecordingButtons plus extents() and move_mouse(), for double_click_element."""

    def __init__(self, extents_by_name):
        super().__init__()
        self._extents_by_name = extents_by_name
        self.moved_to = []

    @property
    def capabilities(self):
        return CapabilitySet(
            set(_RecordingButtons.capabilities.fget(self))
            | {Capability.ELEMENT_GEOMETRY, Capability.POINTER_MOVE}
        )

    def extents(self, element):
        return self._extents_by_name.get(element.name)

    def move_mouse(self, x, y, screen=0):
        self.moved_to.append((x, y))


class _NoActionBackend(FakeBackend):
    """FakeBackend without Capability.ELEMENT_ACTION.

    Walking a tree needs ELEMENT_TREE always and ELEMENT_ACTION only where
    a branch has to be opened, so this is the backend a fully-open tree is
    walked on and a collapsed one is refused on.
    """

    name = "fake-no-actions"

    @property
    def capabilities(self):
        return CapabilitySet({Capability.ELEMENT_TREE, Capability.WINDOW_LIST})


def _flat_tree(*rows):
    """A GTK-shaped tree: one container, every row a direct child of it.

    Expanding a row puts what it reveals *beside* it rather than under it,
    so a row here is not a container of anything -- see
    `FakeElement.expand()`. Returns the container.
    """
    tree = FakeElement(Role.TREE, "Folders")
    tree.add(*rows)
    return tree


def _no_action_session():
    return pyguitest.Session(_NoActionBackend(), pyguitest.detect())


class TestTreeItems(unittest.TestCase):
    """`Session.tree_items()`: every row, including the ones it opens itself.

    Both shapes a toolkit publishes have to work, and only one of them was
    modelled here at first: UI Automation nests a branch's revealed rows
    under the branch (the `children=` fixtures), while GTK publishes them
    as new siblings of the branch (`reveals=`, `_flat_tree`). A walk that
    recursed into `child.children` alone passed every nested test here and
    found nothing it had opened on a live GTK tree, which is exactly how
    the bug was shipped; the live measurement is in the method's docstring.
    """

    def test_walks_already_visible_descendants(self):
        root = FakeElement(
            Role.TREE,
            "Root",
            children=[
                FakeElement(Role.TREE_ITEM, "A"),
                FakeElement(Role.TREE_ITEM, "B"),
            ],
        )
        gui = session()
        found = gui.tree_items(root, role=Role.TREE_ITEM)
        self.assertEqual([e.name for e in found], ["A", "B"])

    def test_expands_a_collapsed_branch_to_reach_its_children(self):
        branch = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=False,
            children=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        root = FakeElement(Role.TREE, "Root", children=[branch])
        gui = session()
        found = gui.tree_items(root, role=Role.TREE_ITEM)
        self.assertEqual([e.name for e in found], ["Documents", "Reports"])
        self.assertEqual(branch.expand_calls, 1)

    def test_an_already_expanded_branch_is_not_expanded_again(self):
        branch = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=True,
            children=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        gui = session()
        gui.tree_items(FakeElement(Role.TREE, "Root", children=[branch]))
        self.assertEqual(branch.expand_calls, 0)

    def test_role_filters_the_result_not_the_walk(self):
        # A container that does not itself match role= is still descended
        # into and expanded -- the filter is only on what gets returned.
        wrapper = FakeElement(
            Role.PANEL,
            "Wrapper",
            expandable=True,
            expanded=False,
            children=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        root = FakeElement(Role.TREE, "Root", children=[wrapper])
        gui = session()
        found = gui.tree_items(root, role=Role.TREE_ITEM)
        self.assertEqual([e.name for e in found], ["Reports"])
        self.assertEqual(wrapper.expand_calls, 1)

    def test_role_none_returns_every_descendant(self):
        branch = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            children=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        root = FakeElement(Role.TREE, "Root", children=[branch])
        gui = session()
        found = gui.tree_items(root)
        self.assertEqual([e.name for e in found], ["Documents", "Reports"])

    def test_max_depth_bounds_a_malformed_cyclic_tree(self):
        cyclic = FakeElement(Role.TREE_ITEM, "Loop")
        cyclic.children = [cyclic]  # points at itself -- a real tree never does
        gui = session()
        found = gui.tree_items(cyclic, role=Role.TREE_ITEM, max_depth=0)
        self.assertEqual(len(found), 1)

    # -- the flat shape: rows revealed beside their branch -----------------

    def test_a_branch_whose_rows_appear_beside_it_is_still_walked(self):
        # The live GTK shape, and the regression this method shipped with:
        # Documents never gains children at all, so a walk trusting
        # `child.children` after expanding reported nothing it had opened.
        documents = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=False,
            reveals=[
                FakeElement(Role.TREE_ITEM, "Reports"),
                FakeElement(Role.TREE_ITEM, "Notes"),
            ],
        )
        tree = _flat_tree(documents, FakeElement(Role.TREE_ITEM, "Trash"))
        gui = session()
        found = gui.tree_items(tree, role=Role.TREE_ITEM)
        self.assertEqual(
            [e.name for e in found], ["Documents", "Reports", "Notes", "Trash"]
        )
        self.assertEqual(documents.expand_calls, 1)

    def test_a_row_revealed_by_an_expansion_is_itself_walked(self):
        # Reports is not in the container's child list when the walk starts:
        # it arrives when Documents opens, and is collapsed itself -- so the
        # walk has to keep reading the container as it grows rather than
        # walking the one snapshot it began with.
        reports = FakeElement(
            Role.TREE_ITEM,
            "Reports",
            expandable=True,
            expanded=False,
            reveals=[
                FakeElement(Role.TREE_ITEM, "Q1"),
                FakeElement(Role.TREE_ITEM, "Q2"),
            ],
        )
        documents = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=False,
            reveals=[reports, FakeElement(Role.TREE_ITEM, "Notes")],
        )
        tree = _flat_tree(documents, FakeElement(Role.TREE_ITEM, "Trash"))
        gui = session()
        found = gui.tree_items(tree, role=Role.TREE_ITEM)
        self.assertEqual(
            [e.name for e in found],
            ["Documents", "Reports", "Q1", "Q2", "Notes", "Trash"],
        )
        self.assertEqual(reports.expand_calls, 1)

    def test_a_collapsed_row_passed_as_the_root_reveals_nothing(self):
        # The documented limit rather than an accident: on a flattening
        # toolkit a row's rows are beside it, so a row has nothing under it
        # to walk and is not opened on the caller's behalf either -- the
        # tree is what goes in. Pinned because passing the row is the
        # mistake the live measurement this test comes from was making.
        documents = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=False,
            reveals=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        _flat_tree(documents)
        gui = session()
        self.assertEqual(gui.tree_items(documents, role=Role.TREE_ITEM), [])
        self.assertEqual(documents.expand_calls, 0)

    def test_a_tree_with_nothing_collapsed_is_read_once(self):
        tree = _flat_tree(
            FakeElement(Role.TREE_ITEM, "A"), FakeElement(Role.TREE_ITEM, "B")
        )
        gui = session()
        gui.tree_items(tree)
        self.assertEqual(tree.children_reads, 1)

    def test_each_expansion_costs_one_extra_read_of_the_container(self):
        # One re-read per expansion, never one per child: a live `children`
        # read is a round trip on both backends, and paying it per child is
        # how a walk over a large tree stops being usable.
        documents = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=False,
            reveals=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        tree = _flat_tree(documents)
        gui = session()
        gui.tree_items(tree)
        self.assertEqual(tree.children_reads, 2)

    # -- what it asks of the backend ---------------------------------------

    def test_a_fully_open_tree_needs_no_element_action(self):
        # ELEMENT_ACTION is asked for at the first expansion rather than on
        # the way in, so a tree with nothing left collapsed walks on a
        # backend that cannot act at all.
        root = FakeElement(
            Role.TREE, "Root", children=[FakeElement(Role.TREE_ITEM, "A")]
        )
        gui = _no_action_session()
        found = gui.tree_items(root, role=Role.TREE_ITEM)
        self.assertEqual([e.name for e in found], ["A"])

    def test_opening_a_branch_is_refused_without_element_action(self):
        branch = FakeElement(
            Role.TREE_ITEM,
            "Documents",
            expandable=True,
            expanded=False,
            children=[FakeElement(Role.TREE_ITEM, "Reports")],
        )
        gui = _no_action_session()
        with self.assertRaises(CapabilityUnsupported) as caught:
            gui.tree_items(FakeElement(Role.TREE, "Root", children=[branch]))
        self.assertIn("ELEMENT_ACTION", str(caught.exception))
        self.assertEqual(branch.expand_calls, 0)


class TestRowValues(unittest.TestCase):
    def test_reads_each_childs_name_as_the_cell_value(self):
        row = FakeElement(
            Role.LIST_ITEM,
            ".exe",
            children=[
                FakeElement(Role.TEXT, ".exe"),
                FakeElement(Role.TEXT, "Application"),
                FakeElement(Role.TEXT, "17.00 GiB"),
            ],
        )
        gui = session()
        self.assertEqual(gui.row_values(row), (".exe", "Application", "17.00 GiB"))

    def test_a_row_with_no_children_is_an_empty_tuple(self):
        gui = session()
        self.assertEqual(gui.row_values(FakeElement(Role.LIST_ITEM, "Empty")), ())

    def test_an_unnamed_cell_reads_as_empty_string_not_none(self):
        row = FakeElement(Role.LIST_ITEM, "Row", children=[FakeElement(Role.TEXT, "")])
        gui = session()
        self.assertEqual(gui.row_values(row), ("",))


class TestDoubleClickElement(unittest.TestCase):
    def test_moves_to_the_elements_center_and_double_clicks(self):
        element = FakeElement(Role.PUSH_BUTTON, "OK")
        backend = _RecordingPointerAndExtents({"OK": (10, 20, 30, 40)})
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.double_click_element(element)
        self.assertEqual(backend.moved_to, [(10 + 15, 20 + 20)])
        self.assertEqual(
            backend.events,
            [("press", 1), ("release", 1), ("press", 1), ("release", 1)],
        )

    def test_raises_without_extents(self):
        element = FakeElement(Role.PUSH_BUTTON, "Ghost")
        backend = _RecordingPointerAndExtents({})
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(PyGUITestError):
            gui.double_click_element(element)


class TestClickElement(unittest.TestCase):
    """`element.click()` where the accessible ladder finds nothing ends here.

    The gesture itself lives in Session.click_element -- the element is still
    the locator, its rectangle read fresh -- so what is pinned here is the
    pointer half: the centre of the element, one press/release pair, and the
    same "no rectangle" refusal double_click_element gives.
    """

    def test_moves_to_the_elements_center_and_clicks_once(self):
        element = FakeElement(Role.PUSH_BUTTON, "OK")
        backend = _RecordingPointerAndExtents({"OK": (10, 20, 30, 40)})
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.click_element(element)
        self.assertEqual(backend.moved_to, [(10 + 15, 20 + 20)])
        self.assertEqual(backend.events, [("press", 1), ("release", 1)])

    def test_the_button_argument_reaches_the_pointer(self):
        element = FakeElement(Role.PUSH_BUTTON, "OK")
        backend = _RecordingPointerAndExtents({"OK": (0, 0, 10, 10)})
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.click_element(element, button=3)
        self.assertEqual(backend.events, [("press", 3), ("release", 3)])

    def test_raises_without_extents(self):
        element = FakeElement(Role.PUSH_BUTTON, "Ghost")
        backend = _RecordingPointerAndExtents({})
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(PyGUITestError):
            gui.click_element(element)
        self.assertEqual(backend.events, [])


class TestElementAt(unittest.TestCase):
    """`Session.element_at` and the `pid` keyword added in 0.26.1.

    `Session(backend=...)` is public, so a backend written against the older
    two-argument `element_at(x, y)` is a real caller. An unscoped lookup has to
    keep working on it; only a scoped one may forward the keyword.
    """

    class _TwoArgumentBackend(FakeBackend):
        name = "fake-two-argument-element-at"

        def __init__(self):
            super().__init__()
            self.calls = []

        def element_at(self, x, y):  # the pre-0.26.1 signature, deliberately
            self.calls.append((x, y))
            return self.elements[0]

    class _ScopedBackend(FakeBackend):
        name = "fake-scoped-element-at"

        def __init__(self):
            super().__init__()
            self.calls = []

        def element_at(self, x, y, *, pid=None):
            self.calls.append((x, y, pid))

    def test_an_unscoped_lookup_does_not_pass_the_keyword(self):
        backend = self._TwoArgumentBackend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        found = gui.element_at(10, 20)
        self.assertEqual(backend.calls, [(10, 20)])
        self.assertIs(found, backend.elements[0])
        self.assertIs(found._session, gui, "the element is bound to the session")

    def test_a_scoped_lookup_forwards_the_pid(self):
        backend = self._ScopedBackend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertIsNone(gui.element_at(10, 20, pid=4242))
        self.assertEqual(backend.calls, [(10, 20, 4242)])

    def test_a_scoped_lookup_on_a_two_argument_backend_is_a_type_error(self):
        """The failure is loud and the caller's, not a silently unscoped answer."""
        backend = self._TwoArgumentBackend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(TypeError):
            gui.element_at(10, 20, pid=4242)


class TestPointerReaches(unittest.TestCase):
    """`pointer_reaches`: would a click at the element's centre hit it.

    The hit in each of these is what a real desktop answered: a cell for a
    table, the status bar for a control scrolled below it, a taskbar button
    carrying another name, or nothing past the edge of the screen.
    """

    class _Backend(FakeBackend):
        name = "fake-hit-test"

        def __init__(self, hit, rects):
            super().__init__()
            self._hit = hit
            self._rects = rects
            self.asked = []

        def extents(self, element):
            return self._rects.get(id(element))

        def element_at(self, x, y):
            self.asked.append((x, y))
            return self._hit

    def _reaches(self, element, hit, rects):
        self.backend = self._Backend(hit, {id(el): rect for el, rect in rects})
        return pyguitest.Session(self.backend, pyguitest.detect()).pointer_reaches(
            element
        )

    def test_an_element_that_is_itself_the_hit_is_reached(self):
        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        self.assertIs(self._reaches(button, button, [(button, (10, 20, 30, 40))]), True)
        self.assertEqual(self.backend.asked, [(25, 40)], "the centre is what is asked")

    def test_a_hit_inside_the_element_reaches_it(self):
        table = FakeElement(Role.TABLE, "Data Grid", pid=7)
        row = FakeElement(Role.TABLE_ROW, "", parent=table, pid=7)
        cell = FakeElement(Role.TABLE_CELL, "3", parent=row, pid=7)
        self.assertIs(self._reaches(table, cell, [(table, (0, 0, 90, 90))]), True)

    def test_a_second_object_for_the_same_widget_counts(self):
        """One application registered twice on the bus has two per widget."""
        rect = (0, 0, 90, 90)
        entry = FakeElement(Role.ENTRY, "Notes", pid=7)
        twin = FakeElement(Role.ENTRY, "Notes", pid=7)
        self.assertIs(self._reaches(entry, twin, [(entry, rect), (twin, rect)]), True)

    def test_whatever_else_is_drawn_there_does_not_count(self):
        rect = (0, 0, 90, 90)
        wanted = FakeElement(Role.PUSH_BUTTON, "Reset", pid=7)
        for label, hit in (
            ("the status bar", FakeElement(Role.LABEL, "Ready", pid=7)),
            ("the same name in another role", FakeElement(Role.LABEL, "Reset", pid=7)),
            ("another process", FakeElement(Role.PUSH_BUTTON, "Reset", pid=8)),
            ("nothing at all", None),
        ):
            with self.subTest(label):
                pairs = [(wanted, rect)] + ([(hit, rect)] if hit else [])
                self.assertIs(self._reaches(wanted, hit, pairs), False)

    def test_a_namesake_somewhere_else_does_not_count(self):
        wanted = FakeElement(Role.PUSH_BUTTON, "Browse", pid=7)
        other = FakeElement(Role.PUSH_BUTTON, "Browse", pid=7)
        rects = [(wanted, (0, 0, 90, 90)), (other, (40, 40, 90, 90))]
        self.assertIs(self._reaches(wanted, other, rects), False)

    def test_an_element_with_no_rectangle_is_not_reached(self):
        ghost = FakeElement(Role.PUSH_BUTTON, "Ghost")
        self.assertIs(self._reaches(ghost, ghost, []), False)
        self.assertEqual(self.backend.asked, [], "there is no point to ask about")

    def test_a_tree_with_a_cycle_ends(self):
        rect = (0, 0, 90, 90)
        wanted = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        loop = FakeElement(Role.PANEL, "", pid=7)
        loop.parent = loop
        self.assertIs(self._reaches(wanted, loop, [(wanted, rect)]), False)

    def test_a_twin_the_backend_can_tell_apart_is_not_reached(self):
        # Two same-process windows can hold two Save buttons identical in
        # every published field, the covered one keeping its rectangle --
        # UIA retains it. Where the backend reads a native identity
        # (`same_element` answering False), the field comparison is
        # skipped: matching fields are not proof, and the click would land
        # on the foreground twin, a different control.
        class _TellsApart(self._Backend):
            def same_element(self, a, b):
                return a is b

        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        twin = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        rect = (10, 20, 30, 40)
        self.backend = _TellsApart(twin, {id(button): rect, id(twin): rect})
        button._backend = self.backend
        twin._backend = self.backend
        gui = pyguitest.Session(self.backend, pyguitest.detect())
        self.assertIs(gui.pointer_reaches(button), False)
        # Identity also affirms, without a single field read.
        self.assertIs(gui.pointer_reaches(twin), True)

    def test_an_identity_the_backend_cannot_read_keeps_the_field_match(self):
        # AT-SPI's duplicate registration: an application registered twice
        # has two objects for one widget, equal by nothing the backend can
        # read -- `same_element` answers None there, and the field
        # comparison, which exists exactly for that pair, still decides.
        class _CannotSay(self._Backend):
            def same_element(self, a, b):
                return None

        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        double = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        rect = (10, 20, 30, 40)
        self.backend = _CannotSay(double, {id(button): rect, id(double): rect})
        button._backend = self.backend
        gui = pyguitest.Session(self.backend, pyguitest.detect())
        self.assertIs(gui.pointer_reaches(button), True)


class TestPointerReachesOnWayland(unittest.TestCase):
    """A session that answers a coordinate only for a process it is given."""

    class _Backend(FakeBackend):
        name = "fake-scoped-hit-test"

        def __init__(self, hit, window, *, window_at=True):
            super().__init__()
            self._hit = hit
            self._window = window
            self._window_at = window_at
            self.asked = []

        @property
        def capabilities(self):
            extra = {Capability.WINDOW_AT_POINT} if self._window_at else set()
            return CapabilitySet(
                (set(super().capabilities) - {Capability.WINDOW_AT_POINT}) | extra
            )

        def extents(self, element):
            return (0, 0, 90, 90)

        def window_at(self, x, y, screen=0):
            return self._window

        def element_at(self, x, y, *, pid=None):
            self.asked.append(pid)
            if pid is None:
                raise CapabilityUnsupported(Capability.ELEMENT_GEOMETRY, self.name)
            return self._hit if self._hit.pid == pid else None

    def _session(self, *args, **kwargs):
        self.backend = self._Backend(*args, **kwargs)
        return pyguitest.Session(self.backend, pyguitest.detect())

    def test_the_window_on_top_says_whose_elements_to_ask_about(self):
        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        gui = self._session(button, Window("w", None, pid=7))
        self.assertIs(gui.pointer_reaches(button), True)
        self.assertEqual(self.backend.asked, [None, 7])

    def test_another_applications_window_on_top_is_not_reached(self):
        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        gui = self._session(button, Window("w", None, pid=8))
        self.assertIs(gui.pointer_reaches(button), False)

    def test_bare_desktop_is_not_reached(self):
        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        self.assertIs(self._session(button, None).pointer_reaches(button), False)

    def test_a_window_with_no_process_is_asked_about_the_elements_own(self):
        """COSMIC's, which lists a title and an app id and no pid."""
        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        gui = self._session(button, Window("w", None))
        self.assertIs(gui.pointer_reaches(button), True)
        self.assertEqual(self.backend.asked, [None, 7])

    def test_a_desktop_that_cannot_place_it_says_so(self):
        """Neither True nor False is known, so neither is claimed."""
        button = FakeElement(Role.PUSH_BUTTON, "Save", pid=7)
        unowned = FakeElement(Role.PUSH_BUTTON, "Save")
        for element, gui in (
            (button, self._session(button, Window("w", None, pid=7), window_at=False)),
            (unowned, self._session(unowned, Window("w", None))),
        ):
            with self.assertRaises(CapabilityUnsupported):
                gui.pointer_reaches(element)


class TestDragElement(unittest.TestCase):
    """`drag_element`: the element form of `drag`, both ends locators.

    The gesture itself is `drag`'s; what is pinned here is that both
    rectangles are read fresh and turned into centres, the press lands at the
    source centre and the release at the target centre, and a missing
    rectangle on either end refuses before anything is pressed.
    """

    def test_presses_at_the_source_centre_and_releases_at_the_target_centre(self):
        source = FakeElement(Role.TABLE_ROW, "Row 4")
        target = FakeElement(Role.TABLE_ROW, "Row 1")
        backend = _RecordingPointerAndExtents(
            {"Row 4": (10, 20, 30, 40), "Row 1": (10, 200, 30, 40)}
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.drag_element(source, target, duration=0.0, settle=0.0)
        self.assertEqual(backend.moved_to[0], (10 + 15, 20 + 20))  # source centre
        self.assertEqual(backend.moved_to[-1], (10 + 15, 200 + 20))  # target centre
        self.assertEqual(backend.events[0], ("press", 1))
        self.assertEqual(backend.events[-1], ("release", 1))

    def test_the_button_argument_reaches_the_drag(self):
        source = FakeElement(Role.TABLE_ROW, "Row 4")
        target = FakeElement(Role.TABLE_ROW, "Row 1")
        backend = _RecordingPointerAndExtents(
            {"Row 4": (0, 0, 10, 10), "Row 1": (100, 100, 10, 10)}
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.drag_element(source, target, button=3, duration=0.0, settle=0.0)
        self.assertEqual(backend.events[0], ("press", 3))
        self.assertEqual(backend.events[-1], ("release", 3))

    def test_raises_without_source_extents_before_pressing(self):
        source = FakeElement(Role.TABLE_ROW, "Ghost")
        target = FakeElement(Role.TABLE_ROW, "Row 1")
        backend = _RecordingPointerAndExtents({"Row 1": (10, 200, 30, 40)})
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaisesRegex(PyGUITestError, "to drag"):
            gui.drag_element(source, target)
        self.assertEqual(backend.events, [])

    def test_raises_without_target_extents_before_pressing(self):
        # Both rectangles are read before the gesture starts, so a missing
        # target rectangle refuses with nothing pressed -- no stuck button.
        source = FakeElement(Role.TABLE_ROW, "Row 4")
        target = FakeElement(Role.TABLE_ROW, "Ghost")
        backend = _RecordingPointerAndExtents({"Row 4": (10, 20, 30, 40)})
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaisesRegex(PyGUITestError, "to drag onto"):
            gui.drag_element(source, target)
        self.assertEqual(backend.events, [])


class TestElementDoubleClick(unittest.TestCase):
    """`element.double_click()` is double_click_element, reached from the element.

    The gesture itself lives in Session.double_click_element, so what is
    worth pinning here is the two halves of getting to it: that a session
    binds the elements it hands out, and that the method on the element is
    that same call rather than a second implementation of it.
    """

    def test_the_session_binds_every_element_it_hands_out(self):
        gui = session()
        for element in (
            gui.button("OK"),
            gui.element(role=Role.PUSH_BUTTON),
            gui.elements(role=Role.ENTRY)[0],
        ):
            with self.subTest(element=element):
                self.assertIs(element._session, gui)

    def test_a_bound_element_double_clicks_through_its_session(self):
        element = FakeElement(Role.PUSH_BUTTON, "OK")
        backend = _RecordingPointerAndExtents({"OK": (10, 20, 30, 40)})
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui._bind(element)
        element.double_click()
        self.assertEqual(backend.moved_to, [(25, 40)])
        self.assertEqual(
            backend.events,
            [("press", 1), ("release", 1), ("press", 1), ("release", 1)],
        )

    def test_an_element_type_with_no_room_for_a_session_still_works(self):
        # _bind offers the back-reference rather than demanding it, so a
        # backend whose elements cannot carry one does not start raising
        # out of elements() -- only double_click is unavailable there, and
        # that method says so itself.
        gui = session()
        plain = object()
        self.assertIs(gui._bind(plain), plain)


class TestProcessTableFallsBackToPs(unittest.TestCase):
    """FreeBSD has no /proc unless linprocfs is mounted; ps is the way in."""

    @POSIX_PROCESS_TABLE
    def test_it_uses_ps_when_proc_is_unavailable(self):
        with (
            mock.patch("pyguitest._have_proc", return_value=False),
            mock.patch(
                "pyguitest._ps",
                return_value=_ps_result("  1 /sbin/init\n 42 sleep 30\n"),
            ) as ran,
        ):
            table = pyguitest._process_table()
        self.assertEqual(table[42], "sleep 30")
        # Two `-o` flags, not "pid=,args=": FreeBSD's ps reads everything
        # after `=` as the header for the last keyword, collapsing that to
        # one pid column with empty command lines. The `-ww` lifts ps's
        # default width cap, without which a long command line comes back
        # cut short -- see test_the_real_ps_call_finds_a_long_command_line.
        self.assertEqual(ran.call_args.args, ("axo", "pid=", "-o", "args=", "-ww"))

    @POSIX_PROCESS_TABLE
    def test_the_real_ps_call_finds_a_long_command_line(self):
        # The one test here that runs the actual `ps`. Everything else in
        # this class mocks it, so nothing else would notice procps refusing
        # `-ww`, a width cap coming back, or the line parse losing its last
        # argument. Patching `_have_proc` rather than `_ps` is deliberate:
        # /proc exists on CI, so without that patch this route is never
        # entered there and the flags above are only ever checked for
        # spelling.
        #
        # `COLUMNS` is pinned because ps's cap follows the terminal rather
        # than the call -- the same command came back cut at 74 characters
        # under COLUMNS=80 here, and 96 whole with `-ww`, so leaving the
        # width to the ambient window would let a dropped `-ww` pass on a
        # wide one. The token sits at the end of a line that outruns that
        # width, which is the part a cap cuts off. A fresh `ps` per attempt,
        # not one, so an early call cannot land in the window before the
        # child's argv is its own. Nothing is caught: `ps` being present and
        # rejecting the arguments raises PyGUITestError, and a test that
        # skipped on that would turn the defect it is looking for green.
        #
        # Guarded like the class's other two, and this is the test where the
        # guard earns its keep: `_process_table` answers from Toolhelp before
        # it ever reaches `_ps`, so on Windows this drove the Windows branch
        # rather than the one it names -- and the `which("ps")` below did not
        # skip it, because Git for Windows puts an MSYS `ps.exe` on the
        # runner's PATH for `which` to find. The first `windows-latest` run
        # got `'python.exe'` back for a child started as
        # `python -c "...  # <token>"`: Toolhelp's `szExeFile`, which is the
        # narrower answer that branch documents, not a defect in the flags
        # this test exists to pin.
        if shutil.which("ps") is None:
            self.skipTest("no `ps` on PATH")
        token = f"pyguitest-psroute-{uuid.uuid4().hex[:8]}"
        code = f"import time; time.sleep(30)  # {token}"
        child = subprocess.Popen([sys.executable, "-c", code])

        def stop():
            child.kill()
            child.wait()

        self.addCleanup(stop)
        found = ""
        deadline = time.monotonic() + 5.0
        with mock.patch.dict(os.environ, {"COLUMNS": "80"}):
            while token not in found and time.monotonic() < deadline:
                with mock.patch("pyguitest._have_proc", return_value=False):
                    found = pyguitest._process_table().get(child.pid, "")
                if token not in found:
                    time.sleep(0.05)
        self.assertIn(
            token,
            found,
            f"the whole command line for {child.pid} should come back, got {found!r}",
        )

    @POSIX_PROCESS_TABLE
    def test_no_proc_and_no_ps_raises_rather_than_reporting_nothing(self):
        # An empty table would read as "your process is not running", which
        # is a different and wrong answer from "I cannot tell".
        with (
            mock.patch("pyguitest._have_proc", return_value=False),
            mock.patch("pyguitest._ps", return_value=None),
        ):
            with self.assertRaises(pyguitest.PyGUITestError):
                pyguitest._process_table()


class _RecordingPath(GUIBackend):
    """Every move_mouse call, in order, for the shaped-motion tests."""

    name = "fake-path"

    def __init__(self):
        self.path = []

    @property
    def capabilities(self):
        return CapabilitySet({Capability.POINTER_MOVE})

    def move_mouse(self, x, y, screen=0):
        self.path.append((x, y))


class TestMoveMouseNaturally(unittest.TestCase):
    """A shaped path -- and the same one every time, which is the point.

    Asserted on the emitted coordinates rather than on wall-clock timing,
    because all four shaping terms (ramp, arch, drift, overshoot) are
    visible in the path itself. Timing is pinned separately, where the two
    delays are.
    """

    def gui(self, **kwargs):
        backend = _RecordingPath()
        return pyguitest.Session(backend, pyguitest.detect(), **kwargs), backend

    def test_it_ends_exactly_on_the_target(self):
        # A pixel short here is a click on the wrong thing, so neither the
        # arch nor the drift nor the overshoot may move this one point.
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 300, start=(0, 0))
        self.assertEqual(backend.path[-1], (400, 300))
        self.assertEqual(gui._pointer, (400, 300))

    def test_it_arrives_as_a_stream_that_starts_near_the_origin(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 300, start=(0, 0))
        self.assertGreater(len(backend.path), 10)
        self.assertLess(math.dist(backend.path[0], (0, 0)), 20)

    def test_a_waypoint_is_landed_on(self):
        # The deliberate difference from glide(), which passes through them.
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 0, via=[(200, 120)], start=(0, 0))
        self.assertIn((200, 120), backend.path)
        self.assertEqual(backend.path[-1], (400, 0))

    def test_the_documented_event_bound_holds_including_the_overshoot(self):
        # The docstring's bound used to be 2n+1 over a budget of n+1 and
        # left out the overshoot-and-correct entirely, so it was wrong by
        # three for every move that has one: two legs on a budget of three
        # emit seven events, not five. Pinned here so the number in the
        # docstring and the number the code emits cannot drift apart.
        for waypoints in range(0, 4):
            legs = waypoints + 1
            via = [(i + 1, 0) for i in range(waypoints)]
            with self.subTest(legs=legs):
                shaped, backend = self.gui()
                shaped.move_mouse_naturally(
                    1101, 0, start=(0, 0), via=via, duration=0.025, rate=120
                )
                with_overshoot = len(backend.path)
                plain, flat = self.gui()
                plain.move_mouse_naturally(
                    1101,
                    0,
                    start=(0, 0),
                    via=via,
                    duration=0.025,
                    rate=120,
                    overshoot=0.0,
                )
                self.assertLessEqual(len(flat.path), 2 * legs + 1)
                self.assertLessEqual(with_overshoot, 2 * legs + 4)
                # And the overshoot's own contribution is those three
                # points, which is the part the old bound dropped.
                self.assertEqual(with_overshoot - len(flat.path), 3)

    def test_the_path_bows_off_the_straight_line(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 0, start=(0, 0), arc=0.2, wobble=0.0)
        self.assertTrue(any(abs(y) > 5 for _, y in backend.path))

    def test_arc_zero_leaves_only_the_drift(self):
        # The two lateral terms are separable, which is what lets them be
        # argued about one at a time.
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 0, start=(0, 0), arc=0.0, wobble=6.0)
        self.assertTrue(any(abs(y) > 1 for _, y in backend.path))

    def test_an_overshoot_goes_past_the_target_and_returns_to_it(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(
            400, 0, start=(0, 0), overshoot=0.2, arc=0.0, wobble=0.0
        )
        self.assertGreater(max(x for x, _ in backend.path), 400)
        self.assertEqual(backend.path[-1], (400, 0))

    def test_an_overshoot_stays_on_the_desktop(self):
        gui, backend = self.gui()
        for region, far in (((0, 0, 401, 300), 400), ((-10, 0, 400, 300), 480)):
            with self.subTest(region=region):
                backend.path.clear()
                with mock.patch.object(gui, "_desktop_region", return_value=region):
                    gui.move_mouse_naturally(
                        400, 0, start=(0, 0), overshoot=0.2, arc=0.0, wobble=0.0
                    )
                # The second region does not hold the target, so it bounds
                # something else and is not applied.
                self.assertEqual(max(x for x, _ in backend.path), far)
                self.assertEqual(backend.path[-1], (400, 0))

    def test_overshoot_zero_stops_on_the_target(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 0, start=(0, 0), overshoot=0.0)
        self.assertLessEqual(max(x for x, _ in backend.path), 400)

    def test_the_same_move_replays_identically(self):
        # The seeded default, and the reason it is seeded: a take has to be
        # shootable twice and a test has to be trustworthy. Unseeded here
        # would reintroduce exactly the flakiness glide() refuses.
        paths = []
        for _ in range(2):
            gui, backend = self.gui()
            gui.move_mouse_naturally(400, 300, start=(0, 0))
            paths.append(backend.path)
        self.assertEqual(paths[0], paths[1])

    def test_a_given_seed_overrides_the_derived_one(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 300, start=(0, 0), seed=7)
        other, other_backend = self.gui()
        other.move_mouse_naturally(400, 300, start=(0, 0), seed=7)
        self.assertEqual(backend.path, other_backend.path)

    def test_a_different_seed_gives_a_different_shape(self):
        # Otherwise the default seed would be decorative and every move the
        # same length would look like the same move.
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 300, start=(0, 0), seed=1)
        other, other_backend = self.gui()
        other.move_mouse_naturally(400, 300, start=(0, 0), seed=2)
        self.assertNotEqual(backend.path, other_backend.path)

    def test_event_count_follows_duration_and_rate(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(400, 300, start=(0, 0), duration=1.0, rate=100)
        # Within the slack of per-leg rounding, the overshoot correction and
        # colinear points collapsing in _dedupe.
        self.assertAlmostEqual(len(backend.path), 100, delta=12)

    def test_a_longer_move_takes_longer_without_scaling_linearly(self):
        gui, backend = self.gui()
        gui.move_mouse_naturally(60, 0, start=(0, 0))
        short = len(backend.path)
        other, other_backend = self.gui()
        other.move_mouse_naturally(2400, 0, start=(0, 0))
        self.assertGreater(len(other_backend.path), short)
        self.assertLess(len(other_backend.path), short * 10)

    def test_latency_defaults_to_the_sessions_event_delay(self):
        gui, _ = self.gui(event_delay=0.05)
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.move_mouse_naturally(400, 300, start=(0, 0))
        # The reaction pause is the first sleep of all; the walk's own
        # schedule follows it, and its trailing event_delay comes last.
        self.assertEqual(slept.call_args_list[0].args, (0.05,))

    def test_latency_can_be_overridden(self):
        gui, _ = self.gui(event_delay=0.05)
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.move_mouse_naturally(400, 300, start=(0, 0), latency=0.2)
        self.assertEqual(slept.call_args_list[0].args, (0.2,))

    def test_pause_adds_one_hesitation(self):
        gui, _ = self.gui()
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.move_mouse_naturally(400, 300, start=(0, 0), pause=0.3, latency=0.0)
        self.assertIn(0.3, [call.args[0] for call in slept.call_args_list])

    def test_pause_still_happens_when_start_and_target_are_the_same(self):
        # Every leg has zero length here, all four shaping terms included --
        # a hover-in-place, one of the two documented reasons this method
        # exists -- so the shaped path collapses to a single point after
        # _dedupe. `pause` must not go missing just because there was
        # nothing to split it out of.
        gui, backend = self.gui()
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.move_mouse_naturally(50, 50, start=(50, 50), pause=0.4, latency=0.0)
        self.assertIn(0.4, [call.args[0] for call in slept.call_args_list])
        self.assertEqual(backend.path[-1], (50, 50))
        self.assertEqual(gui._pointer, (50, 50))

    def test_pause_still_happens_on_a_very_short_move(self):
        # A short enough move with shaping switched off collapses to two
        # points rather than one -- a different shape of the same bug, since
        # the split still has to produce two non-empty halves here instead
        # of one real half and one empty no-op.
        gui, backend = self.gui()
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.move_mouse_naturally(
                1,
                0,
                start=(0, 0),
                arc=0.0,
                wobble=0.0,
                overshoot=0.0,
                pause=0.5,
                latency=0.0,
            )
        self.assertIn(0.5, [call.args[0] for call in slept.call_args_list])
        self.assertEqual(backend.path[-1], (1, 0))

    def test_it_refuses_a_negative_duration(self):
        gui, _ = self.gui()
        with self.assertRaises(ValueError):
            gui.move_mouse_naturally(400, 300, start=(0, 0), duration=-1)

    def test_it_refuses_a_non_positive_rate_or_pace(self):
        gui, _ = self.gui()
        for kwargs in ({"rate": 0}, {"pace": 0}, {"rate": -1}):
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    gui.move_mouse_naturally(400, 300, start=(0, 0), **kwargs)


def scatter(values):
    """Spread as a fraction of the mean: a coefficient of variation.

    The right statistic for comparing the three timing terms, because it is
    scale-free -- the same number whether the passage was budgeted at one
    second or thirty -- and because averaging reduces it predictably, which
    is what separates a per-keystroke jitter from a slow drift.
    """
    mean = statistics.fmean(values)
    return statistics.pstdev(values) / mean


PANGRAM = "The quick brown fox jumps over the lazy dog. Pack six boxes!"
"""One passage for the typing tests: prose, with boundaries worth pausing at.

Long enough for a drift to swell over, and it carries a word boundary, a
clause-free sentence end and a shifted character, which are three of the
things the rhythm is supposed to react to.
"""


class _Metronome:
    """A clock that advances only when something sleeps on it.

    Same device, and the same reasoning, as FakeClock in
    tests/test_pointer_paths.py: `type_text_naturally` sleeps against the
    moment it started rather than against the previous keystroke, so on a
    real clock the recorded sleeps are each short by however long the
    machine took to get there. Against this one they are the schedule
    exactly, which is what the assertions below are about -- and they are
    about arithmetic, not about wall-clock behaviour, so there is nothing
    load can make untrue.
    """

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _Typist(GUIBackend):
    """Records what was typed, and in what pieces."""

    name = "typist"

    def __init__(self, caps=None):
        self.typed: list[str] = []
        self.keys: list[str] = []
        self.kwargs: list[dict] = []
        self._caps = caps or {Capability.TEXT_ENTRY, Capability.KEY_EVENT}

    @property
    def capabilities(self):
        return CapabilitySet(self._caps)

    def type_text(self, text, delay=0.0, **kwargs):
        self.typed.append(text)
        self.kwargs.append({"delay": delay, **kwargs})

    def press_key(self, key):
        self.keys.append(key)
        self.typed.append(f"<{key}>")

    def release_key(self, key):
        pass

    @property
    def result(self) -> str:
        """Everything that reached the backend, in order, as one string."""
        return "".join(self.typed)


class TestTypeTextNaturally(unittest.TestCase):
    """The text has to be exact; only its timing is allowed to be human."""

    def gui(self, caps=None, **kwargs):
        backend = _Typist(caps)
        return pyguitest.Session(backend, pyguitest.detect(), **kwargs), backend

    def driving(self, clock):
        """Run the body with `clock` standing in for Session's use of time."""
        return mock.patch.multiple(
            pyguitest.time, monotonic=clock.monotonic, sleep=clock.sleep
        )

    def test_the_text_arrives_exactly_and_one_character_at_a_time(self):
        # The rhythm is the only thing allowed to be approximate. A gap is
        # per character, so the characters have to be sent separately --
        # which is also what makes a per-keystroke listener in the
        # application see what a person's typing looks like.
        gui, backend = self.gui()
        gui.type_text_naturally(PANGRAM, duration=0.0)
        self.assertEqual(backend.result, PANGRAM)
        self.assertEqual(len(backend.typed), len(PANGRAM))

    def test_an_empty_text_types_nothing_at_all(self):
        gui, backend = self.gui()
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.type_text_naturally("", latency=0.2)
        self.assertEqual(backend.typed, [])
        self.assertEqual(slept.call_args_list, [])

    def test_an_empty_text_still_checks_its_arguments(self):
        # Otherwise a script with a bad argument would pass silently on the
        # one input that happens to be empty and raise on the next one.
        gui, _ = self.gui()
        with self.assertRaises(ValueError):
            gui.type_text_naturally("", wpm=0)

    def test_the_gaps_sum_to_the_duration_that_was_asked_for(self):
        clock = _Metronome()
        gui, _ = self.gui()
        with self.driving(clock):
            gui.type_text_naturally(PANGRAM, duration=2.0, latency=0.0)
        self.assertAlmostEqual(sum(clock.sleeps), 2.0, places=6)

    def test_the_default_duration_comes_from_the_published_rate(self):
        # n characters have n-1 gaps: there is nothing to wait for after the
        # last keystroke, and a budget that pretended otherwise would make
        # every short string measurably slow.
        clock = _Metronome()
        gui, _ = self.gui()
        with self.driving(clock):
            gui.type_text_naturally(PANGRAM, latency=0.0)
        expected = (len(PANGRAM) - 1) * 60.0 / (52.0 * 5.0)
        self.assertAlmostEqual(sum(clock.sleeps), expected, places=6)

    def test_a_higher_rate_types_the_same_text_proportionally_faster(self):
        totals = {}
        for wpm in (40.0, 80.0):
            clock = _Metronome()
            gui, _ = self.gui()
            with self.driving(clock):
                gui.type_text_naturally(PANGRAM, wpm=wpm, latency=0.0)
            totals[wpm] = sum(clock.sleeps)
        self.assertAlmostEqual(totals[40.0] / totals[80.0], 2.0, places=6)

    def test_event_delay_is_not_charged_per_character(self):
        # `event_delay` is the pause between discrete actions. Charged once
        # per keystroke it would swamp the rhythm this method exists to
        # shape -- the same rule _walk follows for a pointer path, and the
        # reason both go straight to the backend.
        clock = _Metronome()
        gui, _ = self.gui(event_delay=0.05)
        with self.driving(clock):
            gui.type_text_naturally(PANGRAM, duration=0.0)
        self.assertEqual(clock.sleeps, [0.05])

    def test_latency_defaults_to_the_sessions_event_delay(self):
        gui, _ = self.gui(event_delay=0.05)
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.type_text_naturally("hello", duration=0.0)
        self.assertEqual(slept.call_args_list[0].args, (0.05,))

    def test_latency_can_be_overridden(self):
        gui, _ = self.gui(event_delay=0.05)
        with mock.patch("pyguitest.time.sleep") as slept:
            gui.type_text_naturally("hello", latency=0.2, duration=0.0)
        self.assertEqual(slept.call_args_list[0].args, (0.2,))

    def test_pause_adds_one_hesitation_at_a_word_boundary(self):
        clock = _Metronome()
        gui, backend = self.gui()
        with self.driving(clock):
            gui.type_text_naturally(
                "alpha beta gamma delta", duration=0.0, latency=0.0, pause=0.4
            )
        # Nothing else sleeps at all with the budget set to zero, so the one
        # recorded sleep is the hesitation -- and it lands where a hand
        # stops, which is on the first letter of a word rather than inside
        # one. "gamma" is the first word to begin past the midpoint.
        self.assertEqual(len(clock.sleeps), 1)
        self.assertAlmostEqual(clock.sleeps[0], 0.4, places=6)
        self.assertEqual(backend.result, "alpha beta gamma delta")

    def test_the_hesitation_falls_on_the_first_letter_of_a_word(self):
        text = "alpha beta gamma delta"
        plan = pyguitest._typing_plan(
            text,
            budget=0.0,
            mean_gap=0.0,
            rhythm=1.0,
            drift=0.0,
            jitter=0.0,
            typos=0.0,
            rng=random.Random(1),
        )
        index = pyguitest._hesitation(plan)
        self.assertEqual(plan[index].char, "g")
        self.assertEqual(plan[index - 1].char, " ")

    def test_pause_is_ignored_where_there_is_no_part_way_through(self):
        # One keystroke has no middle to hesitate in, and a pause that
        # landed in front of it would silently be extra latency instead.
        clock = _Metronome()
        gui, _ = self.gui()
        with self.driving(clock):
            gui.type_text_naturally("x", latency=0.0, pause=0.4)
        self.assertEqual(clock.sleeps, [])

    def test_the_same_text_replays_identically(self):
        # The seeded default, and the reason for it: a second take has to
        # match the first, and a test on the rhythm has to be trustworthy.
        schedules = []
        for _ in range(2):
            clock = _Metronome()
            gui, backend = self.gui()
            with self.driving(clock):
                gui.type_text_naturally(PANGRAM, latency=0.0)
            schedules.append((clock.sleeps, backend.typed))
        self.assertEqual(schedules[0], schedules[1])

    def test_a_given_seed_overrides_the_derived_one(self):
        schedules = []
        for _ in range(2):
            clock = _Metronome()
            gui, _ = self.gui()
            with self.driving(clock):
                gui.type_text_naturally(PANGRAM, latency=0.0, seed=7)
            schedules.append(clock.sleeps)
        self.assertEqual(schedules[0], schedules[1])

    def test_a_different_seed_gives_a_different_rhythm(self):
        # Otherwise the default seed would be decorative and every passage
        # of the same length would be typed to the same beat.
        schedules = []
        for seed in (1, 2):
            clock = _Metronome()
            gui, _ = self.gui()
            with self.driving(clock):
                gui.type_text_naturally(PANGRAM, latency=0.0, seed=seed)
            schedules.append(clock.sleeps)
        self.assertNotEqual(schedules[0], schedules[1])

    def test_a_different_text_gets_a_different_rhythm(self):
        schedules = []
        for text in (PANGRAM, PANGRAM.replace("quick", "slick")):
            clock = _Metronome()
            gui, _ = self.gui()
            with self.driving(clock):
                gui.type_text_naturally(text, duration=1.0, latency=0.0)
            schedules.append(clock.sleeps)
        self.assertNotEqual(schedules[0], schedules[1])

    def test_kwargs_reach_the_backend(self):
        gui, backend = self.gui()
        gui.type_text_naturally("ab", duration=0.0, allow_keymap_unsafe=False)
        self.assertEqual(
            backend.kwargs,
            [{"delay": 0.0, "allow_keymap_unsafe": False}] * 2,
        )

    def test_text_entry_is_required(self):
        gui, backend = self.gui(caps={Capability.KEY_EVENT})
        with self.assertRaises(CapabilityUnsupported):
            gui.type_text_naturally("hello", duration=0.0)
        self.assertEqual(backend.typed, [])

    def test_it_refuses_the_arguments_it_cannot_honour(self):
        gui, _ = self.gui()
        bad = (
            {"duration": -1},
            {"wpm": 0},
            {"wpm": -10},
            {"rhythm": -0.1},
            {"drift": -0.1},
            {"jitter": -0.1},
            {"typos": -0.1},
            {"typos": 1.5},
            {"pause": -1},
            {"latency": -1},
            # Non-finite values answer False to every ordered comparison, so
            # the range checks alone let NaN through -- and a NaN budget made
            # `remaining > 0` never sleep, typing the passage flat-out while
            # looking paced. Finiteness is its own gate, checked first.
            {"wpm": float("nan")},
            {"wpm": float("inf")},
            {"duration": float("nan")},
            {"duration": float("inf")},
            {"rhythm": float("nan")},
            {"drift": float("inf")},
            {"jitter": float("nan")},
            {"typos": float("nan")},
            {"pause": float("inf")},
            {"latency": float("nan")},
        )
        for kwargs in bad:
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    gui.type_text_naturally(PANGRAM, **kwargs)


class TestTypingTypos(unittest.TestCase):
    """The correction, which is the one term that changes what is typed."""

    def gui(self, caps=None, **kwargs):
        backend = _Typist(caps)
        return pyguitest.Session(backend, pyguitest.detect(), **kwargs), backend

    def test_a_slip_is_a_neighboring_key_undone_by_a_backspace(self):
        gui, backend = self.gui()
        gui.type_text_naturally("hello", duration=0.0, typos=1.0)
        # Every character slips at typos=1.0, so the shape is exact: a wrong
        # key, a Backspace, the right key, three times per character.
        self.assertEqual(len(backend.keys), len("hello"))
        self.assertEqual(backend.keys, ["BackSpace"] * len("hello"))
        for index, char in enumerate("hello"):
            wrong, undo, right = backend.typed[index * 3 : index * 3 + 3]
            self.assertIn(wrong, pyguitest._NEIGHBORS[char])
            self.assertEqual(undo, "<BackSpace>")
            self.assertEqual(right, char)

    def test_the_intended_text_still_survives_the_corrections(self):
        gui, backend = self.gui()
        gui.type_text_naturally(PANGRAM, duration=0.0, typos=1.0)
        # What is left once every slip-and-undo pair cancels out is the
        # text, which is the only promise a typo model may not break.
        typed = backend.typed
        kept = [
            char
            for index, char in enumerate(typed)
            if char != "<BackSpace>"
            and not (index + 1 < len(typed) and typed[index + 1] == "<BackSpace>")
        ]
        self.assertEqual("".join(kept), PANGRAM)

    def test_a_character_with_no_modelled_neighbor_is_never_mistyped(self):
        # A newline has no key next to it on the rows this models, and
        # substituting something arbitrary for it would be a worse lie than
        # typing it correctly.
        gui, backend = self.gui()
        gui.type_text_naturally("a\nb", duration=0.0, typos=1.0)
        self.assertEqual(backend.typed.count("\n"), 1)

    def test_typos_are_off_by_default(self):
        gui, backend = self.gui()
        gui.type_text_naturally(PANGRAM, duration=0.0)
        self.assertEqual(backend.result, PANGRAM)
        self.assertEqual(backend.keys, [])

    def test_a_correction_spends_over_the_budget_rather_than_out_of_it(self):
        # The same contract move_mouse_naturally's overshoot has: the three
        # extra points are extra. A correction paid for out of the budget
        # would speed up the rest of the line to afford it.
        plain, mistyped = [], []
        for typos, into in ((0.0, plain), (1.0, mistyped)):
            clock = _Metronome()
            gui, _ = self.gui()
            with mock.patch.multiple(
                pyguitest.time, monotonic=clock.monotonic, sleep=clock.sleep
            ):
                gui.type_text_naturally("hello", duration=1.0, latency=0.0, typos=typos)
            into.append(sum(clock.sleeps))
        self.assertAlmostEqual(plain[0], 1.0, places=6)
        self.assertGreater(mistyped[0], 1.0)

    def test_a_typo_needs_key_event_and_says_so_before_typing_anything(self):
        # Half a line typed and then a raise is the worst of both: the field
        # is dirty and the script never got to its assertion.
        gui, backend = self.gui(caps={Capability.TEXT_ENTRY})
        with self.assertRaises(CapabilityUnsupported):
            gui.type_text_naturally(PANGRAM, duration=0.0, typos=0.5)
        self.assertEqual(backend.typed, [])

    def test_a_backspace_free_session_can_still_type_naturally(self):
        gui, backend = self.gui(caps={Capability.TEXT_ENTRY})
        gui.type_text_naturally(PANGRAM, duration=0.0)
        self.assertEqual(backend.result, PANGRAM)

    def test_an_interrupted_correction_does_not_leave_backspace_held(self):
        # press_key can fail *after* its key-down went out -- x11
        # synchronizes after emitting -- and a held Backspace autorepeats
        # into the field. The release has to be attempted on the way out,
        # and the press's own error is the one that propagates.
        class _DiesMidPress(_Typist):
            def __init__(self):
                super().__init__()
                self.released: list[str] = []

            def press_key(self, key):
                super().press_key(key)  # the key-down is already out
                raise KeyboardInterrupt

            def release_key(self, key):
                self.released.append(key)

        backend = _DiesMidPress()
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(KeyboardInterrupt):
            gui.type_text_naturally("a", duration=0.0, typos=1.0)
        self.assertEqual(backend.released, ["BackSpace"])

    def test_the_press_failure_is_reported_when_the_release_fails_too(self):
        # A press that failed because the backend died means the release
        # raises as well; in a plain `finally` that second error would
        # replace the first, and the first is the one that says what
        # happened. Same contract as drag's unwind.
        class _DeadMidPress(_Typist):
            def press_key(self, key):
                super().press_key(key)
                raise RuntimeError("the backend died mid-press")

            def release_key(self, key):
                raise OSError("and the release cannot reach it either")

        backend = _DeadMidPress()
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(RuntimeError):
            gui.type_text_naturally("a", duration=0.0, typos=1.0)


class TestTypingRhythm(unittest.TestCase):
    """What the three timing terms do, asserted on the schedule itself.

    `_typing_plan` is a pure function of its arguments and a seeded
    generator, so these need no session, no clock and no backend: the gaps
    it returns *are* the rhythm.
    """

    def plan(self, text=PANGRAM, *, budget=1.0, seed=1, **kwargs):
        """One schedule, with the defaults the method itself would use.

        `seed=None` resolves to the text-derived seed, as the method does, so
        a test can pin what an ordinary call produces rather than only what
        an explicitly seeded one does.
        """
        shape = {"rhythm": 1.0, "drift": 0.2, "jitter": 0.35, "typos": 0.0}
        shape.update(kwargs)
        return pyguitest._typing_plan(
            text,
            budget=budget,
            mean_gap=budget / max(1, len(text) - 1),
            rng=random.Random(pyguitest._text_seed(text) if seed is None else seed),
            **shape,
        )

    def gaps(self, **kwargs):
        return [stroke.gap for stroke in self.plan(**kwargs)[1:]]

    def windows(self, gaps, size=10):
        """Mean gap over each successive window, which is an inverse rate."""
        return [
            sum(gaps[start : start + size]) / size
            for start in range(0, len(gaps) - size, size)
        ]

    def test_the_first_keystroke_waits_for_nothing(self):
        # `latency` is the reaction time, and charging a gap in front of the
        # first character as well would double it.
        self.assertEqual(self.plan()[0].gap, 0.0)

    def test_the_gaps_sum_to_the_budget_however_they_are_shaped(self):
        for kwargs in (
            {},
            {"rhythm": 0.0},
            {"drift": 0.0},
            {"jitter": 0.0},
            {"rhythm": 3.0, "drift": 0.6, "jitter": 0.9},
        ):
            with self.subTest(**kwargs):
                self.assertAlmostEqual(sum(self.gaps(**kwargs)), 1.0, places=6)

    def test_the_default_rhythm_is_pinned_to_exact_numbers(self):
        """The cross-version reproducibility claim, as numbers.

        The docstring promises that a passage types identically on every
        Python this package supports, which is why the lognormal draw is
        spelled out from `random()` instead of calling `gauss()`. Nothing
        inside one interpreter can check that, so these are the gaps
        measured under 3.10, 3.11, 3.12, 3.13 and 3.14 -- byte-identical on
        all five -- pinned here so a change to how the generator is consumed
        reddens a test instead of quietly breaking a recorded take.

        Deliberately changing the model means updating these numbers, and
        that is the point: it should not be possible to do by accident.
        """
        gaps = [round(gap, 9) for gap in self.gaps(seed=None)]
        self.assertEqual(
            gaps[:6],
            [
                0.008706601,
                0.004332622,
                0.013318889,
                0.013970726,
                0.012583885,
                0.015730445,
            ],
        )
        self.assertEqual(gaps[-3:], [0.011827313, 0.014566261, 0.025498666])

    def test_the_rhythm_is_flat_only_when_every_term_is_off(self):
        flat = self.gaps(rhythm=0.0, drift=0.0, jitter=0.0)
        self.assertEqual(len({round(gap, 9) for gap in flat}), 1)
        shaped = self.gaps()
        self.assertGreater(len({round(gap, 9) for gap in shaped}), 10)

    def test_the_rate_waxes_and_wanes_across_the_passage(self):
        # The thing an even stream most obviously lacks, and the reason
        # `drift` is a separate term from `jitter`: it is coherent over a
        # window of ten keystrokes where scatter is not, so averaging does
        # not remove it. A long passage, so the swells have room to be slow.
        text = PANGRAM * 4
        drifting = scatter(self.windows(self.gaps(text=text, jitter=0.0, drift=0.35)))
        steady = scatter(self.windows(self.gaps(text=text, jitter=0.0, drift=0.0)))
        self.assertGreater(drifting, 0.1)
        self.assertLess(steady, drifting / 2)

    def test_jitter_scatters_single_gaps_far_more_than_whole_windows(self):
        # The other half of that separation. Averaging ten independent
        # draws cuts their scatter by about the root of ten, so a window
        # mean is far steadier than the gaps in it -- which is exactly what
        # a drift does not do, and how the two terms stay distinguishable.
        text = PANGRAM * 4
        jittered = self.gaps(text=text, jitter=0.6, drift=0.0)
        self.assertGreater(scatter(jittered), 0.4)
        self.assertLess(scatter(self.windows(jittered)), scatter(jittered) / 2)

    def test_a_word_boundary_is_slower_than_the_middle_of_a_word(self):
        text = "alphabet alphabet"
        gaps = self.gaps(text=text, drift=0.0, jitter=0.0)
        # The gap before the "a" that opens the second word, against the
        # mean of the gaps inside the first one.
        boundary = gaps[text.index(" ") + 1 - 1]
        inside = gaps[: text.index(" ") - 1]
        self.assertGreater(boundary, max(inside))

    def test_a_sentence_end_is_the_longest_pause_in_ordinary_prose(self):
        text = "one. two, three four"
        gaps = self.gaps(text=text, drift=0.0, jitter=0.0)
        sentence = gaps[text.index(".") + 1 - 1]
        clause = gaps[text.index(",") + 1 - 1]
        self.assertGreater(sentence, clause)
        self.assertGreater(clause, min(gaps))

    def test_rhythm_scales_the_structure_and_zero_removes_it(self):
        text = "one. two, three four"
        strong = self.gaps(text=text, rhythm=2.0, drift=0.0, jitter=0.0)
        normal = self.gaps(text=text, rhythm=1.0, drift=0.0, jitter=0.0)
        none = self.gaps(text=text, rhythm=0.0, drift=0.0, jitter=0.0)
        self.assertGreater(max(strong) / min(strong), max(normal) / min(normal))
        self.assertAlmostEqual(max(none), min(none), places=9)

    def test_a_hard_driven_rhythm_never_produces_a_negative_gap(self):
        # The floor _WEIGHT_FLOOR exists for this: `rhythm` above 1
        # exaggerates the terms below the mean towards zero and past it.
        for rhythm in (2.0, 5.0, 20.0):
            with self.subTest(rhythm=rhythm):
                gaps = self.gaps(rhythm=rhythm, drift=0.0, jitter=0.0)
                self.assertGreater(min(gaps), 0.0)
                self.assertAlmostEqual(sum(gaps), 1.0, places=6)


class TestTypingKeyboardModel(unittest.TestCase):
    """The QWERTY tables the rhythm reads, and the orderings they encode."""

    def test_every_printable_ascii_character_has_a_finger(self):
        # A character missing from the table falls to the neutral digraph
        # class, which is not wrong but is a silently flatter rhythm --
        # better caught here than wondered about later.
        for code in range(0x20, 0x7F):
            char = chr(code)
            with self.subTest(char=char):
                self.assertIn(char, pyguitest._FINGERS)

    def test_the_hands_are_the_sign_and_the_fingers_the_value(self):
        fingers = pyguitest._FINGERS
        self.assertLess(fingers["a"], 0)
        self.assertGreater(fingers["l"], 0)
        self.assertEqual(fingers["a"], fingers["q"])
        self.assertEqual(fingers["a"], fingers["A"])
        self.assertEqual(fingers["1"], fingers["!"])
        self.assertEqual(fingers[" "], 0)

    def test_the_digraph_classes_come_out_in_the_published_order(self):
        # Doubled letter fastest, then the hands alternating, then one hand
        # doing both keys, then one finger doing both -- which is the
        # slowest digraph there is. The exact ratios are a model; this
        # ordering is the finding.
        weight = pyguitest._digraph_weight
        repeat = weight("l", "l")
        alternate = weight("f", "j")
        hand = weight("f", "d")
        finger = weight("f", "g")
        self.assertLess(repeat, alternate)
        self.assertLess(alternate, hand)
        self.assertLess(hand, finger)

    def test_a_shifted_character_costs_the_modifier_it_needs(self):
        weight = pyguitest._digraph_weight
        self.assertGreater(weight("a", "P"), weight("a", "p"))
        self.assertGreater(weight("a", "$"), weight("a", "4"))

    def test_a_neighbor_is_a_key_next_door_on_the_same_row(self):
        self.assertEqual(pyguitest._NEIGHBORS["s"], "ad")
        self.assertEqual(pyguitest._NEIGHBORS["S"], "AD")
        self.assertEqual(pyguitest._NEIGHBORS["q"], "w")
        self.assertNotIn("\n", pyguitest._NEIGHBORS)

    def test_a_slip_is_drawn_from_the_neighbors_and_keeps_its_case(self):
        rng = random.Random(0)
        for char in "qwertyuiopasdfghjklzxcvbnmQWERTY":
            with self.subTest(char=char):
                slip = pyguitest._slip(char, rng)
                self.assertIn(slip, pyguitest._NEIGHBORS[char])
                self.assertEqual(slip.isupper(), char.isupper())

    def test_the_jitter_draw_stays_inside_its_clip(self):
        # Lognormal is unbounded; one untamed draw in a long passage stalls
        # a line mid-word. The clip is a bound on the tail, so a thousand
        # draws at a wide spread must still all land inside it.
        rng = random.Random(4)
        bound = math.exp(pyguitest._JITTER_CLIP)
        draws = [pyguitest._keystroke_jitter(rng, 2.0) for _ in range(1000)]
        self.assertLessEqual(max(draws), bound)
        self.assertGreaterEqual(min(draws), 1 / bound)
        # And a zero spread is an exactly even rhythm, not a near one.
        self.assertEqual(pyguitest._keystroke_jitter(rng, 0.0), 1.0)

    def test_the_text_seed_is_stable_and_text_dependent(self):
        # Stable across processes, which hash() is not for a string: a take
        # that replayed only within one run would be no use at all.
        seed = pyguitest._text_seed
        self.assertEqual(seed("hello"), seed("hello"))
        self.assertNotEqual(seed("hello"), seed("hellp"))
        self.assertEqual(seed(""), 0)


class TestProcHelpers(unittest.TestCase):
    """The /proc readers wait_for_process/wait_for_idle are built on."""

    def test_process_cpu_seconds_reads_the_current_process(self):
        seconds, resolution = pyguitest._process_cpu_seconds(os.getpid())
        self.assertIsInstance(seconds, float)
        self.assertGreater(resolution, 0)

    def test_process_cpu_seconds_is_none_for_a_pid_that_does_not_exist(self):
        self.assertIsNone(pyguitest._process_cpu_seconds(2**30))

    @POSIX_PROCESS_TABLE
    def test_cpu_seconds_is_none_when_ps_shows_no_row_and_the_pid_is_gone(self):
        # `ps -p` exits 1 with no rows for a pid that has gone -- on procps
        # and FreeBSD alike. _ps used to fold that into None, so this
        # reached wait_for_idle as an exception rather than as "idle",
        # against the contract its own docstring states.
        with (
            mock.patch("pyguitest._have_proc", return_value=False),
            mock.patch("pyguitest._ps", return_value=_ps_result("", 1)),
        ):
            self.assertIsNone(pyguitest._process_cpu_seconds(2**30))

    @POSIX_PROCESS_TABLE
    def test_cpu_seconds_raises_when_ps_shows_no_row_for_a_live_pid(self):
        # The same empty output, but the process is running -- so it is `ps`
        # that failed, and reporting "gone" would let wait_for_idle call a
        # busy process idle: the dishonest pass this module exists to avoid.
        with (
            mock.patch("pyguitest._have_proc", return_value=False),
            mock.patch("pyguitest._ps", return_value=_ps_result("", 1)),
        ):
            with self.assertRaises(pyguitest.PyGUITestError):
                pyguitest._process_cpu_seconds(os.getpid())

    @POSIX_PROCESS_TABLE
    def test_cpu_seconds_raises_when_ps_cannot_be_run_at_all(self):
        with (
            mock.patch("pyguitest._have_proc", return_value=False),
            mock.patch("pyguitest._ps", return_value=None),
        ):
            with self.assertRaises(pyguitest.PyGUITestError):
                pyguitest._process_cpu_seconds(os.getpid())

    @POSIX_PROCESS_TABLE
    def test_cpu_seconds_parses_the_freebsd_ps_fallback(self):
        # Centiseconds, as FreeBSD 15 actually prints them.
        with (
            mock.patch("pyguitest._have_proc", return_value=False),
            mock.patch("pyguitest._ps", return_value=_ps_result("0:00.44\n")),
        ):
            seconds, resolution = pyguitest._process_cpu_seconds(os.getpid())
        self.assertAlmostEqual(seconds, 0.44)
        self.assertAlmostEqual(resolution, 0.01)

    @PROC_PROCESS_TABLE
    def test_process_cmdline_reads_the_current_process(self):
        self.assertIn("python", pyguitest._process_cmdline(os.getpid()).lower())

    @POSIX_PROCESS_TABLE
    def test_process_cmdline_is_empty_for_a_pid_that_does_not_exist(self):
        self.assertEqual(pyguitest._process_cmdline(2**30), "")

    @PROC_PROCESS_TABLE
    def test_proc_pids_includes_the_current_process(self):
        self.assertIn(os.getpid(), set(pyguitest._proc_pids()))


class _WindowsFunction:
    """A callable that also accepts restype/argtypes, as a ctypes function does.

    `_windows_process_cpu_seconds` declares both before calling, exactly as it
    must against a real kernel32 -- a plain bound method refuses those
    assignments, which is why this exists rather than a method on the fake
    directly. Mirrors `tests/test_session.py`'s own `_Function`, kept as a
    separate copy here rather than a cross-module import: each test file's
    fakes are self-contained, the same way `test_win32_backend.py`'s
    `FakeLibrary` does not reach into `test_win32.py`.
    """

    def __init__(self, function):
        self.function = function

    def __call__(self, *args):
        return self.function(*args)


class TestWindowsProcessCpuSeconds(unittest.TestCase):
    """`_windows_process_cpu_seconds`, driven through a fake kernel32.

    Runs on Linux like every other Windows-facing test here: `_platform` and
    `_win32_lib` are both patched, so `_process_cpu_seconds`'s own dispatch is
    exercised too, not only the Windows half in isolation.
    """

    class _FakeKernel32:
        """Just enough of kernel32 to answer GetProcessTimes for one pid."""

        def __init__(self, pid=4242, kernel_ticks=0, user_ticks=0, exists=True):
            self.pid = pid
            self.kernel_ticks = kernel_ticks
            self.user_ticks = user_ticks
            self.exists = exists
            self.last_error = 87  # ERROR_INVALID_PARAMETER: no such pid
            self.opened = None
            self.closed = []
            self.OpenProcess = _WindowsFunction(self._open_process)
            self.GetProcessTimes = _WindowsFunction(self._get_process_times)
            self.CloseHandle = _WindowsFunction(self._close)

        def _open_process(self, access, _inherit, pid):
            self.opened = (access, pid)
            if not self.exists or pid != self.pid:
                return None
            return 0xABCD

        def _get_process_times(self, _handle, _creation, _exit, kernel, user):
            # `kernel`/`user` arrive as the `CArgObject` `ctypes.byref()`
            # produces, which -- unlike a real `POINTER` argument -- ctypes
            # only converts at a genuine foreign-call boundary; `cast` is
            # what test_session.py's own fakes use for the same reason.
            filetime = ctypes.POINTER(pyguitest._FILETIME)
            kernel_struct = ctypes.cast(kernel, filetime)[0]
            user_struct = ctypes.cast(user, filetime)[0]
            kernel_struct.dwLowDateTime = self.kernel_ticks & 0xFFFFFFFF
            kernel_struct.dwHighDateTime = self.kernel_ticks >> 32
            user_struct.dwLowDateTime = self.user_ticks & 0xFFFFFFFF
            user_struct.dwHighDateTime = self.user_ticks >> 32
            return 1

        def _close(self, handle):
            self.closed.append(handle)
            return 1

    def _reading(self, pid=4242, **kwargs):
        kernel32 = self._FakeKernel32(**kwargs)
        with (
            mock.patch("pyguitest._platform", return_value="win32"),
            mock.patch("pyguitest._win32_lib", lambda _name: kernel32),
            # Patched rather than faked on the library: the error is read
            # through ctypes' own saved copy, which no fake DLL can set --
            # see session._last_error for why it is read that way.
            mock.patch("pyguitest._last_error", lambda: kernel32.last_error),
        ):
            return pyguitest._process_cpu_seconds(pid), kernel32

    def test_ticks_convert_to_seconds_at_the_documented_rate(self):
        # 30_000_000 ticks of each is 3 seconds apiece, 6 total: FILETIME's
        # own unit is 100ns, not the second _process_cpu_seconds returns.
        (seconds, resolution), _kernel32 = self._reading(
            kernel_ticks=30_000_000, user_ticks=30_000_000
        )
        self.assertAlmostEqual(seconds, 6.0)
        self.assertAlmostEqual(resolution, 1e-7)

    def test_a_pid_that_does_not_exist_is_none(self):
        reading, kernel32 = self._reading(pid=99999, exists=True)
        self.assertIsNone(reading)
        self.assertEqual(
            kernel32.opened, (pyguitest._PROCESS_QUERY_LIMITED_INFORMATION, 99999)
        )

    def test_access_denied_raises_rather_than_reading_as_gone(self):
        # The one failure OpenProcess can report for a pid that is very much
        # alive: reading it as "exited" would let wait_for_idle call a busy,
        # merely-protected process idle -- the same dishonest pass this
        # module's Linux half is written to avoid.
        kernel32 = self._FakeKernel32(exists=False)
        kernel32.last_error = 5  # ERROR_ACCESS_DENIED
        with (
            mock.patch("pyguitest._platform", return_value="win32"),
            mock.patch("pyguitest._win32_lib", lambda _name: kernel32),
            mock.patch("pyguitest._last_error", lambda: kernel32.last_error),
        ):
            with self.assertRaises(pyguitest.PyGUITestError):
                pyguitest._process_cpu_seconds(4242)

    def test_the_handle_is_always_closed(self):
        _reading, kernel32 = self._reading()
        self.assertEqual(kernel32.closed, [0xABCD])

    @unittest.skipIf(
        sys.platform == "win32",
        "asserts that the Windows branch is *not* taken without _platform "
        "saying so, which can only be checked from somewhere that is not "
        "Windows -- here the branch is correctly taken every time",
    )
    def test_process_cpu_seconds_dispatches_to_windows_when_the_platform_says_so(self):
        # Proves the seam in _process_cpu_seconds itself, not only the
        # Windows half behind it: a Linux run must never reach this path
        # without _platform saying so.
        with mock.patch(
            "pyguitest._win32_lib", side_effect=AssertionError("not Windows")
        ):
            seconds, resolution = pyguitest._process_cpu_seconds(os.getpid())
        self.assertIsInstance(seconds, float)
        self.assertGreater(resolution, 0)


class TestTheProcessEntryLayout(unittest.TestCase):
    """`PROCESSENTRY32W`, which the API validates through its own `dwSize`.

    A wrong layout here is not a wrong answer but a refusal:
    `Process32FirstW` fails outright when `dwSize` is not the size it expects,
    so the whole process table comes back as a raised error on a machine
    nobody is looking at. `ctypes` computes the size from the declared field
    types, so it can be pinned from Linux -- which is the same argument
    `tests/test_win32.py` makes for the `INPUT` structure.
    """

    POINTER = ctypes.sizeof(ctypes.c_void_p)

    def test_it_is_the_documented_size_for_this_abi(self):
        # 568 bytes on 64-bit Windows and 556 on 32-bit: the difference is
        # th32DefaultHeapID's pointer width, plus the tail padding that
        # follows from the structure's own alignment.
        self.assertEqual(
            ctypes.sizeof(pyguitest._PROCESSENTRY32W), 568 if self.POINTER == 8 else 556
        )

    def test_the_pointer_wide_member_is_where_alignment_puts_it(self):
        # The one field that is not 32 bits. Declaring it as a DWORD would
        # leave every field after it four bytes early on a 64-bit machine,
        # and szExeFile reading from the middle of another member.
        entry = pyguitest._PROCESSENTRY32W
        self.assertEqual(entry.th32ProcessID.offset, 8)
        self.assertEqual(
            entry.th32DefaultHeapID.offset, 16 if self.POINTER == 8 else 12
        )
        self.assertEqual(entry.szExeFile.offset, 44 if self.POINTER == 8 else 36)

    def test_the_name_field_holds_utf16_units_not_wchars(self):
        # c_wchar is four bytes on Linux and two on Windows, so a declaration
        # using it would lay out differently here than on the machine it
        # describes -- and dwSize is computed from that layout.
        self.assertEqual(pyguitest._MAX_PATH, 260)
        entry = pyguitest._PROCESSENTRY32W()
        self.assertEqual(ctypes.sizeof(entry.szExeFile), 2 * pyguitest._MAX_PATH)

    def test_a_name_is_read_up_to_its_nul_and_no_further(self):
        entry = pyguitest._PROCESSENTRY32W()
        for index, unit in enumerate([ord(c) for c in "note.exe"] + [0, 88, 89]):
            entry.szExeFile[index] = unit
        self.assertEqual(pyguitest._wide_field(entry.szExeFile), "note.exe")


class TestWindowsProcessTable(unittest.TestCase):
    """`_windows_process_table`, driven through a fake kernel32 on Linux.

    The snapshot walk is the whole of it: `_platform` and `_win32_lib` are
    both patched so `_process_table`'s own dispatch is exercised too.
    """

    class _FakeKernel32:
        """Enough of kernel32 to hand back one Toolhelp snapshot."""

        SNAPSHOT = 0x5150

        def __init__(self, processes=(), snapshot=SNAPSHOT):
            self.processes = list(processes)
            self.snapshot = snapshot
            self.closed = []
            self.sizes = []
            self._remaining = []
            self.CreateToolhelp32Snapshot = _WindowsFunction(self._create)
            self.Process32FirstW = _WindowsFunction(self._first)
            self.Process32NextW = _WindowsFunction(self._next)
            self.CloseHandle = _WindowsFunction(self._close)

        def _create(self, flags, _pid):
            self.flags = flags
            return self.snapshot

        def _fill(self, entry_ref):
            entry = ctypes.cast(entry_ref, ctypes.POINTER(pyguitest._PROCESSENTRY32W))[
                0
            ]
            if not self._remaining:
                return 0
            pid, name = self._remaining.pop(0)
            entry.th32ProcessID = pid
            for index, char in enumerate(name):
                entry.szExeFile[index] = ord(char)
            entry.szExeFile[len(name)] = 0
            return 1

        def _first(self, _snapshot, entry_ref):
            entry = ctypes.cast(entry_ref, ctypes.POINTER(pyguitest._PROCESSENTRY32W))[
                0
            ]
            # The API validates this, so the test records what it was told.
            self.sizes.append(entry.dwSize)
            self._remaining = list(self.processes)
            return self._fill(entry_ref)

        def _next(self, _snapshot, entry_ref):
            return self._fill(entry_ref)

        def _close(self, handle):
            self.closed.append(handle)
            return 1

    def _table(self, **kwargs):
        kernel32 = self._FakeKernel32(**kwargs)
        with (
            mock.patch("pyguitest._platform", return_value="win32"),
            mock.patch("pyguitest._win32_lib", lambda _name: kernel32),
        ):
            return pyguitest._process_table(), kernel32

    def test_every_process_in_the_snapshot_is_reported(self):
        table, kernel32 = self._table(
            processes=[(4, "System"), (900, "explorer.exe"), (1234, "notepad.exe")]
        )
        self.assertEqual(table, {4: "System", 900: "explorer.exe", 1234: "notepad.exe"})
        self.assertEqual(kernel32.flags, pyguitest._TH32CS_SNAPPROCESS)

    def test_the_entry_is_sized_before_the_first_call_reads_it(self):
        # Process32FirstW fails rather than filling anything in when dwSize is
        # not the size it expects, so this is what stands between the walk and
        # an empty table on a real machine.
        _table, kernel32 = self._table(processes=[(1234, "notepad.exe")])
        self.assertEqual(kernel32.sizes, [ctypes.sizeof(pyguitest._PROCESSENTRY32W)])

    def test_the_snapshot_handle_is_always_closed(self):
        _table, kernel32 = self._table(processes=[(1234, "notepad.exe")])
        self.assertEqual(kernel32.closed, [self._FakeKernel32.SNAPSHOT])

    def test_a_failed_snapshot_raises_rather_than_reporting_no_processes(self):
        # An empty table reads as "your process is not running", which is the
        # one answer that is never true -- the rule the /proc and ps routes
        # follow too.
        with self.assertRaises(pyguitest.PyGUITestError):
            self._table(snapshot=pyguitest._INVALID_HANDLE_VALUE)
        with self.assertRaises(pyguitest.PyGUITestError):
            self._table(snapshot=0)

    def _waiting(self, pattern, processes, **kwargs):
        """`wait_for_process` over a faked snapshot, from a real Session.

        The Session is built *before* the platform is faked, so `detect()`
        classifies this machine as what it is and only the process lookup runs
        as Windows -- the point being to exercise `wait_for_process` itself,
        not a session that thinks it is somewhere else.
        """
        gui = session()
        kernel32 = self._FakeKernel32(processes=processes)
        with (
            mock.patch("pyguitest._platform", return_value="win32"),
            mock.patch("pyguitest._win32_lib", lambda _name: kernel32),
        ):
            return gui.wait_for_process(pattern, interval=0.01, **kwargs)

    def test_wait_for_process_matches_the_executable_name(self):
        pid = self._waiting("notepad", [(1234, "notepad.exe")], timeout=0.05)
        self.assertEqual(pid, 1234)

    def test_a_pattern_that_needs_an_argument_finds_nothing(self):
        # The documented cut: Toolhelp carries no command line, so a script
        # behind its interpreter cannot be told from any other Python.
        pid = self._waiting("manage.py", [(1234, "python.exe")], timeout=0.05)
        self.assertIsNone(pid)


class TestLocateImage(unittest.TestCase):
    def test_raises_when_nothing_matches(self):
        backend = FakeImageBackend(match=None)
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(ImageNotFound):
            gui.locate_image("/tmp/button.png")

    def test_returns_the_match_when_found(self):
        match = ImageMatch(x=1, y=2, width=3, height=4, score=0.0)
        backend = FakeImageBackend(match=match)
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertIs(gui.locate_image("/tmp/button.png"), match)

    def test_looks_up_window_geometry_when_within_is_given(self):
        backend = FakeImageBackend(
            match=ImageMatch(0, 0, 1, 1, 0.0), geometry_result=(5, 6, 7, 8)
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        window = Window("h", backend, title="Some Window")
        found = gui.locate_image("/tmp/button.png", within=window)
        self.assertEqual(backend.geometry_calls, [window])
        # The whole desktop is captured and the search restricted to the
        # window -- with no desktop_region, image pixels are screen pixels.
        self.assertIsNone(backend.capture_calls[0]["region"])
        self.assertEqual(backend.locate_calls[0][2], (5, 6, 7, 8))
        self.assertEqual(found[:4], (0, 0, 1, 1))

    def test_a_retina_capture_is_scaled_both_ways(self):
        # A 50x40-point desktop captured at two device pixels per point: the
        # window's rectangle goes into image pixels, and the match comes back.
        backend = FakeImageBackend(
            match=ImageMatch(14, 18, 4, 4, 0.0),
            geometry_result=(5, 6, 7, 8),
            image_size=(100, 80),
            desktop=(0, 0, 50, 40),
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        found = gui.locate_image("/tmp/button.png", within=Window("h", backend))
        self.assertEqual(backend.locate_calls[0][2], (10, 12, 14, 16))
        self.assertEqual(found[:4], (7, 9, 2, 2))

    def test_a_desktop_that_starts_left_of_zero_is_offset(self):
        # Windows with a monitor left of the primary: the virtual desktop, and
        # so a whole-desktop capture's pixel (0, 0), is at x=-1920.
        backend = FakeImageBackend(
            match=ImageMatch(2000, 10, 5, 5, 0.0),
            desktop=(-1920, 0, 3840, 1080),
            image_size=(3840, 1080),
            geometry_result=(-100, 0, 400, 300),
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertEqual(gui.locate_image("/tmp/button.png")[:4], (80, 10, 5, 5))
        gui.locate_image("/tmp/button.png", within=Window("h", backend))
        self.assertEqual(backend.locate_calls[-1][2], (1820, 0, 400, 300))

    def test_a_window_hanging_off_the_desktop_is_clipped_to_it(self):
        backend = FakeImageBackend(
            match=ImageMatch(0, 0, 1, 1, 0.0),
            geometry_result=(-50, 900, 400, 300),
            image_size=(1920, 1080),
            desktop=(0, 0, 1920, 1080),
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.locate_image("/tmp/button.png", within=Window("h", backend))
        self.assertEqual(backend.locate_calls[0][2], (0, 900, 350, 180))

    def test_a_window_entirely_off_the_desktop_finds_nothing(self):
        backend = FakeImageBackend(
            match=ImageMatch(0, 0, 1, 1, 0.0),
            geometry_result=(3000, 0, 400, 300),
            image_size=(1920, 1080),
            desktop=(0, 0, 1920, 1080),
        )
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(ImageNotFound):
            gui.locate_image("/tmp/button.png", within=Window("h", backend))
        self.assertEqual(backend.locate_calls, [])

    def test_no_geometry_lookup_when_within_is_omitted(self):
        backend = FakeImageBackend(match=ImageMatch(0, 0, 1, 1, 0.0))
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.locate_image("/tmp/button.png")
        self.assertEqual(backend.geometry_calls, [])
        self.assertIsNone(backend.locate_calls[0][2])

    def test_captured_screenshot_is_cleaned_up(self):
        backend = FakeImageBackend(match=ImageMatch(0, 0, 1, 1, 0.0))
        gui = pyguitest.Session(backend, pyguitest.detect())
        gui.locate_image("/tmp/button.png")
        self.assertFalse(os.path.exists(backend.captured_paths[0]))


class TestWidgetFinders(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def test_button_by_label(self):
        self.gui.button("OK").click()
        self.assertTrue(self.gui.backend.elements[0].clicked)

    def test_text_field_accepts_any_text_role(self):
        field = self.gui.text_field("Name")
        field.set_text("Ada")
        self.assertEqual(field.text, "Ada")

    def test_dropdown_choose(self):
        self.gui.dropdown("Country").choose("Norway")
        self.assertEqual(self.gui.backend.elements[3].chosen, "Norway")

    def test_dropdown_falls_back_to_description(self):
        # A Qt combo box publishes its current text as the accessible name,
        # so the stable name travels in the description; dropdown() must find
        # it there rather than only matching the name.
        backend = FakeBackend()
        backend.elements = [
            FakeElement(Role.COMBO_BOX, "Norway", description="Country")
        ]
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertEqual(gui.dropdown("Country").description, "Country")

    def test_checkbox(self):
        self.assertFalse(self.gui.checkbox("Remember me").checked)

    def test_missing_element_names_what_was_wanted(self):
        with self.assertRaises(ElementNotFound) as ctx:
            self.gui.button("Nope")
        self.assertIn("push button", str(ctx.exception))
        self.assertIn("Nope", str(ctx.exception))

    def test_missing_text_field_has_its_own_message(self):
        with self.assertRaises(ElementNotFound):
            self.gui.text_field("Absent")

    def test_elements_returns_a_list_rather_than_raising(self):
        self.assertEqual(len(self.gui.elements(role=Role.PUSH_BUTTON)), 3)
        self.assertEqual(self.gui.elements(role=Role.SLIDER), [])

    def test_a_window_passed_as_within_is_a_type_error_that_says_what_to_pass(self):
        # `find_window` returns a Window and `within=` wants the Element
        # `window_element` returns. Found live: the mix-up surfaced as
        # `AttributeError: 'Window' object has no attribute 'node'` from inside
        # the UIA backend, which names neither the mistake nor the fix.
        window = self.gui.windows()[0]
        with self.assertRaises(TypeError) as ctx:
            self.gui.elements(role=Role.PUSH_BUTTON, within=window)
        self.assertIn("window_element", str(ctx.exception))
        with self.assertRaises(TypeError):
            self.gui.element(role=Role.PUSH_BUTTON, within=window)

    def test_elements_filters_by_enabled(self):
        found = self.gui.elements(role=Role.PUSH_BUTTON, enabled=False)
        self.assertEqual([e.name for e in found], ["Cancel"])

    def test_elements_filters_by_visible(self):
        found = self.gui.elements(role=Role.PUSH_BUTTON, visible=False)
        self.assertEqual([e.name for e in found], ["Save"])

    def test_elements_filters_by_description_exact_and_regex(self):
        self.assertEqual(
            [e.name for e in self.gui.elements(description="Save the file")],
            ["Save"],
        )
        self.assertEqual(
            [e.name for e in self.gui.elements(description=re.compile("^Save"))],
            ["Save"],
        )
        self.assertEqual(self.gui.elements(description="no such text"), [])

    def test_elements_name_accepts_a_compiled_regex(self):
        found = self.gui.elements(name=re.compile("^Ca"))
        self.assertEqual([e.name for e in found], ["Cancel"])

    def test_elements_filters_by_predicate(self):
        found = self.gui.elements(predicate=lambda e: e.role == Role.PUSH_BUTTON)
        self.assertEqual({e.name for e in found}, {"OK", "Cancel", "Save"})

    def test_element_combines_named_filters_and_predicate(self):
        found = self.gui.element(
            role=Role.PUSH_BUTTON, predicate=lambda e: not e.enabled
        )
        self.assertEqual(found.name, "Cancel")


class TestWindowElement(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def test_finds_the_window_element_by_title_regex(self):
        element = self.gui.window_element("Prefer")
        self.assertEqual(element.name, "Preferences")

    def test_raises_when_nothing_matches(self):
        with self.assertRaises(WindowNotFound):
            self.gui.window_element("No Such Window")


class TestWindowElementPrefersTheRealWindowByProcess(unittest.TestCase):
    """A same-named decoration proxy must lose to the real window.

    Found live on a real GNOME/Mutter desktop: an X11 client with no
    client-side decoration gets a second, shell-owned AT-SPI application
    (`mutter-x11-frames`) publishing its own `frame` with the *same title*
    as the real window -- chrome only, none of the application's widgets.
    It enumerated before the real application, so name matching alone
    returned the decoration and every search scoped `within=` it found
    nothing.
    """

    class _Backend:
        def __init__(self, decoration_pid, real_pid):
            self.decoration = FakeElement(Role.FRAME, "Probe", pid=decoration_pid)
            self.real = FakeElement(Role.FRAME, "Probe", pid=real_pid)
            # The decoration enumerates first, exactly as it did live.
            self.elements = [self.decoration, self.real]
            self._windows = [Window("w", self, title="Probe", pid=real_pid)]

        @property
        def capabilities(self):
            return CapabilitySet(
                {
                    Capability.ELEMENT_TREE,
                    Capability.ELEMENT_ACTION,
                    Capability.WINDOW_LIST,
                }
            )

        def find_elements(self, role=None, name=None, within=None, **_kwargs):
            return [
                e
                for e in self.elements
                if (role is None or e.role == role)
                and (
                    name is None
                    or (
                        name.search(e.name)
                        if hasattr(name, "search")
                        else e.name == name
                    )
                )
            ]

        def windows(self):
            return self._windows

    def test_the_element_whose_process_matches_find_window_is_returned(self):
        backend = self._Backend(decoration_pid=111, real_pid=222)
        gui = pyguitest.Session(backend, pyguitest.detect())
        element = gui.window_element("Probe")
        self.assertIs(element, backend.real)

    def test_falls_back_to_the_first_match_when_find_window_does_not_know_it(self):
        # No window in the window-manager list carries this title at all --
        # find_window can say nothing, so the old name-only behavior is what
        # a backend with no window list, or a title that only the
        # accessible tree carries, still gets.
        backend = self._Backend(decoration_pid=111, real_pid=222)
        backend._windows = []
        gui = pyguitest.Session(backend, pyguitest.detect())
        element = gui.window_element("Probe")
        self.assertIs(element, backend.decoration)


class TestWindowElementSearchesNearTheRootFirst(unittest.TestCase):
    """The window's element is near the root; the whole tree is the fallback.

    The full search walked the entire desktop once per window role -- 4.24s
    for one call on a Windows 11 desktop, paid by every step that scoped a
    search with it.
    """

    class _Backend:
        def __init__(self, tree_windows, pid=None):
            self.root = FakeElement("desktop frame", "", children=tree_windows)
            self.full_searches = 0
            self.everything = list(tree_windows)
            self._windows = [Window("w", self, title="Probe", pid=pid)] if pid else []

        @property
        def capabilities(self):
            caps = {Capability.ELEMENT_TREE, Capability.ELEMENT_ACTION}
            if self._windows:
                caps.add(Capability.WINDOW_LIST)
            return CapabilitySet(caps)

        def root_element(self):
            return self.root

        def find_elements(self, role=None, name=None, within=None, **_kwargs):
            self.full_searches += 1
            return [e for e in self.everything if role is None or e.role == role]

        def windows(self):
            return self._windows

    def test_a_top_level_window_is_found_without_a_full_search(self):
        window = FakeElement(Role.FRAME, "Probe")
        backend = self._Backend([FakeElement(Role.FRAME, "Other"), window])
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertIs(gui.window_element("Probe"), window)
        self.assertEqual(backend.full_searches, 0)

    def test_an_applications_window_one_level_down_is_found_too(self):
        # AT-SPI and macOS: the root's children are applications.
        window = FakeElement(Role.FRAME, "Probe")
        app = FakeElement("application", "editor", children=[window])
        backend = self._Backend([app])
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertIs(gui.window_element("Probe"), window)
        self.assertEqual(backend.full_searches, 0)

    def test_a_frame_still_outranks_a_dialog_sharing_the_title(self):
        # The full search looked for frames first; the shallow one keeps that,
        # so a title a dialog also contains still names the main window.
        dialog = FakeElement(Role.DIALOG, "Editor Preferences")
        main = FakeElement(Role.FRAME, "Document - Editor")
        backend = self._Backend([dialog, main])
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertIs(gui.window_element("Editor"), main)

    def test_the_real_process_still_wins_when_only_a_proxy_is_near_the_root(self):
        # The decoration proxy is shallow and the real window is not: the
        # full search runs, because `find_window` named a process the
        # shallow levels do not have.
        proxy = FakeElement(Role.FRAME, "Probe", pid=111)
        real = FakeElement(Role.FRAME, "Probe", pid=222)
        backend = self._Backend([proxy], pid=222)
        backend.everything = [proxy, real]
        gui = pyguitest.Session(backend, pyguitest.detect())
        self.assertIs(gui.window_element("Probe"), real)
        self.assertGreater(backend.full_searches, 0)


class TestWindowElementWithoutWindowList(unittest.TestCase):
    """`window_element` must still match by name on ELEMENT_TREE alone.

    A backend can offer ELEMENT_TREE without WINDOW_LIST -- they are
    unrelated tiers, and AT-SPI-only backends exist. `windows()` on a real
    backend raises CapabilityUnsupported (not WindowNotFound) when the
    capability is missing, the same way `base.py`'s does; `window_element`
    used to let that escape from `_owning_pid` instead of falling back to
    the name-only match it has always used when `find_window` knows nothing.
    """

    class _Backend:
        def __init__(self):
            self.element = FakeElement(Role.FRAME, "Probe", pid=222)

        @property
        def capabilities(self):
            return CapabilitySet({Capability.ELEMENT_TREE, Capability.ELEMENT_ACTION})

        def find_elements(self, role=None, name=None, within=None, **_kwargs):
            if role == Role.FRAME and (name is None or name.search(self.element.name)):
                return [self.element]
            return []

        def windows(self):
            raise CapabilityUnsupported(Capability.WINDOW_LIST, "test")

    def test_falls_back_to_name_when_window_list_is_unsupported(self):
        backend = self._Backend()
        gui = pyguitest.Session(backend, pyguitest.detect())
        element = gui.window_element("Probe")
        self.assertIs(element, backend.element)


class TestFocused(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def test_returns_none_when_nothing_has_focus(self):
        self.assertIsNone(self.gui.focused())

    def test_finds_the_one_focused_element(self):
        self.gui.backend.elements[2].focused = True  # "Name"
        found = self.gui.focused()
        self.assertEqual(found.name, "Name")

    def test_a_widget_outranks_a_shell_toplevel_claiming_the_same_state(self):
        """Both are published at once on GNOME, and the shell is found first.

        Measured on GNOME Shell 51.rc: exactly two elements carry FOCUSED
        while an ordinary application is active -- the shell's own `Main
        stage` window and the application's focused widget -- and a walk from
        the tree root reaches the shell's first. Returning that one made every
        GNOME desktop look like one that publishes no per-widget focus at all.
        """
        self.gui.backend.elements[6].focused = True  # "Preferences", a FRAME
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        self.assertEqual(self.gui.focused().name, "Name")

    def test_an_application_that_exits_mid_walk_does_not_take_focused_down(self):
        """Scoping reads a pid off each application node, and nodes go stale.

        An application closing between the tree being listed and its pid being
        read is ordinary on a live desktop, and its dead node raises on the
        read. `element_at` already skips a whole application for this reason
        rather than failing the query; focused() has to do the same, or it
        fails for a reason that has nothing to do with focus. Here the only
        application raises, so the scope comes back empty and the whole-desktop
        walk -- the documented fallback -- still finds the focused widget.
        """

        class _DeadApplication:
            @property
            def pid(self):
                raise RuntimeError("accessible node is gone")

        class _Window:
            pid = 4321

        class _Root:
            children = [_DeadApplication()]

        self.gui.backend.elements[2].focused = True  # "Name"
        self.gui.supports = lambda *capabilities: True
        window = _Window()
        self.gui.active_window = lambda: window
        self.gui.windows = lambda: [window]
        self.gui.root_element = lambda: _Root()
        self.assertEqual(self.gui.focused().name, "Name")

    def _active_application(self, application, answers=None):
        """Make `application` the active window's, on a root that may be asked."""

        class _Window:
            pid = 4321

        class _Backend:
            application_answers = staticmethod(answers) if answers else None

        class _Root:
            children = [application] if application is not None else []
            _backend = _Backend()

        self.gui.supports = lambda *capabilities: True
        window = _Window()
        self.gui.active_window = lambda: window
        self.gui.windows = lambda: [window]
        self.gui.root_element = lambda: _Root()

    def test_an_application_that_exits_during_the_read_is_refused(self):
        """Its window goes with it, and focus is then in something else.

        Measured on Windows, where the read waits on a hung application: once
        it was ended the answer was a text area in another window.
        """
        self.gui.backend.elements[2].focused = True  # "Name", elsewhere
        self._active_application(None)
        self.assertEqual(self.gui.focused().name, "Name")  # not on the tree
        self.gui.windows = lambda: []
        with self.assertRaisesRegex(PyGUITestError, "just exited"):
            self.gui.focused()

    def test_a_hung_active_application_is_refused_not_looked_past(self):
        """The walk finds nothing in an application that does not answer.

        Measured with the active application stopped: the search went on to
        the whole desktop and answered with a file manager's icon view, which
        had been left claiming the state.
        """
        everything = self.gui.elements
        for alive in (False, True):
            with self.subTest(alive=alive):

                class _Application:
                    pid = 4321

                _Application.alive = alive
                self._active_application(_Application())
                self.gui.elements = lambda within=None, **kw: (
                    [] if within is not None else everything(**kw)
                )
                self.gui.backend.elements[2].focused = True  # "Name", elsewhere
                if alive:
                    # It answered: nothing in it has focus, so look further.
                    self.assertEqual(self.gui.focused().name, "Name")
                else:
                    with self.assertRaisesRegex(PyGUITestError, "did not answer"):
                        self.gui.focused()

    def test_an_unlisted_application_is_asked_about_where_it_can_be(self):
        # macOS lists only the applications that answered, so a hung one is
        # missing from the tree rather than empty in it.
        self.gui.backend.elements[2].focused = True  # "Name", elsewhere
        asked = []
        self._active_application(None, answers=lambda pid: asked.append(pid))
        with self.assertRaisesRegex(PyGUITestError, "did not answer"):
            self.gui.focused()
        self.assertEqual(asked, [4321])
        for answers in (None, lambda pid: True):
            self._active_application(None, answers=answers)
            self.assertEqual(self.gui.focused().name, "Name")

    def test_a_focus_mismatch_survives_an_unreadable_focus(self):
        def refused():
            raise PyGUITestError("the application did not answer")

        self.gui.focused = refused
        with self.assertRaisesRegex(pyguitest.FocusMismatch, "unreadable"):
            self.gui.assert_focused(name="Name")

    def test_a_raw_backend_error_while_scoping_falls_back_rather_than_escaping(self):
        """Scoping reads straight through to AT-SPI, which raises its own errors.

        `active_window()` reads `window.handle.getState()` and `Element.children`
        reads `self.node.children`, so a node whose process has gone raises a raw
        dogtail or D-Bus error, not a PyGUITestError. Catching only the latter
        left focused() able to fail for a reason having nothing to do with focus,
        in the one place whose whole contract is that failing to scope is free.
        """
        self.gui.backend.elements[2].focused = True  # "Name"
        self.gui.supports = lambda *capabilities: True

        def explode():
            raise RuntimeError("org.freedesktop.DBus.Error.ServiceUnknown")

        self.gui.active_window = explode
        self.assertEqual(self.gui.focused().name, "Name")

    def test_a_toplevel_is_still_the_answer_when_nothing_else_claims_focus(self):
        # The genuinely-unsupported desktop, which focus_tracking_works()
        # exists to recognise: preferring a widget must not invent one.
        self.gui.backend.elements[6].focused = True  # "Preferences", a FRAME
        self.assertEqual(self.gui.focused().name, "Preferences")

    def test_none_rather_than_raising_without_an_element_tree(self):
        # A session with no element backend at all (e.g. KDE via kdotool +
        # uinput, no AT-SPI) serves no ELEMENT_TREE. The docstring promises
        # "... or None" and never documents raising -- but the unguarded
        # whole-desktop elements() fallback raised CapabilityUnsupported.
        gui = pyguitest.Session(FakeImageBackend(), pyguitest.detect())
        self.assertIsNone(gui.focused())


class TestFocusTrackingWorks(unittest.TestCase):
    """The live probe for desktops that never publish per-widget focus.

    Measured on GNOME Wayland: the only element carrying AT-SPI's FOCUSED
    state was the shell's own toplevel, so a focus assertion could never
    match a widget there -- see docs/validation.md.
    """

    def setUp(self):
        self.gui = session()

    def test_false_when_nothing_has_focus(self):
        self.assertFalse(self.gui.focus_tracking_works())

    def test_true_when_a_real_widget_has_focus(self):
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        self.assertTrue(self.gui.focus_tracking_works())

    def test_false_when_only_a_toplevel_window_reports_focus(self):
        # The GNOME Wayland shape: a window-role element is focused and no
        # widget is, which is exactly the case the probe exists to catch.
        self.gui.backend.elements[6].focused = True  # "Preferences", a FRAME
        self.assertFalse(self.gui.focus_tracking_works())

    def test_false_rather_than_raising_without_an_element_tree(self):
        # The probe callers are told to ask *before* depending on focus must
        # not itself raise: on a session with no element backend it answered
        # CapabilityUnsupported instead of False.
        gui = pyguitest.Session(FakeImageBackend(), pyguitest.detect())
        self.assertFalse(gui.focus_tracking_works())


class TestAssertFocused(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def test_passes_and_returns_the_element_when_it_matches(self):
        self.gui.backend.elements[2].focused = True  # "Name"
        found = self.gui.assert_focused(name="Name")
        self.assertEqual(found.name, "Name")

    def test_raises_when_nothing_has_focus(self):
        with self.assertRaises(FocusMismatch) as caught:
            self.gui.assert_focused(name="Name")
        self.assertIn("nothing", str(caught.exception))
        self.assertIn("Name", str(caught.exception))

    def test_raises_when_the_wrong_element_has_focus(self):
        self.gui.backend.elements[0].focused = True  # "OK"
        with self.assertRaises(FocusMismatch) as caught:
            self.gui.assert_focused(name="Name")
        self.assertIn("'OK'", str(caught.exception))
        self.assertIn("Name", str(caught.exception))

    def test_role_filter_applies_alongside_focus(self):
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        self.gui.assert_focused(name="Name", role=Role.ENTRY)
        with self.assertRaises(FocusMismatch):
            self.gui.assert_focused(name="Name", role=Role.PUSH_BUTTON)

    def test_predicate_is_anded_with_the_focus_check(self):
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        self.gui.assert_focused(predicate=lambda e: e.role == Role.ENTRY)
        with self.assertRaises(FocusMismatch):
            self.gui.assert_focused(predicate=lambda e: e.role == Role.COMBO_BOX)

    def test_positional_filters_are_role_first_like_the_locator_family(self):
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        self.gui.assert_focused(Role.ENTRY, "Name")
        self.gui.expect_focused(Role.ENTRY, "Name", timeout=0)

    def test_a_call_in_the_old_name_first_order_says_what_changed(self):
        # The hint names the order and the string that is not a role. It says
        # "not one of Role's constants" rather than "not a role name this
        # package knows", because a backend may report a role Role does not
        # list -- `calendar` on Windows, `application` on macOS, the whole of
        # at-spi2's set on Linux -- and the older wording told a reader whose
        # role was right to move it into name=, where it matches nothing.
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        for args in (("Name",), ("Name", Role.ENTRY)):
            with self.subTest(args=args):
                with self.assertRaisesRegex(
                    FocusMismatch,
                    r"\(role, name\).*'Name' is not one of Role's constants",
                ):
                    self.gui.assert_focused(*args)

    def test_a_regex_in_the_role_position_is_refused_outright(self):
        for method in (self.gui.assert_focused, self.gui.expect_focused):
            with self.subTest(method=method.__name__):
                with self.assertRaisesRegex(TypeError, "role= takes a role name"):
                    method(re.compile("Name"))

    def test_a_real_role_that_does_not_match_gets_no_ordering_advice(self):
        with self.assertRaises(FocusMismatch) as caught:
            self.gui.assert_focused(Role.ENTRY, "Name")
        self.assertNotIn("not a role name", str(caught.exception))

    def test_an_empty_name_filter_is_reported_not_dropped(self):
        # The truthiness defect _locator_text was fixed for in 0.30.0, in
        # this method's own failure message: assert_focused(name="")
        # genuinely filters on a name that is exactly empty -- usually a
        # variable that came back empty -- so the message must say
        # `name=''` rather than claim "any element" was wanted.
        self.gui.backend.elements[0].focused = True  # "OK"
        with self.assertRaises(FocusMismatch) as caught:
            self.gui.assert_focused(name="")
        self.assertIn("name=''", str(caught.exception))
        self.assertNotIn("any element", str(caught.exception))


class TestExpectFocused(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def test_passes_and_returns_the_element_when_it_matches(self):
        self.gui.backend.elements[2].focused = True  # "Name"
        found = self.gui.expect_focused(name="Name", timeout=0.1)
        self.assertEqual(found.name, "Name")

    def test_raises_focus_mismatch_when_the_deadline_passes(self):
        self.gui.backend.elements[0].focused = True  # "OK"
        with self.assertRaises(FocusMismatch) as caught:
            self.gui.expect_focused(name="Name", timeout=0.1)
        # The un-polled form's message, deliberately: it names both what was
        # wanted and what actually holds focus.
        self.assertIn("'OK'", str(caught.exception))
        self.assertIn("Name", str(caught.exception))

    def test_focus_arriving_late_is_waited_for(self):
        # The whole point of the polling twin: a click's focus change is not
        # synchronous with the click on an asynchronous desktop.
        calls = []
        real = self.gui.elements

        def arrive_on_the_third_look(**kwargs):
            calls.append(1)
            if len(calls) == 3:
                self.gui.backend.elements[2].focused = True
            return real(**kwargs)

        with mock.patch.object(
            self.gui, "elements", side_effect=arrive_on_the_third_look
        ):
            found = self.gui.expect_focused(name="Name", timeout=2.0, interval=0.01)
        self.assertEqual(found.name, "Name")
        self.assertEqual(len(calls), 3)

    def test_what_holds_focus_instead_is_looked_up_once(self):
        # Only the failure's message needs it, and it searches the window.
        with mock.patch.object(
            self.gui, "focused", side_effect=self.gui.focused
        ) as focused:
            with self.assertRaises(FocusMismatch):
                self.gui.expect_focused(name="Name", timeout=0.1, interval=0.01)
        self.assertEqual(focused.call_count, 1)

    def test_the_filters_are_applied_before_the_focus_state_is_read(self):
        # Why this exists at all rather than comparing focused()'s answer by
        # name: `focused()` returns ONE element out of everything claiming
        # the state, so a toolkit leaving stale focused states behind can
        # make it name a node the caller never touched. Measured on
        # GhostBSD/MATE with Qt 6 (2026-12-18): twelve nodes claimed focus
        # at once after one click, the clicked entry among them, and
        # `focused()` named a hidden combo-box list item instead -- here,
        # the button standing in for that stale claimant.
        self.gui.backend.elements[0].focused = True  # "OK", the stale claim
        self.gui.backend.elements[2].focused = True  # "Name", the real one
        found = self.gui.expect_focused(name="Name", timeout=0.1)
        self.assertEqual(found.name, "Name")

    def test_a_timeout_of_zero_still_checks_once(self):
        # A zero deadline must not mean "never look": the state is read
        # before the clock is consulted, so an already-focused element
        # passes.
        self.gui.backend.elements[2].focused = True  # "Name"
        self.assertEqual(self.gui.expect_focused(name="Name", timeout=0).name, "Name")

    def test_an_interval_longer_than_the_timeout_does_not_extend_it(self):
        # Otherwise the deadline is advisory: with a timeout of half a second
        # and an interval of four, the loop slept the whole four and then
        # accepted focus that arrived three and a half seconds late, so a
        # caller asking for a tight deadline silently got a loose one.
        #
        # Driven by a frozen clock, and with values that are exact in binary.
        # An earlier version read the real clock and asserted `<= 0.05`,
        # which failed on Windows: monotonic there is coarse (~15.6ms), so
        # both reads inside `expect_focused` land in one tick and `remaining`
        # is `(t + 0.05) - t` -- 0.05000000004656613 at realistic uptimes,
        # which is not <= 0.05. The clamp was right; the assertion was
        # measuring floating-point noise in a clock the test did not own.
        clock = {"now": 0.0}
        slept = []

        def fake_sleep(seconds):
            slept.append(seconds)
            clock["now"] += seconds

        with (
            mock.patch("pyguitest.time.monotonic", lambda: clock["now"]),
            mock.patch("pyguitest.time.sleep", side_effect=fake_sleep),
        ):
            with self.assertRaises(FocusMismatch):
                self.gui.expect_focused(name="Name", timeout=0.5, interval=4.0)
        self.assertEqual(slept, [0.5], "the poll outlasted the deadline")

    def test_role_and_predicate_filters_apply_the_same_as_the_assert(self):
        self.gui.backend.elements[2].focused = True  # "Name", an ENTRY
        self.gui.expect_focused(name="Name", role=Role.ENTRY, timeout=0.1)
        with self.assertRaises(FocusMismatch):
            self.gui.expect_focused(name="Name", role=Role.PUSH_BUTTON, timeout=0.1)
        self.gui.expect_focused(predicate=lambda e: e.role == Role.ENTRY, timeout=0.1)


class TestPressTab(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def test_default_presses_tab(self):
        with mock.patch.object(self.gui, "send_keys") as send_keys:
            self.gui.press_tab()
        send_keys.assert_called_once_with("{TAB}")

    def test_reverse_presses_shift_tab(self):
        with mock.patch.object(self.gui, "send_keys") as send_keys:
            self.gui.press_tab(reverse=True)
        send_keys.assert_called_once_with("+({TAB})")


class TestAssertTabOrder(unittest.TestCase):
    def setUp(self):
        self.gui = session()

    def _advance_focus_along(self, order):
        """Patch press_tab to move .focused from each name to the next.

        Simulates what a real Tab press would do, in `order`.
        """
        by_name = {e.name: e for e in self.gui.backend.elements}
        state = {"index": 0}

        def fake_press_tab(reverse=False):
            by_name[order[state["index"]]].focused = False
            state["index"] += 1
            by_name[order[state["index"]]].focused = True

        return mock.patch.object(self.gui, "press_tab", side_effect=fake_press_tab)

    def test_walks_the_whole_order_without_raising(self):
        order = ["OK", "Name", "Country", "Remember me"]
        with self._advance_focus_along(order):
            self.gui.assert_tab_order(order, timeout=1, interval=0.01)
        self.assertTrue(self.gui.backend.elements[4].focused)  # "Remember me"

    def test_empty_list_is_a_no_op(self):
        self.gui.assert_tab_order([], timeout=1, interval=0.01)

    def test_raises_when_a_stop_lands_on_the_wrong_element(self):
        # press_tab always lands on "OK" instead of advancing -- the second
        # expected name is never actually reached.
        with mock.patch.object(self.gui, "press_tab"):
            with self.assertRaises(FocusMismatch):
                self.gui.assert_tab_order(["OK", "Name"], timeout=0.1, interval=0.01)

    def test_stale_focus_elsewhere_does_not_cost_each_step_its_timeout(self):
        # What a Qt session was measured leaving behind: other nodes still
        # claiming the focused state. `focused()` answers one of those, so
        # comparing it by name was False for a control that had focus, and
        # every step waited out the whole timeout before passing. A timeout
        # no run could sit through is what makes that visible here.
        import time

        order = ["OK", "Name", "Country"]
        stale = mock.Mock(name="stale")
        stale.name = "Norway"
        with (
            self._advance_focus_along(order),
            mock.patch.object(self.gui, "focused", return_value=stale),
        ):
            started = time.monotonic()
            self.gui.assert_tab_order(order, timeout=30, interval=0.01)
        self.assertLess(time.monotonic() - started, 5)

    def test_no_deadline_still_returns_once_focus_lands(self):
        order = ["OK", "Name"]
        with self._advance_focus_along(order):
            self.gui.assert_tab_order(order, timeout=None, interval=0.01)


class TestRoleVocabulary(unittest.TestCase):
    def test_roles_are_the_atspi_strings(self):
        self.assertEqual(Role.PUSH_BUTTON, "push button")
        self.assertEqual(Role.COMBO_BOX, "combo box")

    def test_grouped_role_tuples(self):
        self.assertIn(Role.DIALOG, Role.WINDOW_ROLES)
        self.assertIn(Role.PASSWORD_TEXT, Role.TEXT_ROLES)
        self.assertIn(Role.COMBO_BOX, Role.CHOICE_ROLES)

    def test_role_is_exported_from_the_package(self):
        self.assertIs(pyguitest.Role, Role)


class TestBackendOptions(unittest.TestCase):
    """connect(backend_options=...) reaches the named backend's constructor."""

    def setUp(self):
        from pyguitest import backends

        self.backends = backends
        self.seen = {}

        def factory(environment, **options):
            self.seen.update(options)
            return FakeBackend()

        backends.register(factory, "optiontest", priority=1, opt_in=True)
        self.addCleanup(
            lambda: backends._REGISTRY.remove(
                next(r for r in backends._REGISTRY if r[1] == "optiontest")
            )
        )

    def test_options_reach_the_named_factory(self):
        self.backends.select(None, "optiontest", {"persist_mode": 2})
        self.assertEqual(self.seen, {"persist_mode": 2})

    def test_no_options_still_calls_the_factory_plainly(self):
        self.backends.select(None, "optiontest")
        self.assertEqual(self.seen, {})


class TestTierOneAlwaysAvailable(unittest.TestCase):
    """Regression from a live run: a real backend hid the tier-1 capabilities.

    Session implements process launch and timing itself, so they must be
    reported regardless of which backend was selected -- previously they showed
    as unsupported while run_app() worked perfectly.
    """

    def test_reported_even_when_the_backend_omits_them(self):
        gui = session()
        self.assertNotIn(Capability.PROCESS_LAUNCH, gui.backend.capabilities)
        self.assertTrue(gui.supports(Capability.PROCESS_LAUNCH))
        self.assertTrue(gui.supports(Capability.TIMING))

    def test_and_they_actually_work(self):
        self.assertEqual(session().run_app([sys.executable, "-c", ""]).returncode, 0)

    def test_require_accepts_them(self):
        session().require(Capability.PROCESS_LAUNCH, Capability.TIMING)

    def test_capabilities_is_the_union_not_a_replacement(self):
        gui = session()
        self.assertIn(Capability.ELEMENT_TREE, gui.capabilities)
        self.assertIn(Capability.PROCESS_LAUNCH, gui.capabilities)


class TestPublicExports(unittest.TestCase):
    def test_element_not_found_is_in_all(self):
        # Regression: raised by five Session methods and imported directly
        # in examples/03_widgets.py, but omitted from __all__ while its five
        # sibling exceptions were listed.
        self.assertIn("ElementNotFound", pyguitest.__all__)

    def test_the_two_raised_from_real_paths_are_in_all_too(self):
        # The same omission, found by checking __all__ against the pages
        # that describe it: docs/api.md builds its Exceptions table from
        # __all__, so a public exception left out of it is not only
        # unimportable from the package root, it is undocumentable -- absent
        # from the page headed "every public name in pyguitest".
        #
        # ElementNotActionable is what Element.click() raises through atspi,
        # uia and the coordinate fallback, and is the type a caller catches
        # to tell "here, but it cannot be pressed" apart from
        # ElementNotFound's "not here". PortalTimeout is raised by the portal
        # request path when an accepted call is never answered.
        self.assertIn("ElementNotActionable", pyguitest.__all__)
        self.assertIn("PortalTimeout", pyguitest.__all__)

    def test_every_exception_in_errors_is_exported(self):
        """The invariant behind the three hand-written cases above.

        Those name `ElementNotFound`, `ElementNotActionable` and
        `PortalTimeout` because each was found missing one at a time. Naming
        them is what let the *next* one through: `CaptureRegionUnsupported`
        was raised by `cosmic` and caught only inside `CompositeBackend`, so
        a session built on that backend alone propagated it to a caller who
        could neither import it nor catch it as `CapabilityUnsupported`,
        since it descends straight from `PyGUITestError`. Measured on the
        COSMIC box: `cosmic` is not itself nameable, but
        `connect(backend="windows")` there returns a bare `CosmicBackend`
        rather than a composite, so nothing sits above it to catch. It was
        also absent from docs/api.md, which builds its Exceptions table from
        `__all__`.

        So this asks the question generically instead: anything in
        `pyguitest.errors` that a caller can be handed is a name a caller
        can reach.
        """
        import inspect

        from pyguitest import errors

        defined_here = {
            name
            for name, obj in vars(errors).items()
            if not name.startswith("_")
            and inspect.isclass(obj)
            and issubclass(obj, BaseException)
            and obj.__module__ == errors.__name__
        }
        self.assertTrue(defined_here, "found no exceptions to check")
        missing = sorted(defined_here - set(pyguitest.__all__))
        self.assertEqual(
            missing,
            [],
            f"raised by the package but unimportable from it: {missing}",
        )

    def test_every_warning_the_package_emits_is_exported(self):
        """A warning category is only useful if a caller can name it.

        The same invariant as above, for the half that is not an error.
        `CaptureFallbackWarning` and `KeymapWarning` are both described in
        `docs/install.md` as things a reader will see, and both carry
        something a suite would want to escalate -- a capture tool that is
        installed and broken, and text that will not survive the session's
        keyboard layout. Doing that means `simplefilter("error", ...)` or
        `-W error::...`, which needs the class; before this they lived in
        `backends.composite` and `backends.input`, reachable only by
        importing a backend module directly.

        A warning genuinely internal to the package should be named with a
        leading underscore rather than left out of `__all__`.
        """
        import importlib
        import inspect
        import pkgutil
        import warnings as _warnings

        import pyguitest.backends as backends_pkg

        found = {}
        for mod_info in pkgutil.walk_packages(
            backends_pkg.__path__, backends_pkg.__name__ + "."
        ):
            try:
                mod = importlib.import_module(mod_info.name)
            except Exception:  # noqa: BLE001,S112 - a backend whose deps are absent
                continue
            for name, obj in vars(mod).items():
                if (
                    not name.startswith("_")
                    and inspect.isclass(obj)
                    and issubclass(obj, Warning)
                    and obj.__module__ == mod.__name__
                ):
                    found[name] = mod_info.name
        self.assertTrue(found, "found no warning categories to check")
        missing = sorted(set(found) - set(pyguitest.__all__))
        self.assertEqual(
            missing,
            [],
            f"emitted by the package but unimportable from it: "
            f"{ {n: found[n] for n in missing} }",
        )
        # And the point of exporting them: escalation has to actually work.
        with _warnings.catch_warnings():
            _warnings.simplefilter("error", pyguitest.KeymapWarning)
            with self.assertRaises(pyguitest.KeymapWarning):
                _warnings.warn("layout", pyguitest.KeymapWarning, stacklevel=1)

    def test_both_stay_catchable_as_pyguitesterror(self):
        # Why those two are worth exporting rather than being documented as
        # internal detail: an existing `except PyGUITestError` has to keep
        # catching them, and the reference's Exceptions table has to keep
        # being the complete list a reader can trust.
        for cls in (ElementNotActionable, PortalTimeout):
            with self.subTest(cls=cls.__name__):
                self.assertTrue(issubclass(cls, PyGUITestError))


class TestScreenshot(unittest.TestCase):
    """Session.screenshot: the caller-invoked capture."""

    def setUp(self):
        self.backend = FakeImageBackend()
        self.gui = pyguitest.Session(self.backend, pyguitest.detect())

    def _tempname(self):
        descriptor, path = tempfile.mkstemp(suffix=".png")
        os.close(descriptor)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        return path

    def test_no_arguments_captures_the_whole_desktop(self):
        path = self.gui.screenshot()
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        self.assertEqual(self.backend.capture_calls, [{"window": None, "region": None}])

    def test_a_path_is_passed_through_and_returned(self):
        path = self._tempname()
        self.assertEqual(self.gui.screenshot(path=path), path)

    def test_a_window_is_passed_to_the_backend(self):
        window = Window("a", self.backend, title="Editor")
        self.gui.screenshot(path=self._tempname(), window=window)
        self.assertEqual(self.backend.capture_calls[0]["window"], window)

    def test_a_region_is_passed_to_the_backend(self):
        self.gui.screenshot(path=self._tempname(), region=(1, 2, 3, 4))
        self.assertEqual(self.backend.capture_calls[0]["region"], (1, 2, 3, 4))


class TestCaptureOnFailure(unittest.TestCase):
    """The automatic capture: a screenshot of the moment a test failed.

    Taking it afterwards is too late -- by then the app under test has been
    torn down -- so it has to happen while the exception is still
    propagating, which is the whole reason this is a context manager and not
    a call the caller makes in an except: block.
    """

    def setUp(self):
        self.backend = FakeImageBackend()
        self.gui = pyguitest.Session(self.backend, pyguitest.detect())
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        for name in os.listdir(self.directory):
            os.unlink(os.path.join(self.directory, name))
        os.rmdir(self.directory)

    def test_nothing_is_captured_when_the_block_succeeds(self):
        with self.gui.capture_on_failure(self.directory):
            pass
        self.assertEqual(self.backend.capture_calls, [])
        self.assertEqual(os.listdir(self.directory), [])

    def test_a_skip_or_an_interrupt_is_not_a_failure(self):
        for error in (unittest.SkipTest("not here"), KeyboardInterrupt()):
            with self.subTest(error=error):
                with self.assertRaises(type(error)):
                    with self.gui.capture_on_failure(self.directory):
                        raise error
                self.assertEqual(self.backend.capture_calls, [])
                self.assertEqual(os.listdir(self.directory), [])

    def test_a_failure_captures_and_re_raises_the_original(self):
        with self.assertRaises(ValueError) as caught:
            with self.gui.capture_on_failure(self.directory):
                raise ValueError("the button was not there")
        self.assertEqual(str(caught.exception), "the button was not there")
        self.assertEqual(len(self.backend.capture_calls), 1)

    def test_the_path_is_attached_to_the_exception(self):
        # So a test runner that prints the exception can lead the reader to
        # the image, rather than the image being written somewhere nobody
        # is told about.
        with self.assertRaises(ValueError) as caught:
            with self.gui.capture_on_failure(self.directory):
                raise ValueError("nope")
        self.assertTrue(os.path.exists(caught.exception.screenshot))
        self.assertTrue(caught.exception.screenshot.endswith(".png"))

    def test_the_file_is_named_after_the_failure_by_default(self):
        with self.assertRaises(KeyError):
            with self.gui.capture_on_failure(self.directory):
                raise KeyError("missing")
        self.assertTrue(os.listdir(self.directory)[0].startswith("KeyError-"))

    def test_an_explicit_name_is_used_instead(self):
        with self.assertRaises(ValueError):
            with self.gui.capture_on_failure(self.directory, name="save-dialog"):
                raise ValueError("nope")
        self.assertTrue(os.listdir(self.directory)[0].startswith("save-dialog-"))

    def test_repeated_failures_do_not_overwrite_each_other(self):
        # A parameterized suite failing the same assertion in several cases
        # would otherwise leave only the last image. Asserted on *distinct*
        # destination paths, not call count: the pre-serial naming
        # (stem-stamp-pid, one-second resolution) handed all three failures
        # the same filename within a second, and counting capture() calls
        # could not see the collision.
        for _ in range(3):
            with self.assertRaises(ValueError):
                with self.gui.capture_on_failure(self.directory, name="same"):
                    raise ValueError("nope")
        self.assertEqual(len(self.backend.captured_paths), 3)
        self.assertEqual(len(set(self.backend.captured_paths)), 3)

    def test_the_directory_is_created_if_it_does_not_exist(self):
        nested = os.path.join(self.directory, "artifacts", "run-1")
        with self.assertRaises(ValueError):
            with self.gui.capture_on_failure(nested):
                raise ValueError("nope")
        self.assertTrue(os.path.isdir(nested))
        for name in os.listdir(nested):
            os.unlink(os.path.join(nested, name))
        os.rmdir(nested)
        os.rmdir(os.path.dirname(nested))

    def test_the_environment_variable_is_the_default_directory(self):
        target = os.path.join(self.directory, "from-env")
        with mock.patch.dict(os.environ, {"PYGUITEST_SCREENSHOT_DIR": target}):
            with self.assertRaises(ValueError):
                with self.gui.capture_on_failure():
                    raise ValueError("nope")
        # Two artifacts land here: the screenshot, and -focused.json --
        # focused() answers None rather than raising on this backend, which
        # serves no element tree, so that attempt succeeds and records "no
        # focused element" instead of an error.
        self.assertEqual(len(os.listdir(target)), 2)
        for name in os.listdir(target):
            os.unlink(os.path.join(target, name))
        os.rmdir(target)

    def test_a_window_narrows_the_capture(self):
        window = Window("a", self.backend, title="Editor")
        with self.assertRaises(ValueError):
            with self.gui.capture_on_failure(self.directory, window=window):
                raise ValueError("nope")
        self.assertEqual(self.backend.capture_calls[0]["window"], window)

    def test_a_failing_capture_never_replaces_the_failure_it_documents(self):
        # The important one. A session with no capture backend, an
        # unwritable directory, a display already gone -- none of it is
        # more important than the exception being reported, and all of it
        # happens in the field.
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        with self.assertRaises(ValueError) as caught:
            with gui.capture_on_failure(self.directory):
                raise ValueError("the real problem")
        self.assertEqual(str(caught.exception), "the real problem")
        self.assertIsNone(caught.exception.screenshot)
        self.assertIsInstance(caught.exception.screenshot_error, Exception)

    def test_accessibility_tree_is_captured_when_elements_are_supported(self):
        # FakeBackend has ELEMENT_TREE but no capture backend -- the
        # opposite coverage from FakeImageBackend above, together showing
        # each artifact really is attempted independently of the others.
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        with self.assertRaises(ValueError) as caught:
            with gui.capture_on_failure(self.directory):
                raise ValueError("nope")
        self.assertIsNotNone(caught.exception.accessibility_tree)
        self.assertTrue(os.path.exists(caught.exception.accessibility_tree))
        with open(caught.exception.accessibility_tree) as handle:
            tree = json.load(handle)
        self.assertIsInstance(tree, list)

    def test_active_window_error_is_recorded_when_unsupported(self):
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        with self.assertRaises(ValueError) as caught:
            with gui.capture_on_failure(self.directory):
                raise ValueError("nope")
        self.assertIsNone(caught.exception.active_window)
        self.assertIsInstance(caught.exception.active_window_error, Exception)

    def test_focused_element_is_written_even_when_nothing_is_focused(self):
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        with self.assertRaises(ValueError) as caught:
            with gui.capture_on_failure(self.directory):
                raise ValueError("nope")
        self.assertIsNotNone(caught.exception.focused_element)
        with open(caught.exception.focused_element) as handle:
            self.assertIsNone(json.load(handle))

    def test_focused_element_names_the_focused_element(self):
        backend = FakeBackend()
        backend.elements[2].focused = True  # "Name"
        gui = pyguitest.Session(backend, pyguitest.detect())
        with self.assertRaises(ValueError) as caught:
            with gui.capture_on_failure(self.directory):
                raise ValueError("nope")
        with open(caught.exception.focused_element) as handle:
            self.assertEqual(json.load(handle)["name"], "Name")

    def test_one_failing_artifact_does_not_block_the_others(self):
        # FakeBackend: no capture backend (screenshot fails) but ELEMENT_TREE
        # is present (tree and focused_element succeed).
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        with self.assertRaises(ValueError) as caught:
            with gui.capture_on_failure(self.directory):
                raise ValueError("nope")
        self.assertIsNone(caught.exception.screenshot)
        self.assertIsNotNone(caught.exception.accessibility_tree)
        self.assertIsNotNone(caught.exception.focused_element)


class TestRequireVersion(unittest.TestCase):
    """require_version(): a travelling script's floor on the package itself.

    A generated or shared script states the release it was checked against
    and an older install fails at that line, naming both versions, rather
    than mid-run with an AttributeError on an API the release lacks.
    """

    def test_the_installed_version_satisfies_itself(self):
        pyguitest.require_version(pyguitest.__version__)

    def test_a_shorter_floor_accepts_any_patch_of_that_minor(self):
        major, minor, _patch = pyguitest.__version__.split(".")
        pyguitest.require_version(f"{major}.{minor}")

    def test_an_older_floor_passes_because_it_is_a_floor_not_a_pin(self):
        pyguitest.require_version("0.1")

    def test_a_newer_floor_raises_naming_both_versions(self):
        with self.assertRaises(pyguitest.VersionTooOld) as caught:
            pyguitest.require_version("999.0")
        self.assertIn("999.0", str(caught.exception))
        self.assertIn(pyguitest.__version__, str(caught.exception))
        self.assertEqual(caught.exception.minimum, "999.0")
        self.assertEqual(caught.exception.installed, pyguitest.__version__)

    def test_a_newer_patch_of_the_same_minor_raises(self):
        major, minor, patch = (int(n) for n in pyguitest.__version__.split("."))
        with self.assertRaises(pyguitest.VersionTooOld):
            pyguitest.require_version(f"{major}.{minor}.{patch + 1}")

    def test_comparison_is_numeric_not_lexicographic(self):
        # "0.9" > "0.17" as strings; as releases 0.9 is the older one and
        # must pass against any 0.10+.
        pyguitest.require_version("0.9")

    def test_garbage_is_a_value_error_not_a_version_failure(self):
        with self.assertRaises(ValueError):
            pyguitest.require_version("latest")

    def test_the_session_method_is_the_same_check(self):
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        gui.require_version(pyguitest.__version__)
        with self.assertRaises(pyguitest.VersionTooOld):
            gui.require_version("999.0")

    def test_the_error_and_function_are_public_exports(self):
        self.assertIn("require_version", pyguitest.__all__)
        self.assertIn("VersionTooOld", pyguitest.__all__)


class TestArgumentValidation(unittest.TestCase):
    """The guards that refuse a nonsensical argument before acting on it.

    Each of these is documented on the call it belongs to and none of them
    had a test. Argument validation is the easiest thing to delete by
    accident during a refactor and the hardest to notice gone: the call
    still works for every sane input, and the insane one silently becomes a
    negative sleep, an unfiltered window list, or a key named "-1".
    """

    def test_an_unknown_click_route_is_refused_on_assignment(self):
        """Not on the first element click that happens to take the default.

        Which is the whole reason `click_via` is a property: a misspelling
        used to surface from `resolve_click_route`, a long way from the
        line that wrote it.
        """
        gui = session()
        for route in ("pointr", "", "ACTION", "both"):
            with self.subTest(route=route):
                with self.assertRaises(ValueError) as caught:
                    gui.click_via = route
                self.assertIn("unknown click route", str(caught.exception))
        self.assertEqual(gui.click_via, "auto")

    def test_every_documented_click_route_is_accepted(self):
        gui = session()
        for route in ("action", "pointer", "auto"):
            with self.subTest(route=route):
                gui.click_via = route
                self.assertEqual(gui.click_via, route)

    def test_glide_refuses_a_negative_duration_and_a_dead_rate(self):
        gui = session()
        with self.assertRaises(ValueError):
            gui.glide(10, 10, duration=-1)
        for rate in (0, -5):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):
                    gui.glide(10, 10, rate=rate)

    def test_drag_refuses_a_negative_settle(self):
        gui = session()
        with self.assertRaises(ValueError):
            gui.drag((0, 0), (5, 5), settle=-1)

    def test_find_windows_refuses_to_match_everything(self):
        """An unfiltered call would be `windows()` wearing a filter's name."""
        gui = session()
        with self.assertRaises(ValueError) as caught:
            gui.find_windows()
        self.assertIn("title", str(caught.exception))

    def test_elements_refuses_a_window_as_a_container(self):
        """`within=` takes an Element; a Window has a different lookup.

        A TypeError rather than a silent empty result, because a Window is
        exactly the thing a caller reaches for first and
        `window_element(window)` is the answer.
        """
        gui = session()
        window = pyguitest.Window(handle=1, backend=gui.backend)
        with self.assertRaises(TypeError) as caught:
            gui.elements(within=window)
        self.assertIn("window_element", str(caught.exception))


class TestExpectTimeoutDefaults(unittest.TestCase):
    """The two `expect_*` default deadlines, which differ on purpose.

    `expect_element` and `expect_window` wrap `wait_*` calls and inherit
    their `timeout=None` means-forever contract; the six state-checking
    expectations default to five seconds. That asymmetry is the likeliest
    beginner trap in the library -- an element that never appears hangs a
    run where a value that never settles fails -- and it is now written
    down in both docstrings and in the reference's Expectations blurb.
    Nothing pinned it, so "tidying" the signatures would have silently
    falsified all three.
    """

    WAIT_FOREVER = ("expect_element", "expect_window")
    FIVE_SECONDS = (
        "expect_text",
        "expect_value",
        "expect_checked",
        "expect_enabled",
        "expect_disabled",
        "expect_showing",
    )

    def default_timeout(self, name):
        import inspect as inspect_module

        parameter = inspect_module.signature(
            getattr(pyguitest.Session, name)
        ).parameters.get("timeout")
        self.assertIsNotNone(parameter, f"{name} has no timeout parameter")
        return parameter.default

    def test_the_element_and_window_expectations_wait_forever(self):
        for name in self.WAIT_FOREVER:
            with self.subTest(call=name):
                self.assertIsNone(
                    self.default_timeout(name),
                    f"{name} is documented as waiting indefinitely by "
                    "default, matching the wait_* call it wraps",
                )

    def test_the_state_expectations_default_to_five_seconds(self):
        for name in self.FIVE_SECONDS:
            with self.subTest(call=name):
                self.assertEqual(
                    self.default_timeout(name),
                    5.0,
                    f"{name} is documented as giving up after five seconds",
                )

    def test_both_groups_are_documented_as_differing(self):
        """The asymmetry has to stay written down wherever it is stated."""
        import inspect as inspect_module

        for name in self.WAIT_FOREVER:
            doc = inspect_module.getdoc(getattr(pyguitest.Session, name)) or ""
            with self.subTest(call=name):
                self.assertIn("wait for as long", doc)


class TestAFailedLookupNamesEveryFilter(unittest.TestCase):
    """`Session._locator_text`, which is what ElementNotFound says it wanted.

    Only `role` and `name` used to be reported, so a `predicate=`-only
    lookup produced the dangling "no element with ", and a state filter was
    invisible: `element(role="check box", name="Enable", enabled=True)`
    against a present-but-disabled box said "no element with role='check
    box', name='Enable'" -- "it isn't there" about something that is there
    and disabled.
    """

    def text(self, **filters):
        return pyguitest.Session._locator_text(**filters)

    def test_every_filter_is_named(self):
        self.assertEqual(
            self.text(role="check box", name="Enable", enabled=True),
            "role='check box', name='Enable', enabled=True",
        )

    def test_a_predicate_only_lookup_says_so(self):
        self.assertEqual(self.text(predicate=lambda node: True), "predicate=<given>")

    def test_a_state_filter_alone_is_named(self):
        self.assertEqual(self.text(visible=False), "visible=False")

    def test_an_empty_string_is_a_filter_not_an_omission(self):
        """`_build_predicate` filters on `name is not None`, so "" is a search.

        Reported by truthiness it vanished, and the message read "no element
        with no filters given" -- which describes a different call, and sends
        the reader looking for a bug in their filters rather than at the
        empty variable they passed.
        """
        self.assertEqual(self.text(name=""), "name=''")
        self.assertEqual(self.text(description=""), "description=''")

    def test_an_empty_role_sequence_is_not_no_role(self):
        # A role group with nothing in it matches nothing, where role=None
        # matches any role. The two must not read the same.
        self.assertEqual(self.text(role=()), "role=()")

    def test_no_filters_at_all_says_that(self):
        self.assertEqual(self.text(), "no filters given")

    def test_a_scope_is_described_rather_than_repred(self):
        within = mock.Mock()
        within.role, within.name = "dialog", "Preferences"
        self.assertEqual(
            self.text(name="Save", within=within),
            "name='Save', within=<element 'dialog' 'Preferences'>",
        )

    def test_a_scope_that_has_gone_does_not_break_the_message(self):
        # This runs on a failure path, where the element a caller scoped to
        # may itself be dead -- reading its role can raise.
        within = mock.Mock()
        type(within).role = mock.PropertyMock(side_effect=RuntimeError("gone"))
        self.assertEqual(
            self.text(name="Save", within=within), "name='Save', within=<element>"
        )


class TestConnectReleasesWhatItBuilt(unittest.TestCase):
    def test_a_misspelled_session_keyword_closes_the_backend(self):
        built = mock.Mock()
        with mock.patch.object(pyguitest.backends, "select", return_value=built):
            with self.assertRaises(TypeError):
                pyguitest.connect(event_dealy=0.1)
        built.close.assert_called_once_with()


class TestTypedTextPaysTheEventDelay(unittest.TestCase):
    """As every other input call does, and once, however long the text is."""

    def test_the_delay_follows_the_text(self):
        backend = mock.Mock(spec=GUIBackend)
        sent = []
        backend.type_text.side_effect = lambda text, delay: sent.append(text)
        gui = pyguitest.Session(backend, pyguitest.detect(), event_delay=0.15)
        with mock.patch.object(pyguitest.time, "sleep", sent.append):
            gui.type_text("hello")
        self.assertEqual(sent, ["hello", 0.15])


class TestWindowElementCanWait(unittest.TestCase):
    def _gui(self, *answers):
        gui = pyguitest.Session(FakeBackend(), pyguitest.detect())
        looks = iter(answers)

        def look(title):
            answer = next(looks)
            if answer is None:
                raise WindowNotFound(f"no window with a title matching {title!r}")
            return answer

        gui._window_element = look
        return gui

    def test_it_looks_once_unless_told_to_wait(self):
        with self.assertRaises(WindowNotFound):
            self._gui(None, "late").window_element("Report")

    def test_a_title_that_arrives_in_time_is_found(self):
        gui = self._gui(None, None, "late")
        found = gui.window_element("Report", timeout=5, interval=0.001)
        self.assertEqual(found, "late")

    def test_one_that_does_not_says_how_long_it_waited(self):
        gui = self._gui(*[None] * 1000)
        with self.assertRaises(WindowNotFound) as caught:
            gui.window_element("Report", timeout=0.05, interval=0.01)
        self.assertIn("within 0.05s", str(caught.exception))


class TestModifiersKeepTheirPlaceOnKWin(unittest.TestCase):
    """KWin delivers keys through its input method, and modifiers directly."""

    def run_keys(self, drive, *, compositor=Compositor.KWIN, wayland="wayland-0"):
        """What `drive(gui)` sent, with every sleep listed where it fell."""
        sent, now = [], [100.0]
        backend = mock.Mock(spec=GUIBackend)
        backend.press_key.side_effect = lambda key: sent.append(f"+{key}")
        backend.release_key.side_effect = lambda key: sent.append(f"-{key}")
        backend.type_text.side_effect = lambda text, delay: sent.append(text)

        def sleep(seconds):
            sent.append(round(seconds, 3))
            now[0] += seconds

        environment = Environment(
            SessionType.WAYLAND if wayland else SessionType.X11,
            compositor,
            wayland_display=wayland,
        )
        gui = pyguitest.Session(backend, environment)
        with (
            mock.patch.object(pyguitest.time, "monotonic", lambda: now[0]),
            mock.patch.object(pyguitest.time, "sleep", sleep),
        ):
            drive(gui)
        return sent

    def test_a_modifier_waits_for_the_text_before_it(self):
        def drive(gui):
            gui.type_text("hello")
            gui.press_key("Control_L")

        self.assertEqual(self.run_keys(drive), ["hello", 0.03, "+Control_L"])

    def test_a_modifier_is_not_let_go_before_its_key_has_landed(self):
        def drive(gui):
            gui.press_key("LEFTCTRL")
            gui.tap_key("a")
            gui.release_key("LEFTCTRL")

        self.assertEqual(
            self.run_keys(drive), ["+LEFTCTRL", "+a", "-a", 0.03, "-LEFTCTRL"]
        )

    def test_time_already_passed_counts(self):
        def drive(gui):
            gui.type_text("hello")
            gui.wait(0.02)
            gui.press_key("Shift_L")
            gui.press_key("Control_L")

        self.assertEqual(
            self.run_keys(drive),
            ["hello", 0.02, 0.01, "+Shift_L", "+Control_L"],
        )

    def test_ordinary_keys_never_wait(self):
        def drive(gui):
            gui.type_text("hello")
            gui.tap_key("Return")
            gui.type_text("there")

        self.assertEqual(self.run_keys(drive), ["hello", "+Return", "-Return", "there"])

    def test_no_other_desktop_waits(self):
        def drive(gui):
            gui.type_text("hello")
            gui.press_key("Control_L")

        for compositor, wayland in (
            (Compositor.MUTTER, "wayland-0"),
            (Compositor.COSMIC, "wayland-1"),
            (Compositor.KWIN, ""),
        ):
            with self.subTest(compositor=compositor, wayland=wayland):
                self.assertEqual(
                    self.run_keys(drive, compositor=compositor, wayland=wayland),
                    ["hello", "+Control_L"],
                )

    def test_every_transport_names_its_modifiers_recognizably(self):
        from pyguitest.backends import input as tools
        from pyguitest.backends.uinput import UinputBackend

        tables = {
            "keysyms": GUIBackend.MODIFIER_KEYS,
            "evdev": UinputBackend.MODIFIER_KEYS,
            "ydotool": tools._YDOTOOL_MODIFIER_KEYS,
        }
        for name, table in tables.items():
            for symbol, key in table.items():
                with self.subTest(transport=name, symbol=symbol):
                    self.assertTrue(pyguitest._MODIFIER_KEY.fullmatch(key), key)
        for key in ("a", "1", "9", "Return", "F4", "Left", "Alternate", "Menu"):
            with self.subTest(key=key):
                self.assertFalse(pyguitest._MODIFIER_KEY.fullmatch(key))


if __name__ == "__main__":
    unittest.main()
