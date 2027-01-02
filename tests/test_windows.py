"""Compositor IPC backends, tested against recorded output.

The risk here is parsing, not subprocess: sway nests views inside layout
containers that must not be mistaken for windows, and Hyprland reports geometry
as separate `at` and `size` pairs, and niri reports a position relative to the
workspace view rather than the screen.
"""

import json
import subprocess
import time
import unittest
from unittest import mock

from pyguitest.backends.base import Window
from pyguitest.backends.windows import (
    HyprlandBackend,
    NiriBackend,
    SwayBackend,
    for_compositor,
    for_tool,
)
from pyguitest.capabilities import Capability
from pyguitest.errors import CapabilityUnsupported, PyGUITestError, WindowNotFound
from pyguitest.session import Compositor

SWAY_TREE = {
    "id": 1,
    "name": "root",
    "nodes": [
        {
            "id": 2,
            "name": "HDMI-1",
            "nodes": [
                {
                    "id": 5,
                    "name": None,
                    "nodes": [  # a split container, not a window
                        {
                            "id": 7,
                            "name": "vim",
                            "app_id": "foot",
                            "pid": 123,
                            "focused": True,
                            "rect": {"x": 0, "y": 0, "width": 960, "height": 1080},
                        },
                        {
                            "id": 8,
                            "name": "Firefox",
                            "app_id": "firefox",
                            "pid": 456,
                            "focused": False,
                            "rect": {"x": 960, "y": 0, "width": 960, "height": 1080},
                        },
                    ],
                },
            ],
            "floating_nodes": [],
        },
    ],
    "floating_nodes": [],
}

SWAY_OUTPUTS = [
    {
        "name": "HDMI-1",
        "scale": 1.0,
        "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
    },
    {
        "name": "DP-2",
        "scale": 2.0,
        "rect": {"x": 1920, "y": 0, "width": 2560, "height": 1440},
    },
]

HYPR_CLIENTS = [
    {
        "address": "0x55a1",
        "title": "vim",
        "class": "foot",
        "pid": 123,
        "at": [0, 0],
        "size": [960, 1080],
    },
    {
        "address": "0x55b2",
        "title": "Firefox",
        "class": "firefox",
        "pid": 456,
        "at": [960, 0],
        "size": [960, 1080],
    },
]


class FakeSway:
    """Stands in for a sway IPC transport.

    `calls` records what was asked of it, in order. That matters for one
    question in particular: a subscription has to be established *before*
    the existing-window scan a `wait_for_window` does, or a window opening
    between the two is in neither answer -- so `subscribe` is a plain
    method that returns a generator, exactly as `ipc.SwaySocket.subscribe`
    is, rather than a generator itself whose body would not run until the
    first `next()`.
    """

    def __init__(self, tree=None, outputs=None, events=(), trees=None):
        self.tree = tree if tree is not None else SWAY_TREE
        # `trees` is the one thing a single tree cannot express: two reads
        # of the window list answering differently, because a window opened
        # or closed between them. Each get_tree() takes the next; the last
        # one stays, so a test only lists the reads that differ.
        self._trees = list(trees) if trees is not None else []
        self.outputs = outputs if outputs is not None else SWAY_OUTPUTS
        self.events = list(events)
        self.commands = []
        self.calls = []
        self.tree_deadlines = []
        # Every payload stream this fake handed out, kept -- for the reason
        # FakeNiri keeps its own: `subscriptions[-1].closed` is how a test
        # asks whether the backend released the subscription, and holding
        # the reference is what makes the question meaningful at all.
        self.subscriptions = []

    def get_tree(self, deadline=None):
        self.calls.append("get_tree")
        # Kept so a test can ask whether the caller's budget reached the
        # transport at all: the liveness check is documented as capped at
        # the remaining wait, and only the value arriving here shows it.
        self.tree_deadlines.append(deadline)
        if self._trees:
            self.tree = self._trees.pop(0)
        return self.tree

    def get_outputs(self):
        self.calls.append("get_outputs")
        return self.outputs

    def run_command(self, command):
        self.commands.append(command)
        # Per-command success flags are what sway really answers; `reply`
        # lets a test hand back a refusal or the CLI transport's text.
        return getattr(self, "reply", [])

    def subscribe(self, events=("window",), deadline=None):
        self.calls.append("subscribe")
        stream = _EventStream(self.events)
        self.subscriptions.append(stream)
        return stream

    def close(self):
        pass


def _sway_event(change, handle, name):
    """One sway window event payload, framed the way sway frames them."""
    return {
        "change": change,
        "container": {"id": handle, "name": name, "app_id": "gedit", "pid": 900},
    }


def _sway_view(handle, name):
    """One sway tree node for a window, enough for windows() and geometry()."""
    return {
        "id": handle,
        "name": name,
        "app_id": "gedit",
        "pid": 900,
        "focused": False,
        "rect": {"x": 0, "y": 0, "width": 640, "height": 480},
    }


def _sway_tree_plus(*views):
    """SWAY_TREE with `views` floating on its output."""
    output = {**SWAY_TREE["nodes"][0], "floating_nodes": list(views)}
    return {**SWAY_TREE, "nodes": [output]}


class FakeHyprland:
    def __init__(self, clients=None, active_workspace_id=7):
        self._clients = clients if clients is not None else HYPR_CLIENTS
        self._active_workspace_id = active_workspace_id
        self.dispatched = []

    def clients(self):
        return self._clients

    def active_window(self):
        return self._clients[0]

    def monitors(self):
        return [{"name": "DP-1", "width": 2560, "height": 1440, "scale": 1.0}]

    def active_workspace(self):
        return {"id": self._active_workspace_id}

    def dispatch(self, command):
        self.dispatched.append(command)
        return "ok"

    def close(self):
        pass


class FakeHyprlandLua(FakeHyprland):
    """A Hyprland that parses dispatches as Lua and rejects the old syntax.

    The reply is the daemon's own, verbatim from Omarchy running Hyprland
    0.56.2, because what the backend keys off is this text rather than any
    version number.
    """

    REFUSAL = (
        'error: [string "return hl.dispatch(focuswindow address:0x6284..."]:1: '
        "')' expected near 'address'\n\n \u2192 Note: dispatch in lua is a "
        "shorthand for hl.dispatch(...), your syntax might need to be updated."
    )

    reply = "ok"

    def dispatch(self, command):
        self.dispatched.append(command)
        if command.startswith("hl.dsp."):
            return self.reply
        return self.REFUSAL


NIRI_WINDOWS = [
    {
        "id": 7,
        "title": "vim",
        "app_id": "foot",
        "pid": 123,
        "workspace_id": 1,
        "is_focused": True,
        "is_floating": False,
        "layout": {
            "pos_in_scrolling_layout": [0, 0],
            "tile_size": [960.0, 1080.0],
            "window_size": [960, 1060],
            "tile_pos_in_workspace_view": [0.0, 0.0],
            "window_offset_in_tile": [0.0, 20.0],
        },
    },
    {
        "id": 8,
        "title": "Firefox",
        "app_id": "firefox",
        "pid": 456,
        # On the second output, so its rectangle is offset by that output's
        # logical origin rather than starting at zero.
        "workspace_id": 2,
        "is_focused": False,
        "is_floating": False,
        "layout": {
            "pos_in_scrolling_layout": [1, 0],
            "tile_size": [960.0, 1080.0],
            "window_size": [960, 1080],
            "tile_pos_in_workspace_view": [0.0, 0.0],
            "window_offset_in_tile": [0.0, 0.0],
        },
    },
    {
        # Scrolled out of view: niri reports no position for it at all.
        "id": 9,
        "title": "Offscreen",
        "app_id": "offscreen",
        "pid": 789,
        "workspace_id": 1,
        "is_focused": False,
        "is_floating": False,
        "layout": {
            "pos_in_scrolling_layout": [2, 0],
            "tile_size": [960.0, 1080.0],
            "window_size": [960, 1080],
            "tile_pos_in_workspace_view": None,
            "window_offset_in_tile": [0.0, 0.0],
        },
    },
]

NIRI_OUTPUTS = {
    "HDMI-1": {
        "name": "HDMI-1",
        "logical": {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0},
    },
    "DP-2": {
        "name": "DP-2",
        "logical": {"x": 1920, "y": 0, "width": 2560, "height": 1440, "scale": 2.0},
    },
    "eDP-1": {"name": "eDP-1", "logical": None},  # disabled output
}

NIRI_WORKSPACES = [
    {"id": 1, "idx": 1, "output": "HDMI-1", "is_active": True},
    {"id": 2, "idx": 2, "output": "DP-2", "is_active": True},
]


class _EventStream:
    """One event stream a fake transport handed out, and whether it closed.

    An object rather than a generator, for one reason: a generator cannot
    carry the flag (no attribute assignment), and the flag is the whole
    point. Offers exactly what `NiriBackend._changes` and
    `SwayBackend._window_event_stream` ask of a stream -- iteration and
    `close()` -- which is what both real transports provide, each
    releasing a socket or a subprocess from the `finally` that `close()`
    reaches.
    """

    def __init__(self, items):
        self.closed = False
        self._items = iter(items)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._items)

    def close(self):
        self.closed = True


class FakeNiri:
    """Stands in for a niri IPC transport."""

    def __init__(self, windows=None, outputs=None, workspaces=None, events=()):
        self._windows = windows if windows is not None else NIRI_WINDOWS
        self._outputs = outputs if outputs is not None else NIRI_OUTPUTS
        self._workspaces = workspaces if workspaces is not None else NIRI_WORKSPACES
        self.events = list(events)
        self.actions = []
        # Every stream this fake has handed out, kept. Two things need
        # that: `streams[-1].closed` says whether the backend released the
        # subscription, and holding the reference is what makes the
        # question meaningful -- with nothing keeping it alive, CPython's
        # reference counting runs the generator's `finally` the moment the
        # backend drops it, so a test could not tell a deliberate close
        # from a collection. A real niri socket is held by the daemon at
        # the other end just as stubbornly.
        self.streams = []

    def windows(self):
        return self._windows

    def outputs(self):
        return self._outputs

    def workspaces(self):
        return self._workspaces

    def action(self, name, **arguments):
        self.actions.append((name, arguments))
        return "Handled"

    def event_stream(self, deadline=None):
        # Every niri event stream opens with a WindowsChanged carrying the
        # windows that are already open -- documented in niri's IPC and
        # printed by `niri msg --json event-stream` on its first line -- so
        # the fake opens with one too. The backend reads that snapshot as
        # its existing-windows source, which is what lets a subscription be
        # established before anything is listed.
        stream = _EventStream(
            [{"WindowsChanged": {"windows": list(self._windows)}}, *self.events]
        )
        self.streams.append(stream)
        return stream

    def close(self):
        pass


