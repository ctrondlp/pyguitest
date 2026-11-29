"""Compositor IPC backends, tested against recorded output.

The risk here is parsing, not subprocess: sway nests views inside layout
containers that must not be mistaken for windows, and Hyprland reports geometry
as separate `at` and `size` pairs, and niri reports a position relative to the
workspace view rather than the screen.
"""

import json
import unittest
from unittest import mock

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
    """Stands in for a sway IPC transport."""

    def __init__(self, tree=None, outputs=None, events=()):
        self.tree = tree if tree is not None else SWAY_TREE
        self.outputs = outputs if outputs is not None else SWAY_OUTPUTS
        self.events = list(events)
        self.commands = []

    def get_tree(self):
        return self.tree

    def get_outputs(self):
        return self.outputs

    def run_command(self, command):
        self.commands.append(command)
        # Per-command success flags are what sway really answers; `reply`
        # lets a test hand back a refusal or the CLI transport's text.
        return getattr(self, "reply", [])

    def subscribe(self, events=("window",), deadline=None):
        yield from self.events

    def close(self):
        pass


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


class FakeNiri:
    """Stands in for a niri IPC transport."""

    def __init__(self, windows=None, outputs=None, workspaces=None, events=()):
        self._windows = windows if windows is not None else NIRI_WINDOWS
        self._outputs = outputs if outputs is not None else NIRI_OUTPUTS
        self._workspaces = workspaces if workspaces is not None else NIRI_WORKSPACES
        self.events = list(events)
        self.actions = []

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
        yield from self.events

    def close(self):
        pass


class TestSway(unittest.TestCase):
    def setUp(self):
        self.transport = FakeSway()
        self.gui = SwayBackend(self.transport)

    def test_layout_containers_are_not_windows(self):
        # Node 5 is a split container: it has a null name and no pid.
        windows = self.gui.windows()
        self.assertEqual([w.title for w in windows], ["vim", "Firefox"])
        self.assertNotIn(5, [w.handle for w in windows])

    def test_windows_carry_app_id_and_pid(self):
        vim = self.gui.windows()[0]
        self.assertEqual(vim.app_id, "foot")
        self.assertEqual(vim.pid, 123)

    def test_close_sends_kill_to_the_container(self):
        # sway's `kill` is the graceful xdg close -- the surface gets a
        # close event and the application keeps its "Save changes?" say --
        # not a process kill, despite the name.
        self.gui.close_window(self.gui.windows()[0])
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
        self.gui.close_window(self.gui.windows()[0])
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
        self.assertEqual(self.gui.geometry(self.gui.windows()[1]), (960, 0, 960, 1080))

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
        self.assertFalse(gui.is_window_viewable(gui.windows()[0]))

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
        window = self.gui.windows()[0]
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
        window = self.gui.windows()[0]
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
        self.assertEqual(
            calls,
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
        gui = NiriBackend(FakeNiri(events=NIRI_EVENTS))
        events = list(gui.window_events())
        # The unfocus event carries a null id -- focus moved to a
        # layer-shell surface, which is not a window -- and is dropped.
        self.assertEqual([e.change for e in events], ["new", "title", "focus", "close"])
        self.assertEqual(events[0].window.title, "Editor")
        self.assertEqual(events[1].window.title, "README.md - Editor")

    def test_first_sighting_of_an_id_is_new_and_later_ones_are_title(self):
        # WindowOpenedOrChanged is one event for both cases and niri does
        # not say which; the id is the only thing that distinguishes them.
        gui = NiriBackend(FakeNiri(events=NIRI_EVENTS[:2]))
        self.assertEqual([e.change for e in gui.window_events()], ["new", "title"])

    def test_wait_for_window_returns_an_already_open_window(self):
        self.assertEqual(self.gui.wait_for_window("Fire.*").title, "Firefox")

    def test_wait_for_window_waits_for_one_that_appears(self):
        gui = NiriBackend(FakeNiri(windows=[], events=NIRI_EVENTS))
        self.assertEqual(gui.wait_for_window("README").title, "README.md - Editor")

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


class TestHyprland(unittest.TestCase):
    def setUp(self):
        self.transport = FakeHyprland()
        self.gui = HyprlandBackend(self.transport)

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
        self.assertEqual([w.title for w in backend.windows()], ["vim", "Firefox"])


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


if __name__ == "__main__":
    unittest.main()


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
        found = self.gui.wait_for_window("Untitled")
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
        found = self.gui.wait_for_window(r"README\.md")
        self.assertEqual(found.handle, 11)

    def test_wait_returns_none_when_the_stream_ends_without_a_match(self):
        self.assertIsNone(self.gui.wait_for_window("NoSuchWindow"))

    def test_wait_bounds_the_total_wait_not_just_each_event(self):
        # timeout was previously accepted and never read at all, so a
        # caller waiting on a window that never appears blocked forever.
        found = self.gui.wait_for_window("NoSuchWindow", timeout=0.05)
        self.assertIsNone(found)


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
        transport = FakeSway()
        gui = SwayBackend(transport)
        window = gui.windows()[0]
        gui.minimize_window(window)
        self.assertIn("scratchpad", transport.commands[-1])
        gui.minimize_window(window, minimized=False)
        self.assertIn("show", transport.commands[-1])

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


class TestKdotool(unittest.TestCase):
    def setUp(self):
        from pyguitest.backends.windows import KdotoolBackend

        self.calls = []

        def runner(argv):
            self.calls.append(argv)
            return KDOTOOL.get(tuple(argv), "")

        self.gui = KdotoolBackend(runner=runner)

    def test_windows_are_listed_by_kwin_uuid(self):
        windows = self.gui.windows()
        self.assertEqual([w.title for w in windows], ["Dolphin", "Konsole"])
        self.assertEqual(windows[0].handle, "{aaa-1}")

    def test_windows_carry_app_id_from_classname(self):
        windows = self.gui.windows()
        self.assertEqual([w.app_id for w in windows], ["org.kde.dolphin", "konsole"])

    def test_app_id_is_empty_not_raising_when_classname_lookup_fails(self):
        from pyguitest.backends.windows import KdotoolBackend

        def failing_runner(argv):
            if argv[:2] == ["kdotool", "getwindowclassname"]:
                raise PyGUITestError("boom")
            return KDOTOOL.get(tuple(argv), "")

        gui = KdotoolBackend(runner=failing_runner)
        self.assertEqual([w.app_id for w in gui.windows()], ["", ""])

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
        # No pid lookup, no output enumeration, no event subscription.
        self.assertNotIn(Capability.WINDOW_PID, self.gui.capabilities)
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
