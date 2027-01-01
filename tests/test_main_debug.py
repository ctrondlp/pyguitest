"""`pyguitest debug` -- the diagnostic dump a bug report should carry.

Exercises _debug_data/_format_debug directly rather than only through main(),
so a broken field is caught at the function that produces it rather than
buried in a hundred lines of text output.
"""

import contextlib
import dataclasses
import io
import json
import unittest
from unittest import mock

import pyguitest
from pyguitest.__main__ import (
    _debug_data,
    _env_field_value,
    _format_debug,
    _libei_status,
    _os_release_pretty,
    _sandbox_kind,
    main,
)
from pyguitest.capabilities import Capability, CapabilitySet

_probe_patch = None


def setUpModule():
    """Never let these unit tests run the live GSettings probe.

    Two reasons, and the second is the one that bites. It is a unit test
    against a fake session, so reading the developer's real desktop
    settings would make the result depend on the machine. And the probe
    imports PyGObject: importing Gio anywhere in the test process
    initialises GLib and caches its session-bus connection, which then
    breaks tests/test_portal_dbusmock.py -- those swap
    DBUS_SESSION_BUS_ADDRESS for a private dbus-daemon and get handed the
    cached connection to the *real* bus instead. That failure surfaces as
    two unrelated portal tests failing only when the whole suite runs in
    order, which is a genuinely nasty thing to debug; hence pinning it
    here at the source.
    """
    global _probe_patch
    _probe_patch = [
        mock.patch("pyguitest.__main__.toolkit_accessibility", return_value=None),
        # Same argument for the accessibility-bus probe: it shells out to
        # gdbus against whatever bus this machine happens to have, and a
        # unit test against a fake session must not depend on that.
        mock.patch("pyguitest.__main__.a11y_bus_probe", return_value=True),
        # Same again for the Chromium probe: it shells out to gdbus
        # against whatever accessibility bus this machine has.
        mock.patch(
            "pyguitest.__main__.assistive_technology_enabled", return_value=False
        ),
    ]
    for patcher in _probe_patch:
        patcher.start()


def tearDownModule():
    for patcher in _probe_patch or []:
        patcher.stop()


class _FakeBackend:
    name = "fake"

    def report(self):
        return "fake backend report"


class _BareBackend:
    """A backend with no report() -- most of them, composite is the exception."""

    name = "bare"


class _FakeX11Backend:
    """An x11 member exposing the AltGr width-source probe `debug` reads."""

    name = "x11"

    def __init__(self, widths):
        self._widths = widths

    def altgr_width_source(self):
        return self._widths


_SERVER_WIDTHS = {
    "source": "server XkbGetMap",
    "server_xkbgetmap": True,
    "libxkbcommon": True,
    "reduced_guarantee": False,
}
_REDUCED_WIDTHS = {
    "source": "flattened core map (reduced guarantee)",
    "server_xkbgetmap": False,
    "libxkbcommon": False,
    "reduced_guarantee": True,
}