class TestSway(unittest.TestCase):
    def setUp(self):
        self.transport = FakeSway()
        self.gui = SwayBackend(self.transport)

    def test_layout_containers_are_not_windows(self):
        # Node 5 is a split container: it has a null name and no pid.
        windows = self.gui.windows()
        # vim is the tree's focused view, so it is listed last -- the
        # stacking-like order find_window reads off the tail.
        self.assertEqual([w.title for w in windows], ["Firefox", "vim"])
        self.assertNotIn(5, [w.handle for w in windows])

    def test_windows_carry_app_id_and_pid(self):
        vim = self.gui.windows()[-1]  # focused, so listed last
        self.assertEqual(vim.app_id, "foot")
        self.assertEqual(vim.pid, 123)

    def test_close_sends_kill_to_the_container(self):
        # sway's `kill` is the graceful xdg close -- the surface gets a
        # close event and the application keeps its "Save changes?" say --
        # not a process kill, despite the name.
        self.gui.close_window(self.gui.windows()[-1])
        self.assertEqual(self.transport.commands[-1], "[con_id=7] kill")

    def test_a_refused_command_is_not_reported_as_success(self):
        """Sway answers a command for a vanished window, and says so.

        `[{"success": false, "error": "No matching node."}]` was handed
        back unexamined and discarded by the caller, so `close_window` on
        a window that had already gone returned normally -- a close that
        never happened, reported as one. A stale handle is spelled
        `WindowNotFound` here as it is everywhere else in this module.
        """
        self.transport.reply = [{"success": False, "error": "No matching node."}]
        with self.assertRaises(WindowNotFound):
            self.gui.close_window(self.gui.windows()[0])

    def test_any_other_refusal_is_surfaced_too(self):
        self.transport.reply = [{"success": False, "error": "Invalid command"}]
        with self.assertRaises(PyGUITestError) as caught:
            self.gui.close_window(self.gui.windows()[0])
        self.assertIn("Invalid command", str(caught.exception))

    def test_the_cli_transports_text_reply_is_left_alone(self):
        """It raises on a non-zero exit, so there is no flag to read.

        `swaymsg` prints human-readable text and exits non-zero on a
        refusal, which `SwayCLI._run` already turns into an OSError -- so a
        string reply must not be mistaken for a refusal here.
        """
        self.transport.reply = "nothing to report\n"
        self.gui.close_window(self.gui.windows()[-1])
        self.assertEqual(self.transport.commands[-1], "[con_id=7] kill")

    def test_maximize_is_not_claimed_by_a_tiler(self):
        # sway's layout owns every window's size; there is no maximize to
        # have.
        from pyguitest.capabilities import Capability

        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_a_window_with_no_title_yet_is_still_listed(self):
        # Regression: filtering on name too made a window invisible to
        # windows() until it set a title -- exactly the window a
        # wait_for_window caller is racing against.
        tree = {
            "id": 1,
            "name": "root",
            "nodes": [
                {
                    "id": 9,
                    "name": None,
                    "app_id": "starting-app",
                    "pid": 999,
                    "focused": False,
                    "rect": {"x": 0, "y": 0, "width": 100, "height": 100},
                }
            ],
            "floating_nodes": [],
        }
        gui = SwayBackend(FakeSway(tree=tree))
        windows = gui.windows()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].title, "")
        self.assertEqual(windows[0].pid, 999)

    def test_geometry(self):
        # Firefox leads the listing now that the focused vim sorts last.
        self.assertEqual(self.gui.geometry(self.gui.windows()[0]), (960, 0, 960, 1080))

    def test_geometry_for_unknown_handle(self):
        with self.assertRaises(WindowNotFound):
            self.gui.geometry(9999)

    def test_viewable_defaults_true_when_the_field_is_absent(self):
        # None of the fixture windows set "visible" explicitly -- sway always
        # sends it in practice, but a missing field should not read as hidden.
        self.assertTrue(self.gui.is_window_viewable(self.gui.windows()[0]))

    def test_viewable_reads_the_visible_field(self):
        tree = json.loads(json.dumps(SWAY_TREE))  # deep copy
        hidden_node = tree["nodes"][0]["nodes"][0]["nodes"][0]
        hidden_node["visible"] = False
        gui = SwayBackend(FakeSway(tree=tree))
        self.assertFalse(gui.is_window_viewable(gui.windows()[-1]))

    def test_viewable_falls_back_where_niri_reports_no_tile_positions(self):
        # Measured on live niri 26.04, the first niri session this project
        # reached: a focused kitty window, alone on its output and plainly
        # visible, reported "tile_pos_in_workspace_view": null. Reading that
        # field alone answered False for the window the user was looking at.
        # Where *nothing* on the workspace has a position the field is not
        # in use, so the answer comes from the workspace being displayed.
        windows = [
            {
                "id": 4,
                "title": "~",
                "app_id": "kitty",
                "pid": 1189,
                "workspace_id": 1,
                "is_focused": True,
                "is_floating": False,
                "layout": {
                    "pos_in_scrolling_layout": [1, 1],
                    "tile_size": [640.0, 772.0],
                    "window_size": [640, 772],
                    "tile_pos_in_workspace_view": None,
                    "window_offset_in_tile": [0.0, 0.0],
                },
            },
        ]
        workspaces = [
            {"id": 1, "idx": 1, "output": "HDMI-1", "is_active": True},
            {"id": 2, "idx": 2, "output": "HDMI-1", "is_active": False},
        ]
        gui = NiriBackend(FakeNiri(windows=windows, workspaces=workspaces))
        self.assertTrue(gui.is_window_viewable(4))
        # Geometry still cannot be invented, and says why rather than
        # claiming the window is hidden.
        with self.assertRaises(CapabilityUnsupported) as ctx:
            gui.geometry(4)
        self.assertIn("no position", str(ctx.exception))

    def test_a_window_on_an_inactive_workspace_is_not_viewable(self):
        # The same fallback, answering the other way: no tile positions
        # anywhere, and the workspace holding the window is not displayed.
        windows = [
            {
                "id": 4,
                "title": "~",
                "app_id": "kitty",
                "pid": 1189,
                "workspace_id": 2,
                "is_focused": False,
                "is_floating": False,
                "layout": {"tile_pos_in_workspace_view": None},
            },
        ]
        workspaces = [
            {"id": 1, "idx": 1, "output": "HDMI-1", "is_active": True},
            {"id": 2, "idx": 2, "output": "HDMI-1", "is_active": False},
        ]
        gui = NiriBackend(FakeNiri(windows=windows, workspaces=workspaces))
        self.assertFalse(gui.is_window_viewable(4))

    def test_a_floating_window_is_not_evidence_the_field_is_in_use(self):
        # Measured on niri 26.04: a FLOATING window always carries a
        # tile_pos_in_workspace_view and a TILED one never does. Counting
        # the floating one as proof that niri populates the field sent
        # every tiled window on the workspace down the scrolled-away
        # branch -- and this is the default state of a fresh KaOS login,
        # whose wallet dialog floats on workspace 1, where
        # is_window_viewable answered False for the very window
        # active_window() named as focused. A focused window cannot be
        # scrolled out of the view.
        windows = [
            {
                "id": 2,
                "title": "KDE Wallet Service",
                "app_id": "org.kde.ksecretd",
                "pid": 1034,
                "workspace_id": 1,
                "is_focused": False,
                "is_floating": True,
                "layout": {"tile_pos_in_workspace_view": [403.0, 308.0]},
            },
            {
                "id": 17,
                "title": "PGT",
                "app_id": "GTK Application",
                "pid": 1644,
                "workspace_id": 1,
                "is_focused": True,
                "is_floating": False,
                "layout": {"tile_pos_in_workspace_view": None},
            },
        ]
        workspaces = [{"id": 1, "idx": 1, "output": "Virtual-1", "is_active": True}]
        gui = NiriBackend(FakeNiri(windows=windows, workspaces=workspaces))
        self.assertTrue(gui.is_window_viewable(17))
        # And the two answers agree, which is the contradiction that found it.
        self.assertEqual(gui.active_window().handle, 17)
        # The floating window itself still reads from its own position.
        self.assertTrue(gui.is_window_viewable(2))

    def test_a_tiled_window_with_a_position_still_proves_the_field_is_in_use(self):
        # The branch the probe exists for, kept: where a TILED sibling has
        # a position, a null really does mean scrolled out of the view.
        #
        # This fixture is NOT live-backed, and a future reader should not
        # assume it is: measured on niri 26.04 with a pixel oracle, no
        # tiled window reports a position in any arrangement, so this
        # branch is unreachable on that version and nothing on the KaOS box
        # exercises it. It is kept because the field is niri's to populate
        # and other versions may; `is_window_viewable`'s docstring states
        # what True therefore means in the meantime.
        windows = [
            {
                "id": 5,
                "title": "shown",
                "workspace_id": 1,
                "is_focused": False,
                "is_floating": False,
                "layout": {"tile_pos_in_workspace_view": [0.0, 0.0]},
            },
            {
                "id": 6,
                "title": "scrolled away",
                "workspace_id": 1,
                "is_focused": False,
                "is_floating": False,
                "layout": {"tile_pos_in_workspace_view": None},
            },
        ]
        workspaces = [{"id": 1, "idx": 1, "output": "Virtual-1", "is_active": True}]
        gui = NiriBackend(FakeNiri(windows=windows, workspaces=workspaces))
        self.assertTrue(gui.is_window_viewable(5))
        self.assertFalse(gui.is_window_viewable(6))

    def test_viewable_for_unknown_handle(self):
        with self.assertRaises(WindowNotFound):
            self.gui.is_window_viewable(9999)

    def test_active_window_follows_the_focused_flag(self):
        self.assertEqual(self.gui.active_window().title, "vim")

    def test_hit_test_is_computed_from_geometry(self):
        # No compositor query needed once every rectangle is known.
        self.assertEqual(self.gui.window_at(100, 100).title, "vim")
        self.assertEqual(self.gui.window_at(1000, 100).title, "Firefox")
        self.assertIsNone(self.gui.window_at(5000, 5000))

    def test_hit_test_fetches_the_tree_exactly_once(self):
        # Regression: window_at called geometry() per window, and each
        # geometry() call re-fetched and re-walked the whole tree -- n
        # round trips and O(n^2) parsing for one hit-test.
        calls = []
        original = self.transport.get_tree

        def counting_get_tree():
            calls.append(1)
            return original()

        self.transport.get_tree = counting_get_tree
        self.gui.window_at(100, 100)
        self.assertEqual(len(calls), 1)

    def test_placement_commands_address_the_container(self):
        window = self.gui.windows()[-1]
        self.gui.move_window(window, 40, 50)
        self.gui.resize_window(window, 800, 600)
        self.gui.activate_window(window)
        commands = self.transport.commands
        self.assertEqual(len(commands), 3)
        self.assertTrue(all(c.startswith("[con_id=7]") for c in commands))
        self.assertIn("position", commands[0])
        self.assertIn("resize", commands[1])
        self.assertIn("focus", commands[2])

    def test_move_and_resize_float_the_container_first(self):
        # Confirmed live against a real sway (2026-09-08): a freshly opened
        # window is tiled by default, where "move absolute position" and
        # "resize set" alone silently no-op against the tiling layout
        # instead of taking effect. "," chains "floating enable" onto the
        # same call so it shares this one's [con_id=] criteria.
        window = self.gui.windows()[-1]
        self.gui.move_window(window, 40, 50)
        self.gui.resize_window(window, 800, 600)
        move_command, resize_command = self.transport.commands
        self.assertEqual(
            move_command, "[con_id=7] floating enable, move absolute position 40 50"
        )
        self.assertEqual(
            resize_command, "[con_id=7] floating enable, resize set 800 600"
        )

    def test_screens_report_scale(self):
        screens = self.gui.screens()
        self.assertEqual([s.name for s in screens], ["HDMI-1", "DP-2"])
        self.assertEqual(screens[1].size, (2560, 1440))
        self.assertEqual(screens[1].scale, 2.0)

    def test_capabilities_cover_the_audit_gap(self):
        # The capabilities no Wayland protocol provides.
        for cap in (
            Capability.WINDOW_GEOMETRY,
            Capability.WINDOW_PLACEMENT,
            Capability.WINDOW_AT_POINT,
        ):
            self.assertIn(cap, self.gui.capabilities)


NIRI_EVENTS = [
    {"WindowOpenedOrChanged": {"window": dict(NIRI_WINDOWS[0], id=11, title="Editor")}},
    {
        "WindowOpenedOrChanged": {
            "window": dict(NIRI_WINDOWS[0], id=11, title="README.md - Editor")
        }
    },
    {"WindowFocusChanged": {"id": 11}},
    {"WindowFocusChanged": {"id": None}},
    {"WindowClosed": {"id": 11}},
]


class TestNiri(unittest.TestCase):
    def setUp(self):
        self.transport = FakeNiri()
        self.gui = NiriBackend(self.transport)

    def _by_title(self, title):
        """The listed window with this title, found rather than indexed.

        Position is the ordering contract's business (see
        `test_the_focused_window_is_listed_last`), not these tests'.
        """
        (window,) = [w for w in self.gui.windows() if w.title == title]
        return window

    def test_windows_carry_title_app_id_and_pid(self):
        vim = self._by_title("vim")
        self.assertEqual(vim.app_id, "foot")
        self.assertEqual(vim.pid, 123)
        self.assertEqual(vim.handle, 7)
        self.assertEqual(
            sorted(w.title for w in self.gui.windows()),
            ["Firefox", "Offscreen", "vim"],
        )

    def test_a_transport_answering_nothing_raises_a_typed_error(self):
        # `NiriCLI._json` runs json.loads(output or "null"), so a
        # `niri msg --json windows` that exits 0 with empty stdout answers
        # None -- "nothing is known", not the empty list's "no window is
        # open". The listing paths used to iterate or sort that None into a
        # bare TypeError out of Session.windows()/find_window(), where
        # every other transport failure in the module arrives typed;
        # _live_handle and the workspace reads had always kept the split.
        gui = NiriBackend(FakeNiri(windows=None))
        # windows=None would be read as "use the default fixture" by the
        # fake, so pin the transport's answer directly.
        gui.transport._windows = None
        for call in (
            gui.windows,
            gui.active_window,
            lambda: gui.geometry(9),
            lambda: gui.is_window_viewable(9),
        ):
            with self.subTest(call=call):
                with self.assertRaises(PyGUITestError) as caught:
                    call()
                self.assertNotIsInstance(caught.exception, TypeError)
                self.assertIn("unknown", str(caught.exception))

    def test_the_focused_window_is_listed_last(self):
        # `Session.windows()` promises bottom-to-top and the tie-break in
        # find_window()/window_at() reads only the last entry. niri publishes
        # no stacking order -- its list comes back by window id, so "vim"
        # (id 7) led it -- but it does publish `is_focused`, and that is the
        # position the tie-break actually uses. The rest keep niri's order.
        self.assertEqual(
            [w.title for w in self.gui.windows()],
            ["Firefox", "Offscreen", "vim"],
        )

    def test_the_hit_test_resolves_a_tie_the_same_way_the_list_does(self):
        # Same split as COSMIC's: window_at() takes the last window covering
        # the point and draws its candidates from _windows_with_geometry(),
        # which is a separate override from windows(). "vim" is focused and
        # first in niri's own order, so an unsorted hit-test would answer
        # with the other window.
        overlapping = []
        for record in NIRI_WINDOWS[:2]:
            overlapping.append(
                dict(
                    record,
                    workspace_id=1,
                    layout=dict(
                        record["layout"],
                        tile_pos_in_workspace_view=[0.0, 0.0],
                        window_offset_in_tile=[0.0, 0.0],
                        window_size=[960, 1080],
                    ),
                )
            )
        self.transport._windows = overlapping

        self.assertEqual([w.title for w in self.gui.windows()], ["Firefox", "vim"])
        self.assertEqual(self.gui.window_at(10, 10).title, "vim")

    def test_with_nothing_focused_the_order_is_left_as_niri_gave_it(self):
        # The documented residual: no focus means no better answer than the
        # order the compositor supplied, and inventing one would be worse.
        self.transport._windows = [
            dict(record, is_focused=False) for record in NIRI_WINDOWS
        ]
        self.assertEqual(
            [w.title for w in self.gui.windows()],
            ["vim", "Firefox", "Offscreen"],
        )

    def test_geometry_adds_the_window_offset_within_its_tile(self):
        # The tile starts at the workspace-view origin, but the window sits
        # 20px down inside it -- a titlebar or border's worth.
        self.assertEqual(self.gui.geometry(7), (0, 20, 960, 1060))

    def test_geometry_is_offset_by_the_output_origin(self):
        # Workspace 2 lives on DP-2, whose logical origin is x=1920, so a
        # window at the workspace-view origin is not at screen x=0.
        self.assertEqual(self.gui.geometry(8), (1920, 0, 960, 1080))

    def test_geometry_of_an_offscreen_window_is_unsupported_not_wrong(self):
        # niri reports null rather than a stale rectangle; inventing one
        # would put a window under the pointer that is not on screen.
        with self.assertRaises(CapabilityUnsupported):
            self.gui.geometry(9)

    def test_geometry_for_unknown_handle(self):
        with self.assertRaises(WindowNotFound):
            self.gui.geometry(9999)

    def test_viewable_tracks_whether_the_window_is_in_view(self):
        self.assertTrue(self.gui.is_window_viewable(7))
        self.assertFalse(self.gui.is_window_viewable(9))

    def test_viewable_for_unknown_handle(self):
        with self.assertRaises(WindowNotFound):
            self.gui.is_window_viewable(9999)

    def test_active_window_follows_the_focused_flag(self):
        self.assertEqual(self.gui.active_window().title, "vim")

    def test_hit_test_skips_windows_with_no_position(self):
        self.assertEqual(self.gui.window_at(100, 100).title, "vim")
        self.assertEqual(self.gui.window_at(2000, 100).title, "Firefox")
        self.assertIsNone(self.gui.window_at(5000, 5000))

    def test_activate_sends_focus_window_by_id(self):
        self.gui.activate_window(self._by_title("Firefox"))
        self.assertEqual(self.transport.actions, [("FocusWindow", {"id": 8})])

    def test_maximize_is_not_claimed_by_a_tiler(self):
        # A scrolling tiler's layout owns every window's size; there is no
        # maximize to have.
        from pyguitest.capabilities import Capability

        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_close_sends_close_window_by_id(self):
        # niri's one graceful close -- the same request `niri msg action
        # close-window` sends -- and the first window write it serves
        # beyond resize and activate: no minimize, but close exists.
        self.gui.close_window(self._by_title("Firefox"))
        self.assertEqual(self.transport.actions, [("CloseWindow", {"id": 8})])

    def test_resize_sets_each_axis_with_an_absolute_size_change(self):
        self.gui.resize_window(7, 800, 600)
        self.assertEqual(
            self.transport.actions,
            [
                ("SetWindowWidth", {"id": 7, "change": {"SetFixed": 800}}),
                ("SetWindowHeight", {"id": 7, "change": {"SetFixed": 600}}),
            ],
        )

    def test_resize_produces_a_runnable_argv_on_the_cli_transport(self):
        # The socket takes the SizeChange enum as JSON; the CLI does not,
        # and this pairing is where that mattered -- resize_window was the
        # only caller passing a non-scalar, and it emitted
        # `--change "{'SetFixed': 800}"` for as long as it existed.
        from pyguitest import ipc

        calls = []
        gui = NiriBackend(ipc.NiriCLI(runner=lambda argv: calls.append(argv)))
        gui.resize_window(7, 800, 600)
        # The liveness check `_live_handle` makes before any write is a
        # `windows` query on the same transport, so the actions are what
        # follows it; this test is about their spelling, not the count.
        self.assertEqual(
            [argv for argv in calls if "action" in argv],
            [
                ["niri", "msg", "action", "set-window-width", "--id", "7", "800"],
                ["niri", "msg", "action", "set-window-height", "--id", "7", "600"],
            ],
        )

    def test_placement_and_minimize_are_refused_up_front(self):
        # niri is a scrolling tiler: position falls out of the layout and
        # there is no minimize at all. supports() must say so rather than
        # letting the call fail later.
        self.assertNotIn(Capability.WINDOW_PLACEMENT, self.gui.capabilities)
        self.assertNotIn(Capability.WINDOW_MINIMIZE, self.gui.capabilities)
        with self.assertRaises(CapabilityUnsupported):
            self.gui.move_window(7, 10, 10)
        with self.assertRaises(CapabilityUnsupported):
            self.gui.minimize_window(7)
        self.assertEqual(self.transport.actions, [])

    def test_resize_is_supported_even_though_placement_is_not(self):
        self.assertIn(Capability.WINDOW_RESIZE, self.gui.capabilities)

    def test_screens_skip_disabled_outputs_and_report_scale(self):
        screens = self.gui.screens()
        self.assertEqual([s.name for s in screens], ["DP-2", "HDMI-1"])
        self.assertEqual(screens[0].size, (2560, 1440))
        self.assertEqual(screens[0].scale, 2.0)
        self.assertEqual([s.index for s in screens], [0, 1])

    def test_events_map_niri_names_onto_the_shared_verbs(self):
        # windows=[] so the stream's opening snapshot is empty and this
        # test sees only the events it scripted; the snapshot's own
        # behaviour is TestNiriEventStreamSnapshot's subject.
        gui = NiriBackend(FakeNiri(windows=[], events=NIRI_EVENTS))
        events = list(gui.window_events())
        # The unfocus event carries a null id -- focus moved to a
        # layer-shell surface, which is not a window -- and is dropped.
        self.assertEqual([e.change for e in events], ["new", "title", "focus", "close"])
        self.assertEqual(events[0].window.title, "Editor")
        self.assertEqual(events[1].window.title, "README.md - Editor")

    def test_first_sighting_of_an_id_is_new_and_later_ones_are_title(self):
        # WindowOpenedOrChanged is one event for both cases and niri does
        # not say which; the id is the only thing that distinguishes them.
        gui = NiriBackend(FakeNiri(windows=[], events=NIRI_EVENTS[:2]))
        self.assertEqual([e.change for e in gui.window_events()], ["new", "title"])

    def test_wait_for_window_returns_an_already_open_window(self):
        self.assertEqual(self.gui.wait_for_window("Fire.*").title, "Firefox")

    def test_wait_for_window_waits_for_one_that_appears(self):
        gui = NiriBackend(FakeNiri(windows=[], events=NIRI_EVENTS))
        self.assertEqual(gui.wait_for_window("README").title, "README.md - Editor")

    def test_the_opening_snapshot_is_not_reported_as_windows_opening(self):
        # niri opens every event stream with a WindowsChanged carrying the
        # windows that are already open, and reporting it as one "new"
        # each made this the only WINDOW_EVENTS backend that announces the
        # desktop a subscriber is already looking at: sway has no initial
        # state to send, `kwinevents` discards the queue that built up
        # before iteration, `cosmic` delivers "only changes dispatched
        # from this call onward", `gnomeshell` is signal-driven, and
        # `win32` seeds `known` from windows() before reading its first
        # event precisely so an existing window is not a "new". Nothing in
        # `Session.window_events` promises an initial state, so a
        # consumer acting on "new" -- the ordinary "a window opened, do
        # X" handler -- fired once per already-open window on niri alone.
        # The snapshot is not wasted: `_changes` keeps it whole, and
        # `wait_for_window` reads it as its existing-window source.
        gui = NiriBackend(FakeNiri(events=[]))
        self.assertEqual(list(gui.window_events()), [])

    def test_a_window_that_opens_after_the_subscription_is_still_new(self):
        # The other half of the rule above: suppressing the snapshot must
        # not suppress a real open.
        opened = {"WindowOpenedOrChanged": {"window": dict(NIRI_WINDOWS[0], id=99)}}
        gui = NiriBackend(FakeNiri(windows=NIRI_WINDOWS, events=[opened]))
        events = list(gui.window_events())
        self.assertEqual([e.change for e in events], ["new"])
        self.assertEqual(events[0].window.handle, 99)

    def test_a_window_in_the_snapshot_changing_later_is_a_title_not_a_new(self):
        # The snapshot still counts as the first sighting even though it is
        # not reported, so a WindowOpenedOrChanged for one of those ids is
        # a change to a window the subscriber already knew about -- the
        # same seeding `win32.Win32Backend.window_events` does with
        # `known`.
        renamed = dict(NIRI_WINDOWS[0], title="v")
        changed = {"WindowOpenedOrChanged": {"window": renamed}}
        gui = NiriBackend(FakeNiri(windows=NIRI_WINDOWS[:1], events=[changed]))
        self.assertEqual([e.change for e in gui.window_events()], ["title"])

    def test_wait_for_window_finds_an_existing_window_through_the_snapshot(self):
        # No separate windows() scan at all now: the stream's own opening
        # snapshot is the existing-windows source, which removes the gap
        # between scanning and subscribing rather than narrowing it.
        transport = FakeNiri()
        calls = []
        original = transport.windows

        def counting_windows():
            calls.append(1)
            return original()

        transport.windows = counting_windows
        gui = NiriBackend(transport)
        self.assertEqual(gui.wait_for_window("Fire.*").title, "Firefox")
        self.assertEqual(calls, [])

    def test_a_zero_timeout_still_gets_one_look_at_the_window_list(self):
        """From PR #91 review: the snapshot route cannot answer a zero budget.

        `Session._poll_until` calls its producer before it tests the
        deadline, so every other backend answers `timeout=0` with exactly
        one look -- sway's event-based version keeps that by scanning beside
        its subscription. This one has no scan, and the snapshot it reads
        instead arrives only after a socket is opened and acknowledged, so
        an already-open window came back as None.
        """
        transport = FakeNiri()
        gui = NiriBackend(transport)
        found = gui.wait_for_window("Fire.*", timeout=0)
        self.assertIsNotNone(found, "a zero budget missed an open window")
        self.assertEqual(found.title, "Firefox")
        self.assertEqual(transport.streams, [], "no stream for a zero budget")

    def test_a_zero_timeout_with_no_match_answers_none_without_a_stream(self):
        transport = FakeNiri()
        gui = NiriBackend(transport)
        self.assertIsNone(gui.wait_for_window("NoSuchWindow", timeout=0))
        self.assertEqual(transport.streams, [])

    def test_a_positive_wait_still_uses_the_snapshot_rather_than_a_scan(self):
        # The exception must stay an exception: a positive wait keeps the
        # one-source-one-instant property the snapshot route exists for.
        transport = FakeNiri()
        calls = []
        original = transport.windows
        transport.windows = lambda: (calls.append(1), original())[1]
        gui = NiriBackend(transport)
        self.assertEqual(gui.wait_for_window("Fire.*", timeout=5).title, "Firefox")
        self.assertEqual(calls, [])

    def test_wait_for_window_releases_the_stream_on_its_early_return(self):
        # The match is usually in the very first item -- the opening
        # snapshot -- so this method returns out of the middle of the
        # stream almost every time, and what it abandons there holds a
        # second niri socket or a `niri msg event-stream` subprocess. Left
        # to garbage collection it is released on CPython and nowhere else,
        # which is the reason the sway, GNOME Shell and KWin versions of
        # this method each got a `contextlib.closing` of their own.
        transport = FakeNiri()
        gui = NiriBackend(transport)
        self.assertEqual(gui.wait_for_window("Fire.*").title, "Firefox")
        self.assertEqual(len(transport.streams), 1)
        self.assertTrue(
            transport.streams[0].closed,
            "the subscription outlived the call that opened it",
        )

    def test_window_events_releases_the_stream_when_it_ends(self):
        # The other door to the same stream: run to exhaustion rather than
        # returning early, and the release still has to happen.
        transport = FakeNiri(windows=[], events=NIRI_EVENTS)
        gui = NiriBackend(transport)
        self.assertTrue(list(gui.window_events()))
        self.assertTrue(transport.streams[0].closed)

    def test_the_snapshot_keeps_the_last_of_several_same_titled_windows(self):
        # Same convention as everywhere else -- Session.find_window is
        # find_windows(...)[-1] over windows() -- so the snapshot is read
        # in windows()' own order, focused last, and the last match wins.
        duplicates = [
            {**NIRI_WINDOWS[0], "id": 7, "title": "Untitled Document"},
            {**NIRI_WINDOWS[1], "id": 8, "title": "Calculator"},
            {**NIRI_WINDOWS[0], "id": 9, "title": "Untitled Document"},
        ]
        gui = NiriBackend(FakeNiri(windows=duplicates))
        self.assertEqual(gui.wait_for_window("Untitled Document").handle, 9)

    def test_wait_for_window_takes_the_last_of_several_same_titled_windows(self):
        # Session.find_window is find_windows(...)[-1] over this same
        # windows() list, so the first match is the wrong one: the two calls
        # would name different windows for one title.
        duplicates = [
            {**NIRI_WINDOWS[0], "id": 7, "title": "Untitled Document"},
            {**NIRI_WINDOWS[1], "id": 8, "title": "Calculator"},
            {**NIRI_WINDOWS[0], "id": 9, "title": "Untitled Document"},
        ]
        gui = NiriBackend(FakeNiri(windows=duplicates))
        self.assertEqual(gui.wait_for_window("Untitled Document").handle, 9)


class TestNiriWritesRefuseAStaleHandle(unittest.TestCase):
    """A write aimed at a window niri no longer has must say so.

    Every other backend here spells a stale handle `WindowNotFound` --
    sway's `_command` calls a silent success "the one outcome a caller
    cannot afford to misread" -- while niri's activate/close/resize handed
    the action straight to the transport: a window that had closed came
    back as a normal return, or, where niri answered its `Err` arm, as a
    bare `OSError` from inside `_niri_reply` that nothing above typed.
    """

    def test_activate_on_a_window_niri_no_longer_lists_is_window_not_found(self):
        transport = FakeNiri(windows=[])
        gui = NiriBackend(transport)
        with self.assertRaises(WindowNotFound):
            gui.activate_window(7)
        # And nothing was sent: a request for a window that is gone is not
        # a request worth making.
        self.assertEqual(transport.actions, [])

    def test_close_on_a_window_niri_no_longer_lists_is_window_not_found(self):
        transport = FakeNiri(windows=[])
        gui = NiriBackend(transport)
        with self.assertRaises(WindowNotFound):
            gui.close_window(7)
        self.assertEqual(transport.actions, [])

    def test_resize_on_a_window_niri_no_longer_lists_is_window_not_found(self):
        transport = FakeNiri(windows=[])
        gui = NiriBackend(transport)
        with self.assertRaises(WindowNotFound):
            gui.resize_window(7, 800, 600)
        self.assertEqual(transport.actions, [])

    def test_a_live_window_is_still_acted_on(self):
        transport = FakeNiri()
        gui = NiriBackend(transport)
        gui.activate_window(7)
        self.assertEqual(transport.actions, [("FocusWindow", {"id": 7})])

    def _refusing(self, message):
        """A niri transport whose action raises the transport's own OSError."""
        transport = FakeNiri()

        def refuse(name, **arguments):
            raise OSError(message)

        transport.action = refuse
        return NiriBackend(transport)

    def test_a_refusal_naming_a_missing_window_is_window_not_found(self):
        # The window was listed a round trip ago and is gone by the time the
        # action lands -- the race the pre-check cannot close, which is why
        # the reply is classified too.
        gui = self._refusing("niri refused the request: no such window id 7")
        with self.assertRaises(WindowNotFound):
            gui.close_window(7)

    def test_any_other_refusal_is_a_typed_error_not_a_bare_oserror(self):
        gui = self._refusing("niri refused the request: something else entirely")
        with self.assertRaises(PyGUITestError) as caught:
            gui.activate_window(7)
        self.assertNotIsInstance(caught.exception, WindowNotFound)
        self.assertIn("something else entirely", str(caught.exception))

    def test_the_second_axis_of_a_resize_is_typed_too(self):
        # resize_window sends two actions, and only the first used to be
        # reached by anything resembling error handling.
        transport = FakeNiri()
        original = transport.action

        def refuse_height(name, **arguments):
            if name == "SetWindowHeight":
                raise OSError("niri refused the request: no such window")
            return original(name, **arguments)

        transport.action = refuse_height
        gui = NiriBackend(transport)
        with self.assertRaises(WindowNotFound):
            gui.resize_window(7, 800, 600)


class TestSwayCLIRefusalsAreTyped(unittest.TestCase):
    """`swaymsg` exits non-zero on a refusal; the exit must not be the answer.

    The socket transport hands back a per-command success flag, which
    `_command` classifies -- "No matching node." is `WindowNotFound`,
    anything else `PyGUITestError`. The CLI fallback reports the same
    refusals by exiting non-zero, which `SwayCLI._run` raises as a bare
    `OSError`, so the same close on the same vanished window came back
    untyped on this transport alone.
    """

    def _gui(self, detail):
        """A CLI-transport sway backend whose swaymsg fails with `detail`."""

        def runner(argv):
            if argv[:3] == ["swaymsg", "-t", "get_tree"]:
                return json.dumps(SWAY_TREE)
            raise OSError(f"{' '.join(argv)} failed: {detail}")

        return for_tool("swaymsg", runner=runner)

    def test_no_matching_node_is_window_not_found(self):
        gui = self._gui("No matching node.")
        with self.assertRaises(WindowNotFound):
            gui.close_window(gui.windows()[0])

    def test_any_other_failure_is_a_typed_error(self):
        gui = self._gui("Invalid command")
        with self.assertRaises(PyGUITestError) as caught:
            gui.activate_window(gui.windows()[0])
        self.assertNotIsInstance(caught.exception, WindowNotFound)
        self.assertIn("Invalid command", str(caught.exception))