class _FakeGui:
    def __init__(self, environment, backend=None):
        self.environment = environment
        self.backend = backend or _FakeBackend()
        self.capabilities = CapabilitySet(
            {Capability.PROCESS_LAUNCH, Capability.TIMING}
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _environment(**overrides):
    """A GNOME Wayland Environment, whatever machine the suite runs on.

    `_platform` is pinned because `_classify` asks it first and, on Windows,
    asks nothing else -- so this fixture became a WIN32 session there and the
    serialization tests asserted "wayland" against "win32".

    The six discovery fields are pinned for the same reason, one machine
    further on: `detect` looks for real tools on the real `PATH`, so this
    fixture described the host rather than a fixed desktop. It cost a
    failure that only appears on *some* machines --
    `test_only_the_image_tools_are_listed` asserts that no "input tools"
    line is printed for a Windows session, and on a box whose only
    discovered input tool is keymap-unsafe, `detect` adds a note naming it,
    the dump prints the notes, and the substring matches from there. The
    tools a developer happens to have installed are not the subject of any
    test in this file; `image_tools` carries a value because the Windows
    dump is meant to list that one group, and anything caring about the
    rest passes its own.
    """
    with mock.patch("pyguitest.session._platform", return_value="linux"):
        base = pyguitest.detect(
            {"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "GNOME"}
        )
    pinned = {
        "input_tools": (),
        "capture_tools": (),
        "window_tools": (),
        "image_tools": ("compare", "magick"),
        "clipboard_tools": (),
        "notes": (),
        **overrides,
    }
    return dataclasses.replace(base, **pinned)


class TestEnvFieldValue(unittest.TestCase):
    def test_enum_fields_are_unwrapped_to_their_value(self):
        self.assertEqual(_env_field_value(pyguitest.SessionType.WAYLAND), "wayland")
        self.assertEqual(_env_field_value(pyguitest.Compositor.MUTTER), "mutter")

    def test_other_values_pass_through_unchanged(self):
        self.assertIs(_env_field_value(True), True)
        self.assertEqual(_env_field_value(("a", "b")), ("a", "b"))


class TestSandboxKind(unittest.TestCase):
    def test_flatpak_is_detected(self):
        with mock.patch("os.path.exists", side_effect=lambda p: p == "/.flatpak-info"):
            self.assertEqual(_sandbox_kind(), "flatpak")

    def test_containerenv_is_detected(self):
        with mock.patch(
            "os.path.exists", side_effect=lambda p: p == "/run/.containerenv"
        ):
            self.assertEqual(_sandbox_kind(), "toolbox/podman")

    def test_dockerenv_is_detected(self):
        with mock.patch("os.path.exists", side_effect=lambda p: p == "/.dockerenv"):
            self.assertEqual(_sandbox_kind(), "docker")

    def test_bare_metal_reports_none(self):
        with mock.patch("os.path.exists", return_value=False):
            self.assertIsNone(_sandbox_kind())


class TestOsReleasePretty(unittest.TestCase):
    def test_pretty_name_wins(self):
        path = mock.Mock()
        path.read_text.return_value = (
            'NAME="Fedora Linux"\nVERSION_ID=44\n'
            'PRETTY_NAME="Fedora Linux 44 (Workstation Edition)"\n'
        )
        self.assertEqual(
            _os_release_pretty(path), "Fedora Linux 44 (Workstation Edition)"
        )

    def test_falls_back_to_name_and_version(self):
        path = mock.Mock()
        path.read_text.return_value = 'NAME="Arch Linux"\nVERSION_ID="20260101"\n'
        self.assertEqual(_os_release_pretty(path), "Arch Linux 20260101")

    def test_name_alone_is_enough(self):
        path = mock.Mock()
        path.read_text.return_value = 'NAME="Arch Linux"\n'
        self.assertEqual(_os_release_pretty(path), "Arch Linux")

    def test_missing_file_reports_none(self):
        path = mock.Mock()
        path.read_text.side_effect = OSError
        self.assertIsNone(_os_release_pretty(path))


class TestDebugData(unittest.TestCase):
    def test_reports_the_backend_and_pyguitest_version(self):
        data = _debug_data(_FakeGui(_environment()))
        self.assertEqual(data["backend"], "fake")
        self.assertEqual(data["pyguitest_version"], pyguitest.__version__)
        self.assertIn("fake backend report", data["backend_report"])

    def test_focus_tracking_is_probed_and_reported(self):
        gui = _FakeGui(_environment())
        gui.focus_tracking_works = lambda: True
        self.assertIs(_debug_data(gui)["focus_tracking"], True)
        gui.focus_tracking_works = lambda: False
        self.assertIs(_debug_data(gui)["focus_tracking"], False)

    def test_focus_tracking_is_none_when_the_probe_cannot_run(self):
        # A backend with no element tree cannot answer the question at all,
        # which is a different report from "asked, and focus is not
        # published" -- the diagnostic must not fail either way.
        gui = _FakeGui(_environment())

        def explode():
            raise RuntimeError("no element tree here")

        gui.focus_tracking_works = explode
        self.assertIsNone(_debug_data(gui)["focus_tracking"])

    def test_toolkit_accessibility_is_reported_whatever_it_says(self):
        # All three answers reach the dump. None is "could not ask" -- no
        # PyGObject, or no GNOME schemas -- and is not the same report as
        # "asked, and it is off", which is what makes elements invisible on
        # KDE. setUpModule pins the probe, so each value is set explicitly.
        gui = _FakeGui(_environment())
        for value in (True, False, None):
            with self.subTest(value=value):
                with mock.patch(
                    "pyguitest.__main__.toolkit_accessibility", return_value=value
                ):
                    self.assertIs(_debug_data(gui)["toolkit_accessibility"], value)

    def test_environment_lists_every_field_true_and_false(self):
        # Regression risk this guards against: summary() only prints
        # mechanisms that are True, which is exactly wrong for a bug
        # report -- has_uinput=True, uinput_writable=False (the most common
        # input failure there is) is invisible in that filtered view.
        env = _environment(has_uinput=True, uinput_writable=False)
        data = _debug_data(_FakeGui(env))
        self.assertIs(data["environment"]["has_uinput"], True)
        self.assertIs(data["environment"]["uinput_writable"], False)

    def test_enum_fields_serialize_to_their_string_value(self):
        data = _debug_data(_FakeGui(_environment()))
        self.assertEqual(data["environment"]["session_type"], "wayland")
        self.assertEqual(data["environment"]["compositor"], "mutter")

    def test_json_round_trips(self):
        # json has no tuple type, so tuples (input_tools, notes, ...) come
        # back as lists -- not a bug, but this comparison has to look past
        # it rather than assert equality of the raw structures.
        data = _debug_data(_FakeGui(_environment()))
        redumped = json.loads(json.dumps(data))

        def _listify(value):
            if isinstance(value, tuple | list):
                return [_listify(v) for v in value]
            if isinstance(value, dict):
                return {k: _listify(v) for k, v in value.items()}
            return value

        self.assertEqual(redumped, _listify(data))

    def test_backend_report_is_none_when_the_backend_has_none(self):
        data = _debug_data(_FakeGui(_environment(), backend=_BareBackend()))
        self.assertIsNone(data["backend_report"])

    def test_x11_altgr_widths_reported_for_an_x11_backend(self):
        gui = _FakeGui(_environment(), backend=_FakeX11Backend(_SERVER_WIDTHS))
        self.assertEqual(_debug_data(gui)["x11_altgr_widths"], _SERVER_WIDTHS)

    def test_x11_altgr_widths_is_none_off_x11(self):
        # The default fake backend is not named "x11", so the question does
        # not arise and the field is absent (None), not a guessed answer.
        self.assertIsNone(_debug_data(_FakeGui(_environment()))["x11_altgr_widths"])

    def test_format_debug_names_the_altgr_width_source(self):
        gui = _FakeGui(_environment(), backend=_FakeX11Backend(_SERVER_WIDTHS))
        text = _format_debug(_debug_data(gui))
        self.assertIn("altgr widths server XkbGetMap", text)
        self.assertNotIn("reduced guarantee", text)

    def test_format_debug_warns_when_the_reduced_altgr_path_is_live(self):
        gui = _FakeGui(_environment(), backend=_FakeX11Backend(_REDUCED_WIDTHS))
        text = _format_debug(_debug_data(gui))
        self.assertIn("reduced guarantee", text)
        self.assertIn("install libxkbcommon", text)

    def test_libei_status_is_none_without_the_bindings(self):
        # eiinput is an opt-in extra; its absence is already a missing
        # capability, so the report says nothing rather than inventing a row.
        with mock.patch.dict("sys.modules", {"libei": None}):
            self.assertIsNone(_libei_status())

    def test_libei_status_reports_the_version_and_the_refusal(self):
        import sys
        import types

        ei = types.ModuleType("libei.ei")
        ei.is_available = lambda: True
        ei.installed_version = lambda: (1, 4, 0)
        ei.unusable_reason = lambda: "this libei segfaults on teardown"
        libei = types.ModuleType("libei")
        libei.ei = ei
        with mock.patch.dict(sys.modules, {"libei": libei, "libei.ei": ei}):
            status = _libei_status()
        self.assertEqual(status["version"], "1.4.0")
        self.assertEqual(status["unusable_reason"], "this libei segfaults on teardown")

    def test_format_debug_names_an_unusable_libei(self):
        data = _debug_data(_FakeGui(_environment()))
        data["libei"] = {
            "available": True,
            "version": "1.4.0",
            "unusable_reason": "this libei segfaults on teardown",
        }
        text = _format_debug(data)
        self.assertRegex(
            text,
            r"libei +1\.4\.0 -- eiinput withheld: this libei segfaults on teardown",
        )

    def test_format_debug_says_nothing_about_a_libei_that_is_absent(self):
        data = _debug_data(_FakeGui(_environment()))
        data["libei"] = None
        self.assertNotIn("eiinput withheld", _format_debug(data))

    def test_tool_groups_cover_every_kind_tools_py_defines(self):
        data = _debug_data(_FakeGui(_environment()))
        self.assertEqual(
            set(data["tools"]),
            {"input", "capture", "window", "image", "clipboard"},
        )
        for group in data["tools"].values():
            self.assertTrue(group)
            for entry in group:
                self.assertIn("name", entry)
                self.assertIn("present", entry)
                self.assertIn("path", entry)
                self.assertIn("version", entry)

    def test_the_accessibility_bus_is_reported(self):
        # It used to be the one AT-SPI fact that could not appear in a bug
        # report, because asking for it aborted the process (see
        # backends.atspi.a11y_bus_reachable).
        data = _debug_data(_FakeGui(_environment()))
        self.assertIn("a11y_bus", data)
        self.assertIn("a11y bus", _format_debug(data))

    def test_clipboard_tools_are_reported_like_every_other_group(self):
        # Regression: CLIPBOARD_TOOLS was the one group _debug_data never
        # asked about, so a pasted bug report about the clipboard said
        # nothing about wl-copy/xclip/xsel -- while `environment` in the
        # same output listed clipboard_tools a few lines above.
        data = _debug_data(_FakeGui(_environment()))
        names = [entry["name"] for entry in data["tools"]["clipboard"]]
        self.assertIn("wl-copy", names)
        self.assertIn("clipboard tools", _format_debug(data))


class TestFormatDebug(unittest.TestCase):
    def _data(self):
        return _debug_data(_FakeGui(_environment()))

    def test_covers_the_headline_fields(self):
        text = _format_debug(self._data())
        self.assertIn(pyguitest.__version__, text)
        self.assertIn("environment", text)
        self.assertIn("has_uinput", text)
        self.assertIn("fake backend report", text)

    def test_toolkit_accessibility_renders_all_three_answers(self):
        # And renders "off" without calling it a fault: off is normal on
        # GNOME, where AT-SPI works anyway. The text has to carry that,
        # because someone reading a pasted report cannot ask.
        data = self._data()
        for value, expected in (
            (True, "toolkit-accessibility on"),
            (False, "OFF"),
            (None, "not readable"),
        ):
            with self.subTest(value=value):
                data["toolkit_accessibility"] = value
                self.assertIn(expected, _format_debug(data))
        data["toolkit_accessibility"] = False
        self.assertIn("harmless on GNOME", _format_debug(data))

    def test_sandbox_and_host_distro_are_reported_when_present(self):
        data = self._data()
        data["sandbox"] = "flatpak"
        data["distro"]["host_pretty"] = "Fedora Linux 44"
        data["distro"]["host_family"] = "fedora"
        text = _format_debug(data)
        self.assertIn("sandbox      flatpak", text)
        self.assertIn("host distro  Fedora Linux 44 (outside the sandbox)", text)

    def test_absent_sandbox_prints_nothing_extra(self):
        data = self._data()
        data["sandbox"] = None
        data["distro"]["host_pretty"] = None
        data["distro"]["host_family"] = None
        text = _format_debug(data)
        self.assertNotIn("sandbox", text)
        self.assertNotIn("host distro", text)


class TestFormatDebugOnWindows(unittest.TestCase):
    """The report is Linux-shaped, and on Windows it said so about a healthy box.

    `doctor` has answered in Windows terms since the platform landed; this is
    the same correction for `debug`, which was still reporting fifteen absent
    CLI tools, eight unset X11/Wayland variables and three accessibility
    questions Windows does not have -- one of them claiming AT-SPI is
    attempted there, which nothing does.
    """

    def _windows_data(self, **overrides):
        fields = {
            "session_type": pyguitest.SessionType.WIN32,
            "compositor": pyguitest.Compositor.DWM,
            "has_sendinput": True,
            "has_comtypes": True,
            "windows_build": 26200,
            "windows_edition": "Windows 11 Pro",
            **overrides,
        }
        return _debug_data(_FakeGui(_environment(**fields)))

    def test_the_linux_accessibility_lines_are_replaced_by_the_element_tree(self):
        text = _format_debug(self._windows_data())
        self.assertIn("elements     UI Automation, through comtypes", text)
        for absent in ("a11y bus", "chromium a11y", "toolkit      "):
            with self.subTest(line=absent):
                self.assertNotIn(absent, text)

    def test_a_missing_comtypes_names_the_extra_that_supplies_it(self):
        text = _format_debug(self._windows_data(has_comtypes=False))
        self.assertIn("no element tree", text)
        self.assertIn("pyguitest[windows]", text)

    def test_only_the_image_tools_are_listed(self):
        # ImageMagick's `compare` is the one tool that serves Windows.
        # Reporting the other four groups absent described a gap that does
        # not exist: win32 injects, captures, lists windows and reads the
        # clipboard in-process.
        text = _format_debug(self._windows_data())
        self.assertIn("image tools", text)
        for group in ("input tools", "capture tools", "window tools"):
            with self.subTest(group=group):
                self.assertNotIn(group, text)
        self.assertIn("Linux and BSD", text)

    def test_unset_x11_variables_collapse_to_one_line(self):
        data = self._windows_data()
        data["env_vars"] = dict.fromkeys(data["env_vars"])
        text = _format_debug(data)
        self.assertIn("none of the X11/Wayland variables is set", text)
        self.assertNotIn("WAYLAND_DISPLAY", text)

    def test_a_variable_that_is_set_is_still_reported(self):
        # A Windows host can run an X server (Xming, VcXsrv, WSLg) while
        # `_classify` still answers win32, so a set DISPLAY there belongs in
        # a bug report.
        data = self._windows_data()
        data["env_vars"] = dict.fromkeys(data["env_vars"])
        data["env_vars"]["DISPLAY"] = ":0"
        text = _format_debug(data)
        self.assertIn("DISPLAY", text)
        self.assertIn(":0", text)

    def test_a_linux_session_keeps_every_line(self):
        text = _format_debug(_debug_data(_FakeGui(_environment())))
        for line in ("a11y bus", "chromium a11y", "input tools", "clipboard tools"):
            with self.subTest(line=line):
                self.assertIn(line, text)
        self.assertNotIn("elements     ", text)


class TestDebugCommand(unittest.TestCase):
    def _run(self, argv):
        with mock.patch(
            "pyguitest.__main__.connect", return_value=_FakeGui(_environment())
        ):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(argv)
            return code, output.getvalue()

    def test_text_mode_is_the_default(self):
        code, text = self._run(["debug"])
        self.assertEqual(code, 0)
        self.assertIn(pyguitest.__version__, text)
        self.assertIn("environment", text)

    def test_json_flag_produces_valid_json(self):
        code, text = self._run(["debug", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(text)
        self.assertEqual(parsed["backend"], "fake")


if __name__ == "__main__":
    unittest.main()