class TestHyprland(unittest.TestCase):
    def setUp(self):
        self.transport = FakeHyprland()
        self.gui = HyprlandBackend(self.transport)

    def test_an_action_on_a_window_that_has_closed_says_so(self):
        # `closewindow` answers "ok" for an address nothing has.
        gone = Window("0xdead", self.gui)
        for act in (
            self.gui.close_window,
            self.gui.activate_window,
            self.gui.minimize_window,
            lambda w: self.gui.move_window(w, 1, 2),
            lambda w: self.gui.resize_window(w, 300, 200),
        ):
            with self.assertRaises(WindowNotFound):
                act(gone)
        self.assertEqual(self.transport.dispatched, [])

    def test_windows(self):
        self.assertEqual([w.title for w in self.gui.windows()], ["vim", "Firefox"])

    def test_geometry_joins_at_and_size(self):
        self.assertEqual(self.gui.geometry(self.gui.windows()[1]), (960, 0, 960, 1080))

    def test_hit_test_fetches_clients_exactly_once(self):
        calls = []
        original = self.transport.clients

        def counting_clients():
            calls.append(1)
            return original()

        self.transport.clients = counting_clients
        self.assertEqual(self.gui.window_at(100, 100).title, "vim")
        self.assertEqual(len(calls), 1)

    def test_dispatch_addresses_the_window(self):
        self.gui.activate_window(self.gui.windows()[0])
        self.assertIn("address:0x55a1", self.transport.dispatched[-1])

    def test_maximize_is_not_claimed_by_a_tiler(self):
        # Hyprland's layout owns every window's size; there is no maximize
        # to have.
        from pyguitest.capabilities import Capability

        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_viewable_defaults_true_when_fields_are_absent(self):
        self.assertTrue(self.gui.is_window_viewable(self.gui.windows()[0]))

    def test_unmapped_is_not_viewable(self):
        clients = json.loads(json.dumps(HYPR_CLIENTS))
        clients[0]["mapped"] = False
        gui = HyprlandBackend(FakeHyprland(clients=clients))
        self.assertFalse(gui.is_window_viewable(gui.windows()[0]))

    def test_mapped_but_hidden_is_not_viewable(self):
        clients = json.loads(json.dumps(HYPR_CLIENTS))
        clients[0]["mapped"] = True
        clients[0]["hidden"] = True
        gui = HyprlandBackend(FakeHyprland(clients=clients))
        self.assertFalse(gui.is_window_viewable(gui.windows()[0]))

    def test_viewable_for_unknown_handle(self):
        with self.assertRaises(WindowNotFound):
            self.gui.is_window_viewable("0xdead")

    def _on_workspaces(self, first, second, special=0):
        # Two clients, each on a workspace of its own; monitor DP-1 displays
        # workspace 1, with the special workspace `special` open (0 = none).
        # Field shapes are hyprctl's own, read on 0.56.2.
        clients = json.loads(json.dumps(HYPR_CLIENTS))
        clients[0]["workspace"] = {"id": first, "name": str(first)}
        clients[1]["workspace"] = {"id": second, "name": str(second)}
        transport = FakeHyprland(clients=clients)
        transport.monitors = lambda: [
            {
                "name": "DP-1",
                "width": 2560,
                "height": 1440,
                "scale": 1.0,
                "activeWorkspace": {"id": 1, "name": "1"},
                "specialWorkspace": {
                    "id": special,
                    "name": "special:minimized" if special else "",
                },
            }
        ]
        return HyprlandBackend(transport)

    def test_a_window_on_an_inactive_workspace_is_not_viewable(self):
        # Measured live: moved to workspace 2 while 1 is displayed, the
        # client still reports mapped=true hidden=false and its full
        # rectangle. Only the workspace says it is off screen.
        gui = self._on_workspaces(first=1, second=2)
        vim, firefox = gui.windows()
        self.assertTrue(gui.is_window_viewable(vim))
        self.assertFalse(gui.is_window_viewable(firefox))

    def test_a_minimized_window_is_not_viewable_until_its_special_opens(self):
        # minimize_window parks a window on special:minimized (id -98 live).
        # Closed, the monitor reports specialWorkspace id 0 and the window is
        # off screen; open, the id is -98 and the window is showing.
        gui = self._on_workspaces(first=1, second=-98)
        self.assertFalse(gui.is_window_viewable(gui.windows()[1]))
        gui = self._on_workspaces(first=1, second=-98, special=-98)
        self.assertTrue(gui.is_window_viewable(gui.windows()[1]))

    def test_hit_test_skips_windows_that_are_not_on_screen(self):
        # The off-workspace Firefox keeps its rectangle at (960, 0); a point
        # inside it has nothing under it that the user can see.
        gui = self._on_workspaces(first=1, second=2)
        self.assertIsNone(gui.window_at(1000, 100))
        self.assertEqual(gui.window_at(100, 100).title, "vim")
        gui = self._on_workspaces(first=1, second=1)
        self.assertEqual(gui.window_at(1000, 100).title, "Firefox")

    def test_a_quarter_turned_output_reports_the_axes_it_occupies(self):
        # Measured on Omarchy, VGA-1 1920x1080 at scale 1, turned 90
        # degrees: hyprctl still answered width=1920 height=1080 with
        # transform=1 -- the UNROTATED panel mode -- while a maximized
        # window on that desktop measured 1056x1870, a portrait layout.
        # So screens() reported landscape for a portrait display. This is
        # the opposite of KScreen, whose `size` arrives pre-rotated, which
        # is why swapping there was a double-swap and swapping here is the
        # fix: the fixture is the real capture, not the other API's shape.
        transport = FakeHyprland()
        transport.monitors = lambda: [
            {"name": "VGA-1", "width": 1920, "height": 1080, "scale": 1, "transform": 1}
        ]
        (screen,) = HyprlandBackend(transport).screens()
        self.assertEqual((screen.width, screen.height), (1080, 1920))

    def test_the_flipped_quarter_turns_swap_too_and_the_rest_do_not(self):
        # Hyprland numbers transforms as Wayland does: 0 normal, 1/2/3 the
        # turns, 4-7 those flipped. The odd values are the quarter turns.
        for transform, expected in (
            (0, (1920, 1080)),
            (1, (1080, 1920)),
            (2, (1920, 1080)),
            (3, (1080, 1920)),
            (4, (1920, 1080)),
            (5, (1080, 1920)),
            (6, (1920, 1080)),
            (7, (1080, 1920)),
            (None, (1920, 1080)),  # saying nothing is not a turn
            ("left", (1920, 1080)),  # nor is a spelling this does not know
            (True, (1920, 1080)),  # a bool is not a transform
        ):
            with self.subTest(transform=transform):
                transport = FakeHyprland()
                transport.monitors = lambda t=transform: [
                    {
                        "name": "VGA-1",
                        "width": 1920,
                        "height": 1080,
                        "scale": 1,
                        "transform": t,
                    }
                ]
                (screen,) = HyprlandBackend(transport).screens()
                self.assertEqual((screen.width, screen.height), expected)

    def test_a_turned_and_scaled_output_is_swapped_before_it_is_divided(self):
        transport = FakeHyprland()
        transport.monitors = lambda: [
            {
                "name": "DP-1",
                "width": 2560,
                "height": 1440,
                "scale": 2.0,
                "transform": 3,
            }
        ]
        (screen,) = HyprlandBackend(transport).screens()
        self.assertEqual((screen.width, screen.height), (720, 1280))

    def test_screens_report_the_logical_size_a_scaled_monitor_occupies(self):
        # hyprctl's width/height are the monitor's *mode* -- physical
        # pixels -- while `geometry`, `move_window` and `window_at` all
        # work in Hyprland's logical layout space, which is the mode over
        # the scale. Reporting the mode put Screen.width and geometry() in
        # different units on a scaled output, against the same-unit promise
        # base.Screen makes. The scale is still reported, so the mode can
        # be multiplied back.
        transport = FakeHyprland()
        transport.monitors = lambda: [
            {"name": "DP-1", "width": 2560, "height": 1440, "scale": 2.0}
        ]
        (screen,) = HyprlandBackend(transport).screens()
        self.assertEqual(screen.size, (1280, 720))
        self.assertEqual(screen.scale, 2.0)

    def test_an_unscaled_monitor_is_reported_exactly_as_hyprland_gives_it(self):
        (screen,) = self.gui.screens()
        self.assertEqual(screen.size, (2560, 1440))
        self.assertEqual(screen.scale, 1.0)

    def test_a_fractional_scale_divides_evenly_on_this_panel(self):
        # 1.25 on a 1920x1080 panel is 1536x864, exactly -- which is why
        # this one says nothing about rounding, despite having been named
        # for it. The test below is the one that does.
        transport = FakeHyprland()
        transport.monitors = lambda: [
            {"name": "DP-1", "width": 1920, "height": 1080, "scale": 1.25}
        ]
        (screen,) = HyprlandBackend(transport).screens()
        self.assertEqual(screen.size, (1536, 864))

    def test_a_size_that_does_not_divide_evenly_is_rounded_not_truncated(self):
        # The case that tells the two apart. 1280/1.2 is 1066.67 and 800/1.2
        # is 666.67 -- the far side of the halfway point, where truncating
        # loses a pixel off each edge a caller is aiming at. Every other
        # fixture here divides exactly or lands below .5, so none of them
        # could fail against `int(size / scale)`.
        #
        # `kscreen._logical` is the same function and has the same case;
        # `cosmic._Output.logical_width` deliberately floors instead, since
        # a logical size there is crop input. This is the assertion that
        # would notice one of the three drifting into another.
        transport = FakeHyprland()
        transport.monitors = lambda: [
            {"name": "DP-1", "width": 1280, "height": 800, "scale": 1.2}
        ]
        (screen,) = HyprlandBackend(transport).screens()
        self.assertEqual(screen.size, (1067, 667))
        self.assertNotEqual(screen.size, (1066, 666))  # truncated

    def test_a_monitor_reporting_no_scale_is_left_alone(self):
        transport = FakeHyprland()
        transport.monitors = lambda: [{"name": "DP-1", "width": 1920, "height": 1080}]
        (screen,) = HyprlandBackend(transport).screens()
        self.assertEqual(screen.size, (1920, 1080))

    def test_a_scale_that_is_not_a_number_at_all_is_left_alone_too(self):
        # `kscreen._logical` absorbs this case; these two are read side by
        # side, so a reader should not have to check which of them is the
        # forgiving one. A `TypeError` out of `screens()` for a field a
        # compositor filled with something unexpected is the wrong failure
        # for a purely informational call.
        for nonsense in ("nope", None, [2]):
            with self.subTest(scale=nonsense):
                transport = FakeHyprland()
                transport.monitors = lambda scale=nonsense: [
                    {"name": "DP-1", "width": 1920, "height": 1080, "scale": scale}
                ]
                (screen,) = HyprlandBackend(transport).screens()
                self.assertEqual(screen.size, (1920, 1080))

    def test_viewable_without_workspace_fields_reads_mapped_and_hidden_only(self):
        # A daemon or transport that reports no workspaces anywhere leaves
        # nothing to compare against, and the answer is not invented.
        clients = json.loads(json.dumps(HYPR_CLIENTS))
        clients[0]["workspace"] = {"id": 5, "name": "5"}
        gui = HyprlandBackend(FakeHyprland(clients=clients))
        self.assertTrue(gui.is_window_viewable(gui.windows()[0]))


class TestParsingFailures(unittest.TestCase):
    def test_for_tool_maps_known_tools_only(self):
        self.assertIsInstance(for_tool("swaymsg"), SwayBackend)
        self.assertIsInstance(for_tool("hyprctl"), HyprlandBackend)
        self.assertIsNone(for_tool("wmctrl"))

    def test_cli_fallback_still_wraps_a_transport(self):
        backend = for_tool("swaymsg", runner=lambda argv: json.dumps(SWAY_TREE))
        self.assertEqual([w.title for w in backend.windows()], ["Firefox", "vim"])


class TestWindowEventsIsLazyOnEveryBackend(unittest.TestCase):
    """`window_events` is a generator function wherever a backend defines one.

    A package-wide conformance check, because the thing it pins cannot be
    seen from any one backend's own tests: `Session.window_events` is a
    single pass-through documented without naming a platform, so the moment
    a subscription opens has to be the same moment everywhere. It drifted
    exactly that way -- three backends subscribing at the call and three at
    the first `next()` -- and every per-backend test stayed green, since
    each one only ever asked about its own.

    Lazy is the side the policy settles on. These subscriptions are real
    resources (a second sway socket, a D-Bus match and GLib source, a
    system-wide WinEvent hook) and an iterator a caller takes and abandons
    must not hold one until it is garbage collected; the capability refusal
    belongs where every other operation raises it. No backend needs the
    public call to be eager, because the only caller that must subscribe
    before it looks at the desktop is `wait_for_window`, which reaches a
    private eager pair instead -- `_subscribe_window_events` plus
    `_window_event_stream` on sway, GNOME Shell, KWin and win32.
    """

    EXEMPT = {
        # The raising stub every backend inherits: it refuses and never
        # yields, so there is no subscription whose opening could drift.
        ("base", "GUIBackend"),
        # Generated dispatch, not an implementation: it hands back whatever
        # the member that serves WINDOW_EVENTS answered, and making it a
        # generator would add a layer that re-yields someone else's events.
        ("composite", "CompositeBackend"),
    }

    def _definitions(self):
        """Every (module, class, function) defining its own window_events."""
        import importlib
        import inspect
        import pkgutil

        from pyguitest import backends
        from pyguitest.backends.base import GUIBackend

        found = []
        for found_module in pkgutil.iter_modules(backends.__path__):
            name = found_module.name
            try:
                module = importlib.import_module(f"pyguitest.backends.{name}")
            except ImportError:  # pragma: no cover - an optional dependency
                continue
            for attribute in vars(module).values():
                if not inspect.isclass(attribute):
                    continue
                if attribute.__module__ != module.__name__:
                    continue
                if not issubclass(attribute, GUIBackend):
                    continue
                own = attribute.__dict__.get("window_events")
                if own is not None:
                    found.append((name, attribute.__name__, own))
        return found

    def test_every_definition_is_a_generator_function(self):
        import inspect

        checked = []
        for module, backend, function in self._definitions():
            if (module, backend) in self.EXEMPT:
                continue
            checked.append(backend)
            with self.subTest(backend=backend):
                self.assertTrue(
                    inspect.isgeneratorfunction(function),
                    f"{module}.{backend}.window_events subscribes at call "
                    "time; the public call must be a generator function, "
                    "with any eager subscribe kept private for "
                    "wait_for_window -- see this class's docstring",
                )
        # Not a vacuous pass: the sweep has to have found the backends that
        # actually serve WINDOW_EVENTS. Named rather than counted, so a
        # backend losing its implementation shows up here.
        self.assertEqual(
            sorted(checked),
            [
                "CosmicBackend",
                "GnomeShellBackend",
                "KWinEventsBackend",
                "NiriBackend",
                "SwayBackend",
                "Win32Backend",
            ],
        )

    def test_the_exempt_definitions_are_still_what_they_claim_to_be(self):
        # An exemption that stopped matching reality would hide a real
        # drift: the stub must still refuse, and the composite's must still
        # be the generated forward rather than an implementation.
        from pyguitest.backends import composite
        from pyguitest.backends.base import GUIBackend
        from pyguitest.capabilities import CapabilitySet

        class Bare(GUIBackend):
            name = "bare"
            capabilities = property(lambda self: CapabilitySet())

        with self.assertRaises(CapabilityUnsupported):
            Bare().window_events()
        # Routed rather than implemented: the name is in the dispatch table
        # and the attribute is the factory's own closure (`co_name` survives
        # the rename the factory gives it), so there is no subscription of
        # its own to open early or late.
        self.assertIn("window_events", composite._DISPATCH)
        self.assertEqual(
            composite.CompositeBackend.__dict__["window_events"].__code__.co_name,
            "method",
        )


class TestCompositorSelection(unittest.TestCase):
    """for_compositor must pick sway vs Hyprland by environment signature.

    Regression: a Hyprland session with swaymsg merely installed used to
    get a SwayBackend, because for_compositor tried connect_sway() first
    unconditionally and picked whichever transport connected, dispatching
    on hasattr(transport, "get_tree") rather than on which compositor is
    actually running.
    """

    def test_hyprland_signature_selects_hyprland_even_with_swaymsg_present(self):
        env = {"HYPRLAND_INSTANCE_SIGNATURE": "abc123"}
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch(
                "pyguitest.ipc.connect_hyprland", return_value=FakeHyprland()
            ):
                # connect_sway must not even be consulted: nothing in this
                # environment claims sway is running.
                with mock.patch(
                    "pyguitest.ipc.connect_sway", side_effect=AssertionError
                ):
                    backend = for_compositor(Compositor.WLROOTS)
        self.assertIsInstance(backend, HyprlandBackend)

    def test_sway_signature_selects_sway(self):
        env = {"SWAYSOCK": "/run/sway.sock"}
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("pyguitest.ipc.connect_sway", return_value=FakeSway()):
                backend = for_compositor(Compositor.WLROOTS)
        self.assertIsInstance(backend, SwayBackend)

    def test_niri_signature_selects_niri(self):
        env = {"NIRI_SOCKET": "/run/niri.sock"}
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("pyguitest.ipc.connect_niri", return_value=FakeNiri()):
                backend = for_compositor(Compositor.WLROOTS)
        self.assertIsInstance(backend, NiriBackend)

    def test_niri_is_not_reached_by_a_sway_session(self):
        # The same regression the sway/Hyprland split covers: a niri
        # transport must not be built for a compositor that is not niri,
        # however many of these tools happen to be installed.
        env = {"SWAYSOCK": "/run/sway.sock"}
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("pyguitest.ipc.connect_sway", return_value=FakeSway()):
                with mock.patch(
                    "pyguitest.ipc.connect_niri", side_effect=AssertionError
                ):
                    backend = for_compositor(Compositor.WLROOTS)
        self.assertIsInstance(backend, SwayBackend)

    def test_no_signature_present_returns_none(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(for_compositor(Compositor.WLROOTS))


SUBSCRIBE_EVENTS = [
    {
        "change": "new",
        "container": {
            "id": 11,
            "name": "Untitled - Editor",
            "app_id": "gedit",
            "pid": 900,
        },
    },
    {
        "change": "title",
        "container": {
            "id": 11,
            "name": "README.md - Editor",
            "app_id": "gedit",
            "pid": 900,
        },
    },
    {
        "change": "close",
        "container": {
            "id": 11,
            "name": "README.md - Editor",
            "app_id": "gedit",
            "pid": 900,
        },
    },
]


class TestWindowEvents(unittest.TestCase):
    def setUp(self):
        self.gui = SwayBackend(FakeSway(events=SUBSCRIBE_EVENTS))

    def test_events_are_parsed_in_order(self):
        events = list(self.gui.window_events())
        self.assertEqual([e.change for e in events], ["new", "title", "close"])
        self.assertEqual(events[1].window.title, "README.md - Editor")
        self.assertEqual(events[0].window.pid, 900)

    def test_only_sway_declares_event_support(self):
        self.assertIn(Capability.WINDOW_EVENTS, self.gui.capabilities)
        hypr = HyprlandBackend(FakeHyprland())
        self.assertNotIn(Capability.WINDOW_EVENTS, hypr.capabilities)

    def test_wait_returns_an_already_open_window_without_waiting(self):
        # The race the polling version had: the window opens before the watch
        # starts and is never seen.
        found = self.gui.wait_for_window("Firefox")
        self.assertEqual(found.handle, 8)

    def test_wait_matches_a_window_that_appears_later(self):
        # The tree gains the window between the scan and the event, which
        # is what really happens when one opens: a fixture whose tree
        # never gains it is a window that opened and closed again, and
        # TestTheWaitDoesNotReturnAWindowThatHasAlreadyClosed is where
        # that belongs.
        gui = SwayBackend(
            FakeSway(
                trees=[
                    SWAY_TREE,
                    _sway_tree_plus(_sway_view(11, "Untitled - Editor")),
                ],
                events=SUBSCRIBE_EVENTS,
            )
        )
        found = gui.wait_for_window("Untitled")
        self.assertEqual(found.title, "Untitled - Editor")

    def test_wait_takes_the_last_of_several_same_titled_windows(self):
        # Session.find_window is find_windows(...)[-1] over this same
        # windows() list, so the first match is the wrong one: the two calls
        # would name different windows for one title.
        tree = {
            "id": 1,
            "name": "root",
            "nodes": [
                {
                    "id": 2,
                    "name": "HDMI-1",
                    "nodes": [
                        {
                            "id": 7,
                            "name": "Untitled Document",
                            "app_id": "editor",
                            "pid": 123,
                            "focused": False,
                            "rect": {"x": 0, "y": 0, "width": 960, "height": 1080},
                        },
                        {
                            "id": 9,
                            "name": "Untitled Document",
                            "app_id": "editor",
                            "pid": 456,
                            "focused": True,
                            "rect": {"x": 960, "y": 0, "width": 960, "height": 1080},
                        },
                    ],
                },
            ],
        }
        gui = SwayBackend(FakeSway(tree=tree))
        self.assertEqual(gui.wait_for_window("Untitled Document").handle, 9)

    def test_wait_matches_a_title_change(self):
        # Same window, renamed rather than opened -- and still listed when
        # the match is checked; see the comment above.
        gui = SwayBackend(
            FakeSway(
                trees=[
                    SWAY_TREE,
                    _sway_tree_plus(_sway_view(11, "README.md - Editor")),
                ],
                events=SUBSCRIBE_EVENTS,
            )
        )
        found = gui.wait_for_window(r"README\.md")
        self.assertEqual(found.handle, 11)

    def test_wait_returns_none_when_the_stream_ends_without_a_match(self):
        self.assertIsNone(self.gui.wait_for_window("NoSuchWindow"))

    def test_wait_bounds_the_total_wait_not_just_each_event(self):
        # timeout was previously accepted and never read at all, so a
        # caller waiting on a window that never appears blocked forever.
        found = self.gui.wait_for_window("NoSuchWindow", timeout=0.05)
        self.assertIsNone(found)

    def test_the_subscription_is_established_before_the_existing_scan(self):
        # The gap: the scan came first and the subscription second, so a
        # window that opened in between was in neither -- not in the list
        # that had already been read, and not in a stream that was not yet
        # listening -- and the call waited out its whole timeout for an
        # event that had been and gone. Asking in the other order leaves no
        # instant where nothing is watching.
        #
        # The order of the two calls is all this measures. Whether the
        # subscription is *registered* by the time `subscribe` returns
        # belongs to the transports and is pinned there: over real framing
        # by test_ipc's subscribe-acknowledgement tests for `SwaySocket`,
        # and by test_the_cli_subscription_is_confirmed_before_it_is_handed_back
        # for `SwayCLI`, whose only acknowledgement is the i3 IPC `tick`.
        # This fake answers instantly, as no compositor does.
        transport = FakeSway(events=SUBSCRIBE_EVENTS)
        SwayBackend(transport).wait_for_window("Untitled")
        self.assertEqual(transport.calls[:2], ["subscribe", "get_tree"])

    def test_the_subscription_is_still_established_on_the_existing_path(self):
        # Subscribing first means subscribing even where the scan answers
        # at once; what must not happen is the subscription outliving the
        # call. See TestSubscriptionUsesASeparateSocket for the closing.
        transport = FakeSway(events=SUBSCRIBE_EVENTS)
        gui = SwayBackend(transport)
        self.assertEqual(gui.wait_for_window("Firefox").handle, 8)
        self.assertEqual(transport.calls[:2], ["subscribe", "get_tree"])


class TestTheWaitDoesNotReturnAWindowThatHasAlreadyClosed(unittest.TestCase):
    """A queued `new` can name a window that is already gone.

    Measured live, headless sway 1.12 (2026-12-07): subscribe on a second
    socket, open a `foot` window, wait for it in `get_tree`, kill it, wait
    for it to leave `get_tree` -- and only then read the subscription. The
    backlog yields `new`, `title`, `focus` and `close` for that window, in
    that order, and the first three name an id `get_tree` no longer lists.
    End to end on the same session, with the open-and-close performed
    between the subscription and the scan (where the race really sits),
    `wait_for_window("ProbeA2", timeout=8)` returned
    `Window('ProbeA2', app_id='foot', pid=707435)` after 0.1 s, whose
    `geometry()` immediately raised `WindowNotFound: no window with id 7`.

    So the queued match is validated against the window list before it is
    returned -- the same question `cosmic.window_events` answers from its
    own `closed` flag, asked here the only way this transport can ask it.
    `window_events` itself is deliberately *not* validated (see
    `test_events_are_parsed_in_order`, where the default tree holds none
    of the ids it reports): there is no local state to consult, so it
    would cost a round trip per event, and the `close` that follows tells
    a subscriber the truth anyway. The wait is the one place a stale
    handle escapes to a caller as an answer.
    """

    def test_a_queued_new_for_a_window_that_has_gone_is_not_returned(self):
        transport = FakeSway(
            events=[
                _sway_event("new", 11, "Untitled - Editor"),
                _sway_event("close", 11, "Untitled - Editor"),
            ]
        )
        self.assertIsNone(SwayBackend(transport).wait_for_window("Untitled"))

    def test_a_match_the_scan_missed_but_that_is_still_open_is_returned(self):
        # The ordinary case the validation must not break: the window
        # opened after the scan read the tree, so the event is the only
        # notice of it -- and the re-read finds it.
        transport = FakeSway(
            trees=[SWAY_TREE, _sway_tree_plus(_sway_view(11, "Untitled - Editor"))],
            events=[_sway_event("new", 11, "Untitled - Editor")],
        )
        found = SwayBackend(transport).wait_for_window("Untitled")
        self.assertEqual(found.handle, 11)
        self.assertEqual(found.title, "Untitled - Editor")

    def test_a_spent_budget_takes_the_event_at_its_word(self):
        """The check is a `get_tree`, under its own ten-second timeout.

        With the caller's budget gone there is no time to ask, so it is
        skipped rather than overrunning the timeout the wait documents --
        the same guard `GnomeShellBackend` and `KWinEventsBackend` apply.
        Unverified is not "gone": the event said the window was there, and
        the alternative is discarding a real match on the way out.

        Asked of `_still_open` directly, because moving the clock far
        enough to expire the budget also expires the event stream's own
        deadline and leaves nothing to recheck.
        """
        # The default tree does not list id 11, so a check that runs at
        # all answers "gone".
        transport = FakeSway()
        gui = SwayBackend(transport)
        window = Window(handle=11, backend=gui, title="Untitled - Editor")
        self.assertFalse(gui._still_open(window))
        reads = transport.calls.count("get_tree")
        self.assertTrue(gui._still_open(window, deadline=time.monotonic() - 1))
        self.assertEqual(
            transport.calls.count("get_tree"),
            reads,
            "a spent budget still read the tree",
        )

    def test_the_liveness_check_is_capped_at_the_remaining_budget(self):
        """The skip is not enough on its own, as it was not for GNOME.

        With any budget left at all, however little, the `get_tree` used to
        go out under `ipc.DEFAULT_TIMEOUT` -- so a sway slow to answer could
        spend ten seconds inside a wait documented as lasting a hundred
        milliseconds. CodeRabbit raised it twice on PR #91. The budget has
        to reach the transport, and only the value arriving there shows it.
        """
        transport = FakeSway()
        gui = SwayBackend(transport)
        window = Window(handle=11, backend=gui, title="Untitled - Editor")
        deadline = time.monotonic() + 0.1
        gui._still_open(window, deadline=deadline)
        self.assertEqual(
            transport.tree_deadlines[-1],
            deadline,
            "the caller's budget never reached the transport",
        )
        # And an unbounded caller still gets the ambient default rather than
        # a budget invented here.
        gui._still_open(window)
        self.assertIsNone(transport.tree_deadlines[-1])

    def test_a_transport_that_times_out_takes_the_event_at_its_word(self):
        # A bound that expires is a check that did not run, which is the
        # reading every sibling backend gives an unverified scan: the match
        # the event reported must not be dropped because sway was slow.
        class Stalling(FakeSway):
            def get_tree(self, deadline=None):
                raise TimeoutError("sway did not answer inside the budget")

        gui = SwayBackend(Stalling())
        window = Window(handle=11, backend=gui, title="Untitled - Editor")
        self.assertTrue(
            gui._still_open(window, deadline=time.monotonic() + 0.1),
            "a timed-out check discarded a live match",
        )

    def test_the_wait_goes_on_after_a_match_that_had_already_closed(self):
        # "If its handle is gone, continue waiting within the original
        # deadline": the second Editor is the answer, not None.
        transport = FakeSway(
            trees=[
                SWAY_TREE,
                SWAY_TREE,
                _sway_tree_plus(_sway_view(12, "Untitled - Editor")),
            ],
            events=[
                _sway_event("new", 11, "Untitled - Editor"),
                _sway_event("close", 11, "Untitled - Editor"),
                _sway_event("new", 12, "Untitled - Editor"),
            ],
        )
        self.assertEqual(SwayBackend(transport).wait_for_window("Untitled").handle, 12)

    def test_the_window_list_is_only_re_read_for_a_match(self):
        # One extra round trip per *matching* event, not per event: the
        # cost lands on the call that is about to return.
        transport = FakeSway(events=SUBSCRIBE_EVENTS)
        SwayBackend(transport).wait_for_window("NoSuchWindow")
        self.assertEqual(transport.calls, ["subscribe", "get_tree"])


class TestTheSubscriptionsPayloadsAreClosedToo(unittest.TestCase):
    """Closing the WindowEvent stream has to reach the transport's payloads.

    The payload stream is what owns the subscription's real resource -- a
    `swaymsg -t subscribe` child for `ipc.SwayCLI`, the socket's streaming
    mode for `ipc.SwaySocket` -- and `ipc` primes it precisely so that
    closing it runs the `finally` that releases them. Nothing closed it:
    `_window_event_stream`'s own `finally` released the *transport* and
    left the payloads to reference counting, "which is exactly what
    `SwayBackend.wait_for_window`'s early return ... says it is not
    relying on" (`ipc.SwayCLI._payloads`). The fake holds its streams, so
    a collection cannot stand in for a deliberate close here.
    """

    def test_the_early_return_closes_the_payloads(self):
        transport = FakeSway(events=SUBSCRIBE_EVENTS)
        gui = SwayBackend(transport)
        self.assertEqual(gui.wait_for_window("Firefox").handle, 8)
        self.assertTrue(transport.subscriptions[0].closed)

    def test_an_abandoned_event_stream_closes_the_payloads(self):
        transport = FakeSway(events=SUBSCRIBE_EVENTS)
        events = SwayBackend(transport).window_events()
        next(events)
        self.assertFalse(transport.subscriptions[0].closed)
        events.close()
        self.assertTrue(transport.subscriptions[0].closed)

    def test_a_stream_read_to_the_end_closes_the_payloads(self):
        transport = FakeSway(events=SUBSCRIBE_EVENTS)
        self.assertTrue(list(SwayBackend(transport).window_events()))
        self.assertTrue(transport.subscriptions[0].closed)


class TestSubscriptionUsesASeparateSocket(unittest.TestCase):
    """A live socket transport must not share its connection with a stream.

    Once subscribe() puts a SwaySocket into event-streaming mode, any
    request() on that same connection reads an event frame as its reply.
    window_events() must open a second connection for the socket transport
    rather than reusing the one windows()/geometry() calls still need.
    """

    def setUp(self):
        self.primary = FakeSway(events=SUBSCRIBE_EVENTS)
        self.primary.path = "/run/user/1000/sway-ipc.sock"
        self.gui = SwayBackend(self.primary)

    def test_a_second_socket_is_opened_for_the_subscription(self):
        from unittest import mock

        second = FakeSway(events=SUBSCRIBE_EVENTS)
        second.close = mock.Mock()
        with mock.patch("pyguitest.ipc.SwaySocket", return_value=second) as make_socket:
            list(self.gui.window_events())
        make_socket.assert_called_once_with(path=self.primary.path)
        second.close.assert_called_once()

    def test_falls_back_to_the_shared_transport_if_a_second_socket_fails(self):
        from unittest import mock

        with mock.patch("pyguitest.ipc.SwaySocket", side_effect=OSError("busy")):
            events = list(self.gui.window_events())
        self.assertEqual([e.change for e in events], ["new", "title", "close"])

    def test_the_second_socket_is_closed_when_the_scan_answers_at_once(self):
        # `wait_for_window` subscribes before it scans, so the early return
        # on an already-open window now has a live subscription to drop --
        # `contextlib.closing` is what drops it. Left to garbage collection
        # the second connection stayed open for as long as the generator
        # object did, which on a long-running suite is every call's worth
        # of them.
        from unittest import mock

        second = FakeSway(events=SUBSCRIBE_EVENTS)
        second.close = mock.Mock()
        with mock.patch("pyguitest.ipc.SwaySocket", return_value=second):
            found = self.gui.wait_for_window("Firefox")
        self.assertEqual(found.handle, 8)
        second.close.assert_called_once()

    def test_the_public_call_opens_no_socket_until_it_is_iterated(self):
        # The policy the public `window_events` keeps on every backend: it
        # is a generator function, so an iterator a caller takes and never
        # reads from holds no second connection at all -- nothing to leak,
        # and nothing to release. `wait_for_window` is the only caller that
        # needs the subscription up front, and it uses the private pair.
        from unittest import mock

        with mock.patch("pyguitest.ipc.SwaySocket") as make_socket:
            events = self.gui.window_events()
            events.close()
        make_socket.assert_not_called()

    def test_a_started_generator_that_is_abandoned_closes_its_socket(self):
        # Once it *has* been started the socket is open, and closing or
        # dropping the iterator has to release it. The stream is primed one
        # step before it is handed over, which is what arms its `finally`:
        # a generator that never ran executes no cleanup at all.
        from unittest import mock

        second = FakeSway(events=SUBSCRIBE_EVENTS)
        second.close = mock.Mock()
        with mock.patch("pyguitest.ipc.SwaySocket", return_value=second):
            events = self.gui.window_events()
            next(events)
            second.close.assert_not_called()
            events.close()
        second.close.assert_called_once()

    def test_a_subscribe_that_fails_releases_the_socket_it_opened(self):
        # The window between opening the second connection and handing it
        # back: `_subscription_transport` has already connected, and the
        # SUBSCRIBE that follows is the part that can fail -- a refusal, or
        # a deadline that expires waiting for its acknowledgement. Without
        # the release the connection survives the raise with no owner, and
        # a caller retrying a bounded `wait_for_window` leaks one per
        # attempt. The error itself still has to arrive intact.
        from unittest import mock

        second = FakeSway()
        second.close = mock.Mock()
        second.subscribe = mock.Mock(side_effect=OSError("refused"))
        with mock.patch("pyguitest.ipc.SwaySocket", return_value=second):
            with self.assertRaises(OSError):
                self.gui._subscribe_window_events()
        second.close.assert_called_once()

    def test_an_interrupt_mid_subscribe_releases_the_socket_too(self):
        # `except BaseException`, not `except Exception`, and deliberately:
        # a Ctrl-C landing in the acknowledgement read is the likeliest way
        # this path is ever taken, and it is not an Exception.
        from unittest import mock

        second = FakeSway()
        second.close = mock.Mock()
        second.subscribe = mock.Mock(side_effect=KeyboardInterrupt)
        with mock.patch("pyguitest.ipc.SwaySocket", return_value=second):
            with self.assertRaises(KeyboardInterrupt):
                self.gui._subscribe_window_events()
        second.close.assert_called_once()

    def test_a_shared_transport_is_not_closed_when_subscribe_fails(self):
        # The other half of the same guard: on a transport with no path
        # there is no second connection, so the subscriber *is* the shared
        # one and releasing it would take the backend's only transport down
        # with a failed subscription. `_release` draws that line.
        from unittest import mock

        transport = FakeSway()
        transport.close = mock.Mock()
        transport.subscribe = mock.Mock(side_effect=OSError("refused"))
        gui = SwayBackend(transport)
        with self.assertRaises(OSError):
            gui._subscribe_window_events()
        transport.close.assert_not_called()

    def test_a_transport_with_no_path_needs_no_second_connection(self):
        # SwayCLI has no .path -- each subscribe() already spawns its own
        # process, so there is nothing to separate. FakeSway without a path
        # set stands in for that shape here.
        from unittest import mock

        with mock.patch("pyguitest.ipc.SwaySocket") as make_socket:
            list(SwayBackend(FakeSway(events=SUBSCRIBE_EVENTS)).window_events())
        make_socket.assert_not_called()


class TestMinimize(unittest.TestCase):
    def test_sway_uses_the_scratchpad(self):
        import copy

        # Restore reads the window's state first, so the fake has to show
        # the hidden state a real minimize leaves behind.
        hidden = copy.deepcopy(SWAY_TREE)
        hidden["nodes"][0]["nodes"][0]["nodes"][0]["visible"] = False
        transport = FakeSway(trees=[SWAY_TREE, hidden])
        gui = SwayBackend(transport)
        window = gui.windows()[-1]  # vim: focused, so listed last
        gui.minimize_window(window)
        self.assertIn("scratchpad", transport.commands[-1])
        gui.minimize_window(window, minimized=False)
        self.assertIn("show", transport.commands[-1])

    def test_sway_restore_is_not_a_toggle(self):
        # sway's own `scratchpad show` is a toggle for a criteria-matched
        # scratchpad window: shown-and-focused, it is hidden back. A
        # restore of an already-visible window must therefore issue no
        # command at all -- the defensive second restore used to vanish
        # the window under a success reply, and a never-minimized window
        # got sway's "not in the scratchpad" refusal for a state request
        # that was already satisfied.
        transport = FakeSway()
        gui = SwayBackend(transport)
        window = gui.windows()[0]
        gui.minimize_window(window, minimized=False)
        self.assertEqual(transport.commands, [])

    def test_hyprland_uses_a_special_workspace(self):
        transport = FakeHyprland()
        gui = HyprlandBackend(transport)
        gui.minimize_window(gui.windows()[0])
        self.assertIn("special:minimized,", transport.dispatched[-1])

    def test_hyprland_restore_targets_the_resolved_active_workspace(self):
        # Regression: restore used movetoworkspacesilent with "e+0" -- silent
        # moves the window without showing it (backwards for a restore), and
        # "e+0" means "the next empty workspace", not "the current one".
        transport = FakeHyprland(active_workspace_id=3)
        gui = HyprlandBackend(transport)
        gui.minimize_window(gui.windows()[0], minimized=False)
        dispatched = transport.dispatched[-1]
        self.assertTrue(dispatched.startswith("movetoworkspace "))
        self.assertNotIn("movetoworkspacesilent", dispatched)
        self.assertIn("3,", dispatched)

    def test_hyprland_restore_falls_back_when_active_workspace_is_unavailable(self):
        # An older Hyprland without the activeworkspace request should
        # degrade to the previous best-effort form rather than raising.
        transport = FakeHyprland()
        transport.active_workspace = None  # simulate a transport lacking it
        gui = HyprlandBackend(transport)
        gui.minimize_window(gui.windows()[0], minimized=False)
        self.assertIn("e+0,", transport.dispatched[-1])


KDOTOOL = {
    ("kdotool", "search", "."): "{aaa-1}\n{bbb-2}\n",
    ("kdotool", "getwindowname", "{aaa-1}"): "Dolphin\n",
    ("kdotool", "getwindowname", "{bbb-2}"): "Konsole\n",
    ("kdotool", "getwindowclassname", "{aaa-1}"): "org.kde.dolphin\n",
    ("kdotool", "getwindowclassname", "{bbb-2}"): "konsole\n",
    ("kdotool", "getwindowpid", "{aaa-1}"): "4021\n",
    ("kdotool", "getwindowpid", "{bbb-2}"): "4022\n",
    ("kdotool", "getactivewindow"): "{bbb-2}\n",
    (
        "kdotool",
        "getwindowgeometry",
        "{aaa-1}",
    ): "Window {aaa-1}\n  Position: 100,200 (screen: 0)\n  Geometry: 800x600\n",
    (
        "kdotool",
        "getwindowgeometry",
        "{ccc-3}",
    ): "Window {ccc-3}\n  Position: 545,274.5403238932292\n  Geometry: 911x580\n",
}


def _echoed(command, *handles):
    """The argv `_chained` sends: each read paired with its handle's echo."""
    argv = ["kdotool"]
    for handle in handles:
        argv += [command, handle, "getwindowid", handle]
    return tuple(argv)


class TestKdotool(unittest.TestCase):
    def setUp(self):
        from pyguitest.backends.windows import KdotoolBackend

        self.calls = []

        def runner(argv):
            self.calls.append(argv)
            return KDOTOOL.get(tuple(argv), "")

        self.gui = KdotoolBackend(runner=runner)

    def test_an_action_on_a_window_that_has_closed_says_so(self):
        # kdotool exits 0 in silence for one.
        gone = Window("{gone-9}", self.gui)
        for act in (
            self.gui.close_window,
            self.gui.activate_window,
            self.gui.minimize_window,
            lambda w: self.gui.move_window(w, 1, 2),
            lambda w: self.gui.resize_window(w, 300, 200),
        ):
            with self.assertRaises(WindowNotFound):
                act(gone)
        self.assertEqual({c[1] for c in self.calls}, {"getwindowgeometry"})

    def test_windows_are_listed_by_kwin_uuid(self):
        windows = self.gui.windows()
        self.assertEqual([w.title for w in windows], ["Dolphin", "Konsole"])
        self.assertEqual(windows[0].handle, "{aaa-1}")

    def test_windows_carry_app_id_from_classname(self):
        windows = self.gui.windows()
        self.assertEqual([w.app_id for w in windows], ["org.kde.dolphin", "konsole"])

    def test_windows_carry_the_pid_kwin_reports(self):
        # `kdotool getwindowpid` is in every release, so leaving `Window.pid`
        # None made `find_window(pid=app.pid)` match nothing on KDE.
        self.assertEqual([w.pid for w in self.gui.windows()], [4021, 4022])
        self.assertEqual(self.gui.active_window().pid, 4022)
        self.assertIn(Capability.WINDOW_PID, self.gui.capabilities)

    def test_a_window_whose_process_kwin_does_not_know_has_no_pid(self):
        # KWin answers 0 or -1, neither of which is a process.
        from pyguitest.backends.windows import KdotoolBackend

        for answer in ("0\n", "-1\n", "undefined\n", "\n", ""):
            with self.subTest(answer=answer):
                answers = dict(KDOTOOL)
                answers[("kdotool", "getwindowpid", "{bbb-2}")] = answer
                answers[
                    ("kdotool", "getwindowpid", "{aaa-1}", "getwindowpid", "{bbb-2}")
                ] = "4021\n" + answer
                gui = KdotoolBackend(runner=lambda argv: answers.get(tuple(argv), ""))  # noqa: B023
                self.assertEqual([w.pid for w in gui.windows()], [4021, None])
                self.assertIsNone(gui.active_window().pid)

    def test_a_failed_pid_lookup_costs_the_pid_and_nothing_else(self):
        from pyguitest.backends.windows import KdotoolBackend

        def failing_runner(argv):
            if argv[:2] == ["kdotool", "getwindowpid"]:
                raise PyGUITestError("boom")
            return KDOTOOL.get(tuple(argv), "")

        gui = KdotoolBackend(runner=failing_runner)
        self.assertEqual(
            [(w.title, w.pid) for w in gui.windows()],
            [("Dolphin", None), ("Konsole", None)],
        )
        self.assertIsNone(gui.active_window().pid)

    def test_app_id_is_empty_not_raising_when_classname_lookup_fails(self):
        from pyguitest.backends.windows import KdotoolBackend

        def failing_runner(argv):
            if argv[:2] == ["kdotool", "getwindowclassname"]:
                raise PyGUITestError("boom")
            return KDOTOOL.get(tuple(argv), "")

        gui = KdotoolBackend(runner=failing_runner)
        self.assertEqual([w.app_id for w in gui.windows()], ["", ""])

    def test_a_window_that_closes_mid_enumeration_does_not_kill_the_listing(self):
        # windows() runs one `getwindowname` per handle, so a window that
        # closes between the search and its own name lookup makes kdotool
        # exit non-zero -- and took the whole listing with it, where the
        # adjacent `getwindowclassname` lookup has always answered "".
        from pyguitest.backends.windows import KdotoolBackend

        def failing_runner(argv):
            if argv[:3] == ["kdotool", "getwindowname", "{aaa-1}"]:
                raise PyGUITestError("kdotool getwindowname failed (1): no such window")
            return KDOTOOL.get(tuple(argv), "")

        gui = KdotoolBackend(runner=failing_runner)
        self.assertEqual(
            [(w.handle, w.title) for w in gui.windows()],
            [("{aaa-1}", ""), ("{bbb-2}", "Konsole")],
        )

    def test_the_active_windows_title_survives_the_same_race(self):
        from pyguitest.backends.windows import KdotoolBackend

        def failing_runner(argv):
            if argv[:2] == ["kdotool", "getwindowname"]:
                raise PyGUITestError("kdotool getwindowname failed (1): no such window")
            return KDOTOOL.get(tuple(argv), "")

        gui = KdotoolBackend(runner=failing_runner)
        self.assertEqual(gui.active_window().title, "")

    def test_a_listing_is_five_spawns_not_two_plus_three_per_window(self):
        # Each kdotool invocation is a fork/exec plus KWin's D-Bus
        # scripting round trip (~50-200ms), so per-window title and class
        # reads made a 10-toplevel listing cost ~21 spawns and 1-4 seconds
        # -- overrunning find_window's own 0.5s poll interval. kdotool
        # chains commands the way xdotool does: one invocation per field.
        # The fifth spawn is `getactivewindow`, the ordering read -- a
        # fixed cost, not a per-window one, which is the property this
        # test holds.
        from pyguitest.backends.windows import KdotoolBackend

        # Each field is chained with its window's own `getwindowid` echo --
        # the framing `_chained` trusts instead of a line count.
        chained = dict(KDOTOOL)
        chained[_echoed("getwindowname", "{aaa-1}", "{bbb-2}")] = (
            "Dolphin\n{aaa-1}\nKonsole\n{bbb-2}\n"
        )
        chained[_echoed("getwindowclassname", "{aaa-1}", "{bbb-2}")] = (
            "org.kde.dolphin\n{aaa-1}\nkonsole\n{bbb-2}\n"
        )
        chained[_echoed("getwindowpid", "{aaa-1}", "{bbb-2}")] = (
            "4021\n{aaa-1}\n4022\n{bbb-2}\n"
        )
        calls = []

        def runner(argv):
            calls.append(argv)
            return chained[tuple(argv)]

        gui = KdotoolBackend(runner=runner)
        windows = gui.windows()
        # {bbb-2} is the active window (see KDOTOOL), so it lists last --
        # which here coincides with KWin's own order.
        self.assertEqual([w.title for w in windows], ["Dolphin", "Konsole"])
        self.assertEqual([w.app_id for w in windows], ["org.kde.dolphin", "konsole"])
        self.assertEqual([w.pid for w in windows], [4021, 4022])
        self.assertEqual(len(calls), 5)

    def test_an_empty_title_keeps_its_line_in_the_batch(self):
        from pyguitest.backends.windows import KdotoolBackend

        chained = dict(KDOTOOL)
        chained[_echoed("getwindowname", "{aaa-1}", "{bbb-2}")] = (
            "\n{aaa-1}\nKonsole\n{bbb-2}\n"
        )
        chained[_echoed("getwindowclassname", "{aaa-1}", "{bbb-2}")] = (
            "org.kde.dolphin\n{aaa-1}\nkonsole\n{bbb-2}\n"
        )
        gui = KdotoolBackend(runner=lambda argv: chained[tuple(argv)])
        self.assertEqual([w.title for w in gui.windows()], ["", "Konsole"])

    def test_a_batch_without_its_echoes_falls_back_to_per_window_reads(self):
        # An answer with no handle echoes in it -- a kdotool that dropped
        # them, or any shape surprise at all -- cannot say which value
        # belongs to which window, and trusting it would swap two windows'
        # fields. The fallback trades the speed back for the old,
        # known-correct per-window shape -- which is also what the setUp
        # fixture exercises, since it answers a chained argv with nothing.
        from pyguitest.backends.windows import KdotoolBackend

        chained = dict(KDOTOOL)
        chained[_echoed("getwindowname", "{aaa-1}", "{bbb-2}")] = "Dolphin\nKonsole\n"
        gui = KdotoolBackend(runner=lambda argv: chained.get(tuple(argv), ""))
        self.assertEqual([w.title for w in gui.windows()], ["Dolphin", "Konsole"])

    def test_a_title_equal_to_the_desktop_number_cannot_shift_the_batch(self):
        # The old framing counted lines, and the marked invocation's
        # terminator is the desktop number printed twice -- so a kdotool
        # old enough to lose the final answer, meeting a window titled
        # exactly that number, made the count come out right with "Beta"
        # silently assigned to the second window. The handle echoes make
        # the loss visible (the second echo is missing, the batch is
        # refused, the per-window reads answer), and with the echoes
        # intact a title carrying its own newline now survives the batch
        # whole instead of forcing the fallback.
        from pyguitest.backends.windows import KdotoolBackend

        answers = dict(KDOTOOL)
        answers[("kdotool", "getwindowname", "{aaa-1}")] = "Alpha\nBeta\n"
        answers[("kdotool", "getwindowname", "{bbb-2}")] = "1\n"

        truncated = dict(answers)
        truncated[_echoed("getwindowname", "{aaa-1}", "{bbb-2}")] = (
            "Alpha\nBeta\n{aaa-1}\n1\n"
        )
        gui = KdotoolBackend(runner=lambda argv: truncated.get(tuple(argv), ""))
        self.assertEqual([w.title for w in gui.windows()], ["Alpha\nBeta", "1"])

        intact = dict(answers)
        intact[_echoed("getwindowname", "{aaa-1}", "{bbb-2}")] = (
            "Alpha\nBeta\n{aaa-1}\n1\n{bbb-2}\n"
        )
        gui = KdotoolBackend(runner=lambda argv: intact.get(tuple(argv), ""))
        self.assertEqual([w.title for w in gui.windows()], ["Alpha\nBeta", "1"])

    def test_maximize_is_not_claimed(self):
        # kdotool's own README: windowstate is MISSING maximized_vert and
        # maximized_horz, and nothing reads state back -- so the capability
        # is withheld rather than approximated.
        from pyguitest.capabilities import Capability

        self.assertNotIn(Capability.WINDOW_MAXIMIZE, self.gui.capabilities)

    def test_close_runs_windowclose(self):
        # kdotool's documented close verb; KWin forwards it to the client
        # as an ordinary xdg close.
        self.gui.close_window("{aaa-1}")
        self.assertIn(["kdotool", "windowclose", "{aaa-1}"], self.calls)

    def test_xdotool_style_geometry_text_is_parsed(self):
        self.assertEqual(self.gui.geometry("{aaa-1}"), (100, 200, 800, 600))

    def test_geometry_rounds_a_mid_animation_fractional_position(self):
        # Live KWin can report a sub-pixel position while a window is still
        # animating into place; confirmed against a real Konsole window.
        self.assertEqual(self.gui.geometry("{ccc-3}"), (545, 275, 911, 580))

    def test_missing_geometry_is_an_error_not_a_silent_zero(self):
        with self.assertRaises(WindowNotFound):
            self.gui.geometry("{nope}")

    def test_active_window(self):
        active = self.gui.active_window()
        self.assertEqual(active.title, "Konsole")
        self.assertEqual(active.app_id, "konsole")

    def test_capabilities_exclude_what_kdotool_cannot_do(self):
        # No output enumeration, no event subscription.
        self.assertNotIn(Capability.SCREEN_INFO, self.gui.capabilities)
        self.assertNotIn(Capability.WINDOW_EVENTS, self.gui.capabilities)
        self.assertIn(Capability.WINDOW_GEOMETRY, self.gui.capabilities)

    def test_placement_commands(self):
        self.gui.move_window("{aaa-1}", 10, 20)
        self.assertEqual(
            self.calls[-1], ["kdotool", "windowmove", "{aaa-1}", "10", "20"]
        )
        self.gui.minimize_window("{aaa-1}")
        self.assertIn("windowminimize", self.calls[-1])

    def test_for_tool_now_maps_kdotool(self):
        from pyguitest.backends.windows import KdotoolBackend

        self.assertIsInstance(for_tool("kdotool"), KdotoolBackend)

    def test_viewable_is_refused_not_a_bare_notimplementederror(self):
        # kdotool has no mapped/visibility query, despite declaring
        # WINDOW_STATE for active_window's sake -- the per-operation refusal
        # has to live here, not in withholding the whole capability.
        with self.assertRaises(CapabilityUnsupported):
            self.gui.is_window_viewable("{aaa-1}")


class TestRunKdotool(unittest.TestCase):
    """The subprocess wrapper under `KdotoolBackend` and `KWinEventBackend`.

    Every other kdotool test injects a runner, which decides for itself what
    an answer looks like. The outputs here are the ones kdotool 0.1.0 to 0.3.0
    gave on Plasma 6.6: before 0.3.0 it could exit 0 having printed only the
    first part of an answer, or none of it.
    """

    END = ("get_desktop", "get_desktop")
    NO_IDS = (1, "", "Error: Unknown command: getwindowid\n")
    NO_END = (1, "", "Error: Unknown command: get_desktop\n")

    def _ask(self, argv, *answers, timeout=30.0):
        """Run `argv` against a kdotool giving `answers` in turn.

        Each is stdout, an exception, or `(returncode, stdout, stderr)`. The
        last one repeats. `self.asked` is every command line it was sent, and
        each one takes a second off a clock that only this moves.
        """
        from pyguitest.backends import windows

        self.asked = []

        def run(asked, **kwargs):
            answer = answers[min(len(self.asked), len(answers) - 1)]
            self.asked.append(tuple(asked[1:]))
            if isinstance(answer, BaseException):
                raise answer
            if isinstance(answer, str):
                answer = (0, answer, "")
            return subprocess.CompletedProcess(asked, *answer)

        with (
            mock.patch.object(windows.subprocess, "run", side_effect=run),
            mock.patch.object(
                windows.time, "monotonic", side_effect=lambda: float(len(self.asked))
            ),
        ):
            return windows.run_kdotool(["kdotool", *argv], timeout=timeout)

    def test_a_whole_listing_is_the_ids_search_would_print(self):
        self.assertEqual(
            self._ask(["search", "."], "{aaa-1}\n{bbb-2}\n1\n1\n"),
            "{aaa-1}\n{bbb-2}\n",
        )
        self.assertEqual(self.asked, [("search", ".", "getwindowid", "%@", *self.END)])

    def test_an_empty_or_cut_short_listing_is_asked_again(self):
        listing = "{aaa-1}\n{bbb-2}\n2\n2\n"
        for lost in ("", "{aaa-1}\n", "{aaa-1}\n{bbb-2}\n", listing[:-2]):
            with self.subTest(lost=lost):
                self.assertEqual(
                    self._ask(["search", "."], lost, listing), "{aaa-1}\n{bbb-2}\n"
                )
                self.assertEqual(len(self.asked), 2)

    def test_a_listing_before_0_2_2_is_read_off_the_geometry(self):
        # 0.2.0 and 0.2.1 have the marker but not `getwindowid`.
        first = "Window {aaa-1}\n  Position: 0,0\n  Geometry: 8x6\n"
        second = "Window {bbb-2}\n  Position: 1,1\n  Geometry: 8x6\n"
        self.assertEqual(
            self._ask(["search", "."], self.NO_IDS, first, f"{first}{second}1\n1\n"),
            "{aaa-1}\n{bbb-2}\n",
        )
        self.assertEqual(
            self.asked[1:],
            [("search", ".", "getwindowgeometry", "%@", *self.END)] * 2,
        )

    def test_a_desktop_with_no_windows_is_believed_the_first_time(self):
        self.assertEqual(self._ask(["search", "."], "1\n1\n"), "")
        self.assertEqual(len(self.asked), 1)

    def test_a_field_is_asked_again_until_it_is_whole(self):
        batch = ["getwindowname", "{aaa-1}", "getwindowname", "{bbb-2}"]
        for lost in ("", "Dolphin\n", "Dolphin\nKonsole\n", "Dolphin\nKonsole\n1\n"):
            with self.subTest(lost=lost):
                self.assertEqual(
                    self._ask(batch, lost, "Dolphin\nKonsole\n1\n1\n"),
                    "Dolphin\nKonsole\n",
                )
                self.assertEqual(self.asked, [(*batch, *self.END)] * 2)

    def test_a_title_that_is_a_number_is_not_taken_for_the_end(self):
        name = ["getwindowname", "{aaa-1}"]
        # The title and one of the two markers: not whole yet.
        self.assertEqual(self._ask(name, "2027\n1\n", "2027\n1\n1\n"), "2027\n")
        self.assertEqual(len(self.asked), 2)
        # A title ending in the desktop's number is not a marker either.
        self.assertEqual(self._ask(name, "Tab 1\n1\n", "Tab 1\n1\n1\n"), "Tab 1\n")
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self._ask(name, "1\n1\n1\n"), "1\n")

    def test_a_title_that_is_the_desktop_number_is_not_taken_for_the_end(self):
        # The last marker lost: the title and the first one read as both.
        geometry = "Window {aaa-1}\n  Position: 0,0\n  Geometry: 8x6\n1\n1\n"
        for command in ("getwindowname", "getwindowclassname"):
            with self.subTest(command=command):
                name = [command, "{aaa-1}"]
                self.assertEqual(
                    self._ask(name, "1\n1\n", geometry, "1\n1\n1\n"), "1\n"
                )
                self.assertEqual(
                    self.asked,
                    [
                        (*name, *self.END),
                        ("getwindowgeometry", "{aaa-1}", *self.END),
                        (*name, *self.END),
                    ],
                )

    def test_an_untitled_window_is_an_answer_the_first_time(self):
        self.assertEqual(self._ask(["getwindowname", "{aaa-1}"], "\n1\n1\n"), "\n")
        self.assertEqual(len(self.asked), 1)

    def test_a_window_that_has_gone_has_no_title_and_is_not_waited_on(self):
        self.assertEqual(self._ask(["getwindowname", "{aaa-1}"], "1\n1\n"), "")
        self.assertEqual(len(self.asked), 2)

    def test_checking_for_a_window_that_has_gone_stays_inside_the_timeout(self):
        with self.assertRaisesRegex(
            PyGUITestError, "getwindowname.* no complete answer in 1s"
        ):
            self._ask(["getwindowname", "{aaa-1}"], "1\n1\n", timeout=1.0)
        self.assertEqual(len(self.asked), 1)

    def test_geometry_of_a_window_that_has_gone_is_window_not_found(self):
        from pyguitest.backends import windows

        gone = subprocess.CompletedProcess(["kdotool"], 0, "1\n1\n", "")
        with (
            mock.patch.object(windows.subprocess, "run", return_value=gone),
            self.assertRaises(WindowNotFound),
        ):
            windows.KdotoolBackend().geometry("{gone}")

    def test_an_empty_active_window_is_asked_again(self):
        self.assertEqual(
            self._ask(["getactivewindow"], "", "", "{aaa-1}\n"), "{aaa-1}\n"
        )
        self.assertEqual(self.asked, [("getactivewindow",)] * 3)

    def test_nothing_focused_is_none_on_every_version(self):
        from pyguitest.backends import windows

        for version, complaint in (
            ("0.1.0 to 0.2.3", "Error: No such object path '/Scripting/Script4'"),
            (
                "0.3.0",
                "Error: Script error: TypeError: Cannot read property "
                "'internalId' of null",
            ),
        ):
            with self.subTest(version):
                failed = subprocess.CompletedProcess(["kdotool"], 1, "", complaint)
                with mock.patch.object(
                    windows.subprocess, "run", return_value=failed
                ) as run:
                    self.assertIsNone(windows.KdotoolBackend().active_window())
                self.assertEqual(run.call_count, 1)

    def test_0_1_0_is_asked_the_question_as_given(self):
        # An empty bare answer is now believed only when `get_desktop`
        # prints something (see `_answers_get_desktop`); a kdotool that
        # prints nothing there is the known liar, re-asked as before.
        search, name = ["search", "."], ["getwindowname", "{aaa-1}"]
        probe = ("get_desktop",)
        for argv, refusals, answer in (
            (search, [self.NO_IDS, self.NO_END], "{aaa-1}\n{bbb-2}\n"),
            (name, [self.NO_END], "\n"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self._ask(argv, *refusals, "", "", answer), answer)
                self.assertEqual(
                    self.asked[len(refusals) :],
                    [tuple(argv), probe, tuple(argv)],
                )

    def test_a_marker_less_empty_search_is_an_empty_desktop(self):
        # After both marked forms are refused, a bare `search .` printing
        # nothing is a real answer wherever kdotool still answers
        # `get_desktop`: a desktop with no windows. The lost-answer retry
        # -- built for versions that mark -- used to re-run it until the
        # deadline turned that valid empty listing into PyGUITestError.
        self.assertEqual(
            self._ask(["search", "."], self.NO_IDS, self.NO_END, "", "1\n"), ""
        )
        self.assertEqual(self.asked[2:], [("search", "."), ("get_desktop",)])

    def test_a_kdotool_that_never_answers_is_an_error(self):
        # 0.1.0 on Plasma 6.6 prints nothing for every command and exits 0,
        # which read as a desktop with no windows on it.
        for argv, answers in (
            (["search", "."], [""]),
            (["getwindowgeometry", "{aaa-1}"], ["Window {aaa-1}\n"]),
            (["getactivewindow"], [""]),
            (["search", "."], [self.NO_IDS, self.NO_END, ""]),
        ):
            with self.subTest(argv=argv, answers=answers):
                with self.assertRaisesRegex(PyGUITestError, "no complete answer in 5s"):
                    self._ask(argv, *answers, timeout=5.0)
                self.assertEqual(len(self.asked), 5)

    def test_an_action_runs_once_as_given(self):
        for argv in (
            ["windowactivate", "{aaa-1}"],
            ["windowmove", "{aaa-1}", "10", "20"],
            ["windowclose", "{aaa-1}"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self._ask(argv, ""), "")
                self.assertEqual(self.asked, [tuple(argv)])

    def test_any_other_failure_is_raised_at_once(self):
        for argv in (["search", "."], ["getactivewindow"], ["windowclose", "{a}"]):
            with self.subTest(argv=argv):
                with self.assertRaisesRegex(PyGUITestError, "Plasma 6 required"):
                    self._ask(argv, (1, "", "Plasma 6 required"))
                self.assertEqual(len(self.asked), 1)

    def test_the_timeout_covers_all_the_asking(self):
        from pyguitest.backends import windows

        given = []

        def run(asked, timeout, **kwargs):
            given.append(timeout)
            if len(given) == 3:
                raise subprocess.TimeoutExpired(asked, timeout)
            return subprocess.CompletedProcess(asked, 0, "", "")

        with (
            mock.patch.object(windows.subprocess, "run", side_effect=run),
            mock.patch.object(
                windows.time, "monotonic", side_effect=[100.0, 102.0, 104.5]
            ),
            self.assertRaisesRegex(PyGUITestError, "no complete answer in 5s"),
        ):
            windows.run_kdotool(["kdotool", "search", "."], timeout=5.0)
        self.assertEqual(given, [5.0, 3.0, 0.5])

    def test_a_kdotool_that_hangs_is_said_to_have_timed_out(self):
        with self.assertRaisesRegex(PyGUITestError, "timed out"):
            self._ask(["search", "."], subprocess.TimeoutExpired(["kdotool"], 30.0))
        self.assertEqual(len(self.asked), 1)

    def test_a_missing_kdotool_stays_an_oserror(self):
        with self.assertRaises(FileNotFoundError):
            self._ask(["search", "."], FileNotFoundError("kdotool"))


class TestHyprlandLuaDispatch(unittest.TestCase):
    """Hyprland 0.56 and later: a dispatch is Lua, and the old form is gone."""

    def setUp(self):
        self.transport = FakeHyprlandLua()
        self.gui = HyprlandBackend(self.transport)

    def test_activate_falls_through_to_the_lua_dispatcher(self):
        # The legacy string is tried once -- that is the probe -- and the Lua
        # form is what actually goes out.
        self.gui.activate_window(HYPR_CLIENTS[0]["address"])
        self.assertEqual(len(self.transport.dispatched), 2)
        self.assertEqual(
            self.transport.dispatched[0],
            f"focuswindow address:{HYPR_CLIENTS[0]['address']}",
        )
        self.assertEqual(
            self.transport.dispatched[1],
            f'hl.dsp.focus({{ window = "address:{HYPR_CLIENTS[0]["address"]}" }})',
        )

    def test_the_syntax_is_discovered_once_not_per_call(self):
        # Paying for the probe on every call would double every window
        # operation on a modern Hyprland.
        address = HYPR_CLIENTS[0]["address"]
        self.gui.activate_window(address)
        self.gui.activate_window(address)
        self.gui.activate_window(address)
        legacy = [c for c in self.transport.dispatched if not c.startswith("hl.dsp.")]
        lua = [c for c in self.transport.dispatched if c.startswith("hl.dsp.")]
        self.assertEqual(len(legacy), 1)
        self.assertEqual(len(lua), 3)

    def test_move_sends_a_position_as_x_and_y(self):
        self.gui.move_window(HYPR_CLIENTS[0]["address"], 400, 300)
        self.assertEqual(
            self.transport.dispatched[-1],
            "hl.dsp.window.move({ x = 400, y = 300, window = "
            f'"address:{HYPR_CLIENTS[0]["address"]}" }})',
        )

    def test_close_dispatches_closewindow_in_the_daemons_syntax(self):
        # The Lua spelling comes from the daemon's own enumeration of
        # hl.dsp.window (close, float, move, resize, ...), recorded in
        # docs/validation.md -- not guessed.
        address = HYPR_CLIENTS[0]["address"]
        self.gui.close_window(address)
        self.assertEqual(
            self.transport.dispatched[-1],
            f'hl.dsp.window.close({{ window = "address:{address}" }})',
        )

    def test_resize_sends_the_size_as_x_and_y(self):
        # Reads oddly beside move(), and is what the dispatcher accepts:
        # "Expected positions (x & y) or keep_aspect_ratio".
        self.gui.resize_window(HYPR_CLIENTS[0]["address"], 900, 700)
        self.assertEqual(
            self.transport.dispatched[-1],
            "hl.dsp.window.resize({ x = 900, y = 700, window = "
            f'"address:{HYPR_CLIENTS[0]["address"]}" }})',
        )

    def test_minimize_does_not_follow_the_window(self):
        # Not following is the whole point of minimizing this way: the window
        # goes to the special workspace without the view opening it there.
        # Spelled `follow = false`, as Hyprland's own bindings do -- not
        # `silent = true`, which the Lua dispatcher does not know and
        # ignores, so that the move followed the window and a focused window
        # minimized straight into an *open* special workspace. Measured live
        # on 0.56.2: with `silent` the monitor's specialWorkspace came back
        # as -98 "special:minimized"; with `follow = false` it stayed at 0.
        self.gui.minimize_window(HYPR_CLIENTS[0]["address"], True)
        self.assertIn("special:minimized", self.transport.dispatched[-1])
        self.assertIn("follow = false", self.transport.dispatched[-1])
        self.assertNotIn("silent", self.transport.dispatched[-1])

    def test_restoring_targets_the_active_workspace_and_follows(self):
        self.gui.minimize_window(HYPR_CLIENTS[0]["address"], False)
        last = self.transport.dispatched[-1]
        self.assertIn('workspace = "7"', last)
        self.assertNotIn("follow", last)

    def test_a_window_the_daemon_cannot_find_is_window_not_found(self):
        # The Lua dispatcher's reply, verbatim: focus on a gone window is a
        # warning string, not a failed request. Returned to a caller that
        # never reads it, that was a silent no-op.
        self.transport.reply = "warning: =[C]:-1: hl.focus: window not found"
        with self.assertRaises(WindowNotFound) as ctx:
            self.gui.activate_window(HYPR_CLIENTS[0]["address"])
        self.assertIn("window not found", str(ctx.exception))

    def test_any_other_refusal_is_a_typed_error_not_a_silent_return(self):
        self.transport.reply = "error: something the daemon did not like"
        with self.assertRaises(PyGUITestError) as ctx:
            self.gui.move_window(HYPR_CLIENTS[0]["address"], 1, 2)
        self.assertIn("did not like", str(ctx.exception))

    def test_a_legacy_hyprland_never_sees_the_lua_form(self):
        # The same backend against a daemon that accepts the old syntax must
        # not switch: discovery keys off the refusal, not off the version.
        transport = FakeHyprland()
        gui = HyprlandBackend(transport)
        gui.activate_window(HYPR_CLIENTS[0]["address"])
        gui.move_window(HYPR_CLIENTS[0]["address"], 1, 2)
        self.assertEqual(
            transport.dispatched,
            [
                f"focuswindow address:{HYPR_CLIENTS[0]['address']}",
                f"setfloating address:{HYPR_CLIENTS[0]['address']}",
                f"movewindowpixel exact 1 2,address:{HYPR_CLIENTS[0]['address']}",
            ],
        )

    def test_a_daemon_refusing_both_dialects_raises_rather_than_passing(self):
        """The branch no real Hyprland reaches, and the reason it is safe.

        Discovery sends the legacy form, reads a Lua parse complaint,
        remembers Lua and sends that instead -- and if *that* is refused
        too, there is nothing left to try. Measured live on Omarchy
        (Hyprland 0.56.2, 2026-12-17) that a current daemon takes the Lua
        form and every declared operation then works, so this case is
        defensive: it exists because `_COMMON` is declared unconditionally,
        and the audit's question about such a declaration is what happens
        when the thing it claims cannot be done. The answer must be a
        raise. A silent return is the failure this whole dispatch path was
        written for -- a torture run once lost 27 interactions to
        `activate_window` answering with an error string while reporting
        success.
        """
        transport = FakeHyprlandLua()
        transport.reply = "Invalid dispatcher"
        gui = HyprlandBackend(transport)
        with self.assertRaises(PyGUITestError) as caught:
            gui.activate_window(HYPR_CLIENTS[0]["address"])
        self.assertIn("Invalid dispatcher", str(caught.exception))
        # Both forms were tried, in that order, before giving up.
        self.assertEqual(len(transport.dispatched), 2)
        self.assertFalse(transport.dispatched[0].startswith("hl.dsp."))
        self.assertTrue(transport.dispatched[1].startswith("hl.dsp."))

    def test_move_and_resize_float_the_window_first(self):
        # Measured live on 0.56.2: a tiled window's position and size belong
        # to the layout, and the daemon answers "ok" to a pixel move of one
        # without moving it. Floated first, the same request lands exactly.
        # The same fact sway's backend already works around.
        address = HYPR_CLIENTS[0]["address"]
        self.gui.move_window(address, 100, 100)
        self.assertEqual(
            self.transport.dispatched[-2],
            f'hl.dsp.window.float({{ action = "on", window = "address:{address}" }})',
        )
        self.assertIn("window.move", self.transport.dispatched[-1])
        self.gui.resize_window(address, 500, 400)
        self.assertIn("window.float", self.transport.dispatched[-2])
        self.assertIn("window.resize", self.transport.dispatched[-1])


# Captured from a live two-output headless sway session (`WLR_BACKENDS=
# headless WLR_HEADLESS_OUTPUTS=2`), which is the rig these three tests
# need and no hardware provides: one output scaled to 2 and one moved to a
# negative origin, plus the shape a *disabled* output reports. Both facts
# were measured there rather than assumed -- see `SwayBackend.screens`.
SWAY_MEASURED_OUTPUTS = [
    {
        "name": "HEADLESS-2",
        "active": True,
        "scale": 1.0,
        "rect": {"x": -1000, "y": -50, "width": 1280, "height": 720},
    },
    {
        "name": "HEADLESS-1",
        "active": True,
        "scale": 2.0,
        "rect": {"x": 280, "y": -50, "width": 640, "height": 360},
    },
]

SWAY_DISABLED_OUTPUT = {
    "name": "HEADLESS-1",
    "active": False,
    "scale": None,
    "rect": {"x": 0, "y": 0, "width": 0, "height": 0},
}


class TestSwayOutputsAreReadInLogicalUnits(unittest.TestCase):
    """sway's `rect` is logical on both axes, and a dead output is zeros.

    Both measured on the headless session SWAY_MEASURED_OUTPUTS came from:
    scaling an output took its `rect` from 1280x720 to 640x360, and
    disabling one left it `active: false` with a zero rect and a *null*
    scale.
    """

    def test_desktop_region_matches_what_sway_reported(self):
        # The live reading: `desktop_region()` answered exactly this against
        # the real session, cross-checked against swaymsg's own JSON.
        gui = SwayBackend(FakeSway(outputs=SWAY_MEASURED_OUTPUTS))
        self.assertEqual(gui.desktop_region(), (-1000, -50, 1920, 720))

    def test_the_corner_is_not_assumed_to_be_the_origin(self):
        # sway does not normalise its layout; assuming (0, 0) would put
        # every locate_image match 1000px right of where it belongs.
        gui = SwayBackend(FakeSway(outputs=SWAY_MEASURED_OUTPUTS))
        x, y, _, _ = gui.desktop_region()
        self.assertEqual((x, y), (-1000, -50))

    def test_a_scaled_output_contributes_its_logical_size(self):
        # 640x360 is what sway reports for the 1280x720 panel at 200%, so
        # nothing here divides -- unlike kscreen and hyprland. A second
        # division would shrink this to 320x180.
        gui = SwayBackend(FakeSway(outputs=[SWAY_MEASURED_OUTPUTS[1]]))
        self.assertEqual(gui.desktop_region(), (280, -50, 640, 360))

    def test_a_disabled_output_is_not_a_screen(self):
        # It used to be: reported straight through, a switched-off output
        # was a zero-sized Screen carrying `scale=None` -- a value every
        # arithmetic caller of screens() divides by.
        gui = SwayBackend(
            FakeSway(outputs=[SWAY_MEASURED_OUTPUTS[0], SWAY_DISABLED_OUTPUT])
        )
        self.assertEqual([s.name for s in gui.screens()], ["HEADLESS-2"])
        self.assertNotIn(None, [s.scale for s in gui.screens()])

    def test_a_disabled_output_does_not_pull_the_corner_to_zero(self):
        # The zero rect is the hazard: merged in, it drags the layout's
        # corner from (-1000, -50) back to (0, 0) and reports a desktop
        # 1000px wider than it is.
        gui = SwayBackend(
            FakeSway(outputs=[SWAY_MEASURED_OUTPUTS[0], SWAY_DISABLED_OUTPUT])
        )
        self.assertEqual(gui.desktop_region(), (-1000, -50, 1280, 720))

    def test_no_output_at_all_is_none(self):
        self.assertIsNone(SwayBackend(FakeSway(outputs=[])).desktop_region())


class TestHyprlandDesktopRegion(unittest.TestCase):
    """Hyprland answers in two units at once, and only one gets divided.

    `x`/`y` are the logical layout position; `width`/`height` are the
    unrotated physical mode. See `HyprlandBackend.screens` for the
    measurement behind the quarter-turn swap.
    """

    @staticmethod
    def _monitors(*monitors):
        transport = mock.Mock()
        transport.monitors.return_value = list(monitors)
        return HyprlandBackend(transport)

    def test_one_unscaled_monitor_is_its_own_rectangle(self):
        gui = self._monitors(
            {"name": "DP-1", "x": 0, "y": 0, "width": 2560, "height": 1440}
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 2560, 1440))

    def test_a_scaled_monitor_answers_logical_pixels(self):
        gui = self._monitors(
            {"name": "DP-1", "x": 0, "y": 0, "width": 2560, "height": 1440, "scale": 2}
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 1280, 720))

    def test_the_origin_is_already_logical_and_is_not_divided(self):
        # The asymmetry that makes this worth a test of its own: each origin
        # already accounts for its neighbours' *logical* widths, so dividing
        # it as well stacks the monitors.
        gui = self._monitors(
            {"name": "DP-1", "x": 0, "y": 0, "width": 2560, "height": 1440, "scale": 2},
            {
                "name": "DP-2",
                "x": 1280,
                "y": 0,
                "width": 2560,
                "height": 1440,
                "scale": 2,
            },
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 2560, 720))

    def test_a_quarter_turned_monitor_swaps_before_dividing(self):
        gui = self._monitors(
            {
                "name": "VGA-1",
                "x": 0,
                "y": 0,
                "width": 1920,
                "height": 1080,
                "scale": 2,
                "transform": 1,
            }
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 540, 960))

    def test_the_region_and_the_screen_agree_on_the_size(self):
        # One field, one unit: these two read the same records and must not
        # drift, which is why both go through `_monitor_rects`.
        gui = self._monitors(
            {
                "name": "VGA-1",
                "x": 0,
                "y": 0,
                "width": 1920,
                "height": 1080,
                "scale": 1.5,
                "transform": 3,
            }
        )
        (screen,) = gui.screens()
        _, _, width, height = gui.desktop_region()
        self.assertEqual((width, height), (screen.width, screen.height))

    def test_no_monitors_is_none(self):
        self.assertIsNone(self._monitors().desktop_region())


class TestNiriDesktopRegion(unittest.TestCase):
    """niri reports origin and size in one already-logical record.

    The origins are the same ones `_output_origins` has always used to turn
    a workspace-relative window position into a screen coordinate, so the
    space they live in is the space `geometry()` answers in.
    """

    @staticmethod
    def _outputs(outputs):
        transport = mock.Mock()
        transport.outputs.return_value = outputs
        return NiriBackend(transport)

    def test_one_output_is_its_own_logical_rectangle(self):
        gui = self._outputs(
            {
                "Virtual-1": {
                    "name": "Virtual-1",
                    "logical": {
                        "x": 0,
                        "y": 0,
                        "width": 1280,
                        "height": 800,
                        "scale": 2.0,
                    },
                }
            }
        )
        # Already logical at scale 2: nothing is divided here.
        self.assertEqual(gui.desktop_region(), (0, 0, 1280, 800))

    def test_two_outputs_merge(self):
        gui = self._outputs(
            {
                "DP-1": {"logical": {"x": 0, "y": 0, "width": 2560, "height": 1440}},
                "HDMI-A-1": {
                    "logical": {"x": 2560, "y": 200, "width": 1920, "height": 1080}
                },
            }
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 4480, 1440))

    def test_a_disabled_output_has_no_logical_record_and_is_skipped(self):
        gui = self._outputs(
            {
                "Virtual-1": {
                    "logical": {"x": 0, "y": 0, "width": 1280, "height": 800}
                },
                "Virtual-2": {"logical": None},
            }
        )
        self.assertEqual(gui.desktop_region(), (0, 0, 1280, 800))
        self.assertEqual(len(gui.screens()), 1)

    def test_no_outputs_is_none(self):
        self.assertIsNone(self._outputs({}).desktop_region())


class TestWindowOrderPutsTheFocusedWindowLast(unittest.TestCase):
    """The ordering `find_window` reads off the tail, on every backend here.

    `Session.find_window` returns the *last* match as the topmost, and none
    of these three publishes a stacking order to answer that from.
    """

    @staticmethod
    def _sway_tree(*views):
        """A bare tree holding exactly `views`, no fixture windows."""
        return {
            "id": 1,
            "name": "root",
            "nodes": [
                {
                    "id": 2,
                    "name": "HDMI-1",
                    "nodes": list(views),
                    "floating_nodes": [],
                }
            ],
            "floating_nodes": [],
        }

    def test_sway_moves_the_focused_view_last(self):
        front = {**_sway_view(71, "Editor"), "focused": True}
        back = _sway_view(72, "Editor")
        gui = SwayBackend(FakeSway(tree=self._sway_tree(front, back)))
        self.assertEqual([w.handle for w in gui.windows()], [72, 71])

    def test_sway_keeps_tree_order_with_nothing_focused(self):
        gui = SwayBackend(
            FakeSway(tree=self._sway_tree(_sway_view(71, "a"), _sway_view(72, "b")))
        )
        self.assertEqual([w.handle for w in gui.windows()], [71, 72])

    def test_hyprland_moves_only_the_focused_client(self):
        clients = [
            {**HYPR_CLIENTS[0], "address": "0x1", "focusHistoryID": 0},
            {**HYPR_CLIENTS[0], "address": "0x2", "focusHistoryID": 1},
            {**HYPR_CLIENTS[0], "address": "0x3", "focusHistoryID": 2},
        ]
        gui = HyprlandBackend(FakeHyprland(clients=clients))
        self.assertEqual([w.handle for w in gui.windows()], ["0x2", "0x3", "0x1"])

    def test_hyprland_keeps_its_own_order_when_no_client_claims_focus(self):
        # -1 is a client never focused; a missing field is an older Hyprland.
        clients = [
            {**HYPR_CLIENTS[0], "address": "0x1", "focusHistoryID": -1},
            {**HYPR_CLIENTS[0], "address": "0x2"},
        ]
        clients[1].pop("focusHistoryID", None)
        gui = HyprlandBackend(FakeHyprland(clients=clients))
        self.assertEqual([w.handle for w in gui.windows()], ["0x1", "0x2"])

    def test_kdotool_moves_the_active_window_last(self):
        from pyguitest.backends.windows import KdotoolBackend

        answers = dict(KDOTOOL)
        answers[("kdotool", "getactivewindow")] = "{aaa-1}\n"
        gui = KdotoolBackend(runner=lambda argv: answers.get(tuple(argv), ""))
        self.assertEqual([w.handle for w in gui.windows()], ["{bbb-2}", "{aaa-1}"])

    def test_kdotool_keeps_kwin_order_when_the_active_read_fails(self):
        # Best-effort like _chained: an ordering read is not worth failing
        # the listing over.
        from pyguitest.backends.windows import KdotoolBackend

        def runner(argv):
            if argv == ["kdotool", "getactivewindow"]:
                raise PyGUITestError("boom")
            return KDOTOOL.get(tuple(argv), "")

        gui = KdotoolBackend(runner=runner)
        self.assertEqual([w.handle for w in gui.windows()], ["{aaa-1}", "{bbb-2}"])


if __name__ == "__main__":
    unittest.main()
