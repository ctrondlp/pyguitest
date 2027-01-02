"""Session detection: display server, compositor, desktop, and input prefs.

Everything downstream is decided from this, so the tests build the
environment they mean to describe rather than reading the one they run on --
the suite has to give the same answers on an X11 box and a Wayland one.
"""

import ctypes
import dataclasses
import os
import subprocess
import unittest
from unittest import mock

from pyguitest import hints, session
from pyguitest.session import Compositor, SessionType, detect


def linux_detect(variables):
    """`detect()` as it would answer on Linux, from any machine.

    `_classify` asks `_platform()` first and, on Windows, asks nothing else --
    so without this pin every fixture here became a WIN32 session when the
    suite ran on Windows, and the classification, compositor and input-
    preference tests all asserted against the wrong platform. `detect()`'s own
    docstring names patching `_platform` as the way to reach a platform you are
    not on, and `TestWindowsSession` does exactly that in the other direction.
    """
    with mock.patch("pyguitest.session._platform", return_value="linux"):
        return detect(variables)


def env(**kw):
    """A bare fake environment; linux_detect() reads only what is passed."""
    return kw


class _Function:
    """A callable that also accepts restype/argtypes, as a ctypes function does.

    Every probe in `session.py` declares both before calling, exactly as it
    must against a real DLL. A plain bound method refuses those assignments,
    and the probe then reads the refusal as a failure -- which is how the
    first version of the window-station fake passed one test and failed
    another.
    """

    def __init__(self, function):
        self.function = function

    def __call__(self, *args):
        return self.function(*args)


def token_label(*subauthorities):
    """A stand-in TOKEN_MANDATORY_LABEL: one SID_AND_ATTRIBUTES plus a SID.

    Built to the layout the documentation describes rather than to anything
    measured, because what the tests using it pin is this package's own
    arithmetic over that layout: `_integrity_rid` reads SubAuthorityCount as
    one byte at offset 1 and takes the last 32-bit subauthority from offset 8,
    and this is what writes both.
    """
    sid = ctypes.create_string_buffer(8 + 4 * len(subauthorities))
    sid[0] = b"\x01"  # SID revision
    sid[1] = bytes([len(subauthorities)])  # SubAuthorityCount
    for index, value in enumerate(subauthorities):
        where = ctypes.cast(
            ctypes.byref(sid, 8 + 4 * index), ctypes.POINTER(ctypes.c_uint32)
        )
        where[0] = value
    label = ctypes.create_string_buffer(ctypes.sizeof(ctypes.c_void_p) + 4)
    pointer = ctypes.cast(label, ctypes.POINTER(ctypes.c_void_p))
    pointer[0] = ctypes.cast(sid, ctypes.c_void_p).value
    label.sid = sid  # the label holds only its address, which keeps nothing alive
    return label


class TestSessionClassification(unittest.TestCase):
    def test_pure_wayland(self):
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="GNOME"))
        self.assertIs(e.session_type, SessionType.WAYLAND)
        self.assertIs(e.compositor, Compositor.MUTTER)

    def test_xwayland_is_distinguished_from_both(self):
        # Both variables set means an X11 connection inside a Wayland session,
        # which is a different thing from either on its own: both kinds of
        # client are present at once.
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0"))
        self.assertIs(e.session_type, SessionType.XWAYLAND)

    def test_xwayland_warns_only_where_the_transport_is_x11_only(self):
        """The limitation belongs to XTest, not to the session type.

        uinput and libei inject below the compositor and so reach native
        Wayland clients as well -- confirmed live on GNOME Shell 51.rc by
        typing into one and reading the text back, see docs/validation.md.
        Firing this note on the session type alone put "reaches X11 clients
        only" directly above an `input uinput (in-process)` line saying the
        opposite, in the same eight-line report.
        """
        variables = env(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0")
        with mock.patch("pyguitest.session._input_transport", return_value="xdotool"):
            warned = linux_detect(variables)
        with mock.patch(
            "pyguitest.session._input_transport", return_value="uinput (in-process)"
        ):
            quiet = linux_detect(variables)
        self.assertTrue(any("XWayland" in n for n in warned.notes))
        self.assertFalse(any("XWayland" in n for n in quiet.notes))

    def test_no_at_bridge_is_reported(self):
        """It disables element automation for GTK3 and Qt, silently.

        The accessibility bus stays healthy and `has_atspi` stays true, so
        nothing else in the report changes -- the applications simply never
        register, and `doctor` used to say nothing was missing. GTK4 ignores
        the variable, which is what makes the gap look selective.
        """
        variables = env(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0", NO_AT_BRIDGE="1")
        with mock.patch("pyguitest.session._lib", return_value=True):
            e = linux_detect(variables)
            quiet = linux_detect(
                env(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0", NO_AT_BRIDGE="0")
            )
        self.assertTrue(any("NO_AT_BRIDGE" in n for n in e.notes))
        self.assertFalse(any("NO_AT_BRIDGE" in n for n in quiet.notes))

    def test_no_display_is_reported_on_a_headless_session(self):
        """The note `_windows_notes`/`_darwin_notes` had no counterpart for.

        An SSH login is the shape this exists for, and it is the one this
        project's own fleet hits most: `doctor` reported every tier-3 and
        tier-4 capability absent and answered with a package list, while the
        cause -- no display to reach -- appeared nowhere. The compositor is
        still detected from XDG_CURRENT_DESKTOP, which survives into a
        non-graphical login, so the report positively looked like a working
        desktop.
        """
        e = linux_detect(env())
        self.assertIs(e.session_type, SessionType.HEADLESS)
        self.assertTrue(any("no display server is reachable" in n for n in e.notes))

    def test_no_display_is_reported_for_an_ssh_shell(self):
        # XDG_SESSION_TYPE=tty with no DISPLAY: an ordinary `ssh` login, which
        # detects as UNKNOWN rather than HEADLESS and needs the note just as
        # much. The wording names the variable that is set, since that is the
        # one a reader will check first.
        e = linux_detect(env(XDG_SESSION_TYPE="tty"))
        self.assertIs(e.session_type, SessionType.UNKNOWN)
        note = next(n for n in e.notes if "no display server is reachable" in n)
        self.assertIn("'tty'", note)

    def test_the_note_does_not_claim_at_spi_is_unavailable(self):
        """It said every window and element capability was gone. Measured false.

        AT-SPI reaches the accessibility bus, not a display: with DISPLAY and
        WAYLAND_DISPLAY both unset on a GNOME session, `connect(backend="atspi")`
        still served ELEMENT_TREE, ELEMENT_ACTION, WINDOW_LIST and
        WINDOW_ACTIVATE, listed three applications and answered `windows()`.
        The note's own closing advice -- export DBUS_SESSION_BUS_ADDRESS "for
        AT-SPI" -- only makes sense if that works, so the blanket claim
        contradicted the same sentence that repaired it.
        """
        note = next(
            n
            for n in linux_detect(env(XDG_SESSION_TYPE="tty")).notes
            if "no display server is reachable" in n
        )
        self.assertNotIn("every window and element capability", note)
        self.assertIn("AT-SPI", note)
        self.assertIn("accessibility bus", note)
        # The advice at the end has to stay, since it is what makes it work.
        self.assertIn("DBUS_SESSION_BUS_ADDRESS", note)

    def test_a_graphical_session_gets_no_such_note(self):
        for variables in (
            env(WAYLAND_DISPLAY="wayland-0"),
            env(DISPLAY=":0"),
            env(DISPLAY=":0", WAYLAND_DISPLAY="wayland-0"),
            env(XDG_SESSION_TYPE="wayland"),
        ):
            with self.subTest(env=variables):
                e = linux_detect(variables)
                self.assertFalse(
                    any("no display server is reachable" in n for n in e.notes)
                )

    def test_pure_x11(self):
        e = linux_detect(env(DISPLAY=":0", XDG_SESSION_TYPE="x11"))
        self.assertIs(e.session_type, SessionType.X11)

    def test_display_wins_over_a_misdeclared_xdg_session_type(self):
        # Regression: observed live on a machine offering several session
        # types at login (Plasma X11, Plasma Wayland, GNOME). Logind
        # reported XDG_SESSION_TYPE=wayland for a session the user had
        # explicitly chosen as plasmax11 (DESKTOP_SESSION=plasmax11),
        # DISPLAY=:0 set, WAYLAND_DISPLAY entirely absent -- no Wayland
        # socket existed at all. The declared type used to be checked
        # before DISPLAY, so this reported WAYLAND on a real X11 session,
        # and every X11Backend-only capability read [ no] as a result.
        e = linux_detect(
            env(
                DISPLAY=":0",
                XDG_SESSION_TYPE="wayland",
                DESKTOP_SESSION="plasmax11",
                XDG_SESSION_DESKTOP="plasmax11",
                XDG_CURRENT_DESKTOP="KDE",
            )
        )
        self.assertIs(e.session_type, SessionType.X11)

    def test_headless(self):
        e = linux_detect(env())
        self.assertIs(e.session_type, SessionType.HEADLESS)
        self.assertIs(e.compositor, Compositor.NONE)


class TestSessionClassificationIsExhaustive(unittest.TestCase):
    """Every `SessionType` member has a branch, and every branch has a member.

    `_classify` is a chain of early returns over environment variables, and a
    test that checks one environment at a time cannot see the two ways that
    goes wrong: a member added without a branch (unreachable, and silently
    reported as something else), or a branch returning something no enum
    member spells. `UNKNOWN` is the member that reads most like decoration,
    so it has an environment here rather than an assumption -- it is what a
    session that *declares* a type this package does not recognise gets, which
    is not the same as a session that declares nothing at all.
    """

    CASES = (
        # (platform, variables, expected) -- one per branch, in order.
        ("win32", {"DISPLAY": ":0"}, SessionType.WIN32),
        ("darwin", {"DISPLAY": ":0"}, SessionType.DARWIN),
        (
            "linux",
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
            SessionType.XWAYLAND,
        ),
        ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, SessionType.WAYLAND),
        ("linux", {"DISPLAY": ":0"}, SessionType.X11),
        ("linux", {"XDG_SESSION_TYPE": "wayland"}, SessionType.WAYLAND),
        ("linux", {"XDG_SESSION_TYPE": "x11"}, SessionType.X11),
        ("linux", {"XDG_SESSION_TYPE": "tty"}, SessionType.UNKNOWN),
        ("linux", {}, SessionType.HEADLESS),
    )

    def test_the_branches_and_the_enum_cover_each_other(self):
        seen = set()
        for platform, variables, expected in self.CASES:
            with mock.patch.object(session, "_platform", return_value=platform):
                found = session._classify(dict(variables))
            self.assertIs(found, expected, f"{platform} with {variables}")
            seen.add(found)
        self.assertEqual(seen, set(SessionType))


class TestCompositorDetection(unittest.TestCase):
    def test_kde(self):
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="KDE"))
        self.assertIs(e.compositor, Compositor.KWIN)

    def test_cosmic(self):
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="COSMIC"))
        self.assertIs(e.compositor, Compositor.COSMIC)

    def test_wlroots_by_desktop_name(self):
        for desktop in ("sway", "Hyprland", "river", "niri"):
            with self.subTest(desktop=desktop):
                e = linux_detect(
                    env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP=desktop)
                )
                self.assertIs(e.compositor, Compositor.WLROOTS)

    def test_wlroots_by_socket(self):
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0", SWAYSOCK="/run/sway.sock"))
        self.assertIs(e.compositor, Compositor.WLROOTS)

    def test_wlroots_by_each_compositors_own_ipc_variable(self):
        # A session that never set a desktop name -- niri started by greetd
        # on KaOS carries none and only hands one to the clients it spawns
        # -- is still identified by the IPC variable its backend selects
        # on. NIRI_SOCKET was the one of the three that did not count.
        for variable, value in (
            ("SWAYSOCK", "/run/sway.sock"),
            ("HYPRLAND_INSTANCE_SIGNATURE", "abc123"),
            ("NIRI_SOCKET", "/run/user/1000/niri.wayland-1.834.sock"),
        ):
            with self.subTest(variable=variable):
                e = linux_detect(env(WAYLAND_DISPLAY="wayland-1", **{variable: value}))
                self.assertIs(e.compositor, Compositor.WLROOTS)

    def test_mutter_warns_about_foreign_toplevel(self):
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="GNOME"))
        self.assertTrue(any("foreign-toplevel" in n for n in e.notes))

    def test_unnamed_wayland_compositor_is_other_not_none(self):
        # Regression: NONE means "no compositor", which contradicts
        # WAYLAND_DISPLAY being set at all -- a Wayland session cannot exist
        # without one, even when nothing names which one. No bus address is
        # passed, so the fallback probe has nothing to ask either.
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        self.assertIs(e.compositor, Compositor.OTHER)

    @staticmethod
    def _bus_owning(owned_name):
        """A subprocess.run double answering NameHasOwner for one owner.

        Refuses any command that is not the probe's dbus-send: nothing
        else in detect()'s path runs a subprocess, and this keeps it that
        way.
        """

        def run(args, **kwargs):
            if args[0] != "dbus-send":
                raise AssertionError(f"unexpected subprocess in detect(): {args}")
            asked = args[-1].removeprefix("string:")
            answer = "true" if asked == owned_name else "false"
            return subprocess.CompletedProcess(
                args, 0, stdout=f"   boolean {answer}\n", stderr=""
            )

        return run

    def test_an_unnamed_wayland_session_with_a_bus_asks_the_bus(self):
        # The SSH shape: WAYLAND_DISPLAY and DBUS_SESSION_BUS_ADDRESS
        # exported from /run/user/<uid> and nothing else -- the
        # desktop-name variables are login-session decorations an SSH
        # shell never inherits. The bus address reaches the same session
        # the compositor owns, so an owned org.kde.KWin names KWin where
        # the env named nobody (a live KDE box detected OTHER here and
        # silently composed without every KWin member, 2026-11-26).
        with mock.patch.object(
            session.subprocess, "run", side_effect=self._bus_owning("org.kde.KWin")
        ):
            e = linux_detect(
                env(
                    WAYLAND_DISPLAY="wayland-0",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.KWIN)

    def test_the_bus_fallback_identifies_mutter_past_an_unowned_kwin_name(self):
        # org.kde.KWin is asked first and answers false; the probe must
        # read that as "keep asking", not as an owner.
        with mock.patch.object(
            session.subprocess, "run", side_effect=self._bus_owning("org.gnome.Shell")
        ):
            e = linux_detect(
                env(
                    WAYLAND_DISPLAY="wayland-0",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.MUTTER)

    def test_a_bus_owning_no_compositor_name_stays_other(self):
        with mock.patch.object(
            session.subprocess, "run", side_effect=self._bus_owning("nothing")
        ):
            e = linux_detect(
                env(
                    WAYLAND_DISPLAY="wayland-0",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.OTHER)

    def test_a_missing_dbus_send_stays_other(self):
        # No dbus-send on the box is the probe's problem, never the
        # caller's: the answer falls back to OTHER exactly as before.
        with mock.patch.object(
            session.subprocess, "run", side_effect=OSError("no dbus-send")
        ):
            e = linux_detect(
                env(
                    WAYLAND_DISPLAY="wayland-0",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.OTHER)

    def test_a_recognized_desktop_name_never_asks_the_bus(self):
        # The env is authoritative where it names a compositor; the bus is
        # a fallback, not a veto.
        with mock.patch.object(session.subprocess, "run") as run:
            e = linux_detect(
                env(
                    WAYLAND_DISPLAY="wayland-0",
                    XDG_CURRENT_DESKTOP="KDE",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.KWIN)
        run.assert_not_called()

    def test_a_bare_x_session_never_asks_the_bus(self):
        # The session bus is per-user, not per-display: a private Xvfb on
        # a desktop box would misdetect as the desktop's own compositor if
        # the NONE branches probed. They deliberately do not.
        with mock.patch.object(session.subprocess, "run") as run:
            e = linux_detect(
                env(
                    DISPLAY=":99",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.NONE)
        run.assert_not_called()

    def test_an_unmatched_x11_desktop_never_asks_the_bus(self):
        # The bare-Xvfb reason, one desk over: the session bus is per-user,
        # not per-session, so an Xfce/Cinnamon/MATE X11 login would read the
        # GNOME or KDE session the same user has open on another tty (fast
        # user switching) as its own compositor if the unmatched-haystack
        # branch probed. The double here *would* answer org.gnome.Shell --
        # that neighboring session's Shell -- and the right answer for this
        # X11 login is still OTHER, reached without asking.
        with mock.patch.object(
            session.subprocess, "run", side_effect=self._bus_owning("org.gnome.Shell")
        ) as run:
            e = linux_detect(
                env(
                    DISPLAY=":0",
                    XDG_SESSION_TYPE="x11",
                    XDG_CURRENT_DESKTOP="XFCE",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.OTHER)
        run.assert_not_called()

    def test_an_unmatched_wayland_desktop_never_asks_the_bus_either(self):
        # The same per-user hazard as the X11 case above, and it does not stop
        # at X11: the bus is per-*user*, not per-session-type. A Wayland login
        # under a compositor this table does not recognize -- Enlightenment,
        # Weston, a labwc spelling that misses _WLROOTS_HINTS -- would read
        # the KDE session the same user has open on another tty as its own,
        # which is a confident *wrong* compositor rather than an honest
        # unknown, and worse than OTHER: it selects a whole backend family
        # that cannot talk to the compositor actually running. The double
        # here would answer org.kde.KWin; the right answer is still OTHER.
        #
        # The probe loses nothing by declining here. Its motivating case is
        # the SSH shell (`_compositor_from_bus`' own docstring), where the
        # desktop-name variables are login-session decorations that are *not*
        # inherited -- an empty haystack. A desktop name that is present and
        # merely unrecognized is evidence the env named something, and the
        # bus cannot improve on it without risking naming the wrong session.
        with mock.patch.object(
            session.subprocess, "run", side_effect=self._bus_owning("org.kde.KWin")
        ) as run:
            e = linux_detect(
                env(
                    WAYLAND_DISPLAY="wayland-0",
                    XDG_SESSION_TYPE="wayland",
                    XDG_CURRENT_DESKTOP="Enlightenment",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.OTHER)
        run.assert_not_called()

    def test_a_declared_wayland_session_with_no_socket_still_asks_the_bus(self):
        # XDG_SESSION_TYPE=wayland with WAYLAND_DISPLAY unset -- a systemd
        # user service that imported the type but not the socket name -- is
        # the very shape the probe exists for: a compositor provably exists,
        # the env names nobody at all, and the bus is the only thing left
        # that can name it.
        with mock.patch.object(
            session.subprocess, "run", side_effect=self._bus_owning("org.kde.KWin")
        ):
            e = linux_detect(
                env(
                    XDG_SESSION_TYPE="wayland",
                    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus",
                )
            )
        self.assertIs(e.compositor, Compositor.KWIN)

    def test_a_declared_wayland_session_is_other_not_none_when_nothing_names_it(self):
        # The same shape with no bus address to ask either: NONE means "no
        # compositor", which contradicts the session's own declared type --
        # a Wayland session cannot exist without one -- so the honest
        # unnamed answer is OTHER, exactly as it is when WAYLAND_DISPLAY
        # itself is set.
        e = linux_detect(env(XDG_SESSION_TYPE="wayland"))
        self.assertIs(e.session_type, SessionType.WAYLAND)
        self.assertIs(e.compositor, Compositor.OTHER)


class TestModuleContractNamesTheBusProbe(unittest.TestCase):
    def test_the_docstring_no_longer_denies_the_d_bus_call(self):
        # "no D-Bus call is made" became false when the compositor-identity
        # fallback landed: detect() can run two bounded dbus-send
        # subprocesses. The module contract has to name that probe -- what
        # it asks, that it is read-only, and where it runs -- rather than
        # deny it. Compared unwrapped, since the denial spans a line break.
        unwrapped = " ".join(session.__doc__.split())
        self.assertNotIn("no D-Bus call is made", unwrapped)
        self.assertIn("NameHasOwner", unwrapped)
        self.assertIn("dbus-send", unwrapped)


class TestDesktopName(unittest.TestCase):
    def test_xdg_current_desktop_wins(self):
        e = linux_detect(
            env(
                DISPLAY=":0",
                XDG_CURRENT_DESKTOP="XFCE",
                XDG_SESSION_DESKTOP="xfce",
                DESKTOP_SESSION="xfce",
            )
        )
        self.assertEqual(e.desktop, "XFCE")

    def test_falls_back_to_xdg_session_desktop(self):
        e = linux_detect(env(DISPLAY=":0", XDG_SESSION_DESKTOP="xfce"))
        self.assertEqual(e.desktop, "xfce")

    def test_falls_back_to_desktop_session(self):
        # A bare startx/~/.xinitrc launch: no display manager sets either
        # XDG variable, only the legacy one some window managers export.
        e = linux_detect(env(DISPLAY=":0", DESKTOP_SESSION="i3"))
        self.assertEqual(e.desktop, "i3")

    def test_empty_when_nothing_names_it(self):
        e = linux_detect(env(DISPLAY=":0"))
        self.assertEqual(e.desktop, "")


class TestAssistiveTechnologyProbe(unittest.TestCase):
    """Why a Chromium window can be listed but have no elements at all."""

    def _answer(self, **kwargs):
        from pyguitest import session

        with mock.patch.object(session.subprocess, "run", **kwargs):
            return session.assistive_technology_enabled()

    def test_true_and_false_are_read_out_of_the_variant(self):
        # gdbus prints a property as a variant: "(<true>,)".
        self.assertIs(
            self._answer(return_value=mock.Mock(returncode=0, stdout="(<true>,)\n")),
            True,
        )
        self.assertIs(
            self._answer(return_value=mock.Mock(returncode=0, stdout="(<false>,)\n")),
            False,
        )

    def test_no_accessibility_bus_answers_none_not_false(self):
        # "Could not ask" and "an AT is not running" are different facts,
        # and only the second one explains an empty element tree.
        self.assertIsNone(self._answer(return_value=mock.Mock(returncode=1, stdout="")))

    def test_a_missing_gdbus_answers_none(self):
        self.assertIsNone(self._answer(side_effect=OSError))

    def test_a_hang_answers_none_rather_than_raising(self):
        self.assertIsNone(
            self._answer(side_effect=subprocess.TimeoutExpired(cmd="gdbus", timeout=5))
        )

    def test_unexpected_output_answers_none(self):
        self.assertIsNone(
            self._answer(return_value=mock.Mock(returncode=0, stdout="who knows"))
        )


class TestGnomeExtensionStateProbe(unittest.TestCase):
    """Telling "not installed" from "installed but not loaded this session".

    The second is the state that reads as broken input on GNOME, and the fix
    (log out and back in) is nothing like the fix for the first (install it).
    """

    def _answer(self, **kwargs):
        with mock.patch.object(session.subprocess, "run", **kwargs):
            return session.gnome_extension_state()

    def _info(self, state):
        # `gnome-extensions info` prints a block of "Key: Value" lines.
        return mock.Mock(
            returncode=0,
            stdout=(
                "pyguitest window control\n"
                "  Name: pyguitest window control\n"
                "  Enabled: Yes\n"
                f"  State: {state}\n"
            ),
        )

    def test_active_inactive_and_error_are_read_from_the_state_line(self):
        self.assertEqual(self._answer(return_value=self._info("ACTIVE")), "active")
        self.assertEqual(self._answer(return_value=self._info("INACTIVE")), "inactive")
        self.assertEqual(self._answer(return_value=self._info("ERROR")), "error")

    def test_the_tool_is_asked_for_untranslated_output(self):
        # "State" and "ACTIVE" are both translated, so a localized session
        # read every extension as one whose state could not be asked.
        run = mock.Mock(return_value=self._info("ACTIVE"))
        self._answer(new=run)
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["LC_ALL"], "C")
        self.assertEqual(environment.get("PATH"), os.environ.get("PATH"))

    def test_other_not_running_states_all_collapse_to_inactive(self):
        # OUT OF DATE / INITIALIZED / DISABLING all mean "not running this
        # session's code", and the remedy for every one is a fresh login.
        self.assertEqual(
            self._answer(return_value=self._info("INITIALIZED")), "inactive"
        )
        self.assertEqual(
            self._answer(return_value=self._info("OUT OF DATE")), "inactive"
        )

    def test_not_installed_answers_none(self):
        # `gnome-extensions info` exits non-zero for an unknown UUID.
        self.assertIsNone(
            self._answer(return_value=mock.Mock(returncode=2, stdout="", stderr="no"))
        )

    def test_a_missing_gnome_extensions_binary_answers_none(self):
        self.assertIsNone(self._answer(side_effect=OSError))

    def test_a_hang_answers_none_rather_than_raising(self):
        self.assertIsNone(
            self._answer(
                side_effect=subprocess.TimeoutExpired(cmd="gnome-extensions", timeout=5)
            )
        )

    def test_output_without_a_state_line_answers_none(self):
        self.assertIsNone(
            self._answer(return_value=mock.Mock(returncode=0, stdout="Name: x\n"))
        )


class TestInputPreference(unittest.TestCase):
    def setUp(self):
        self.wayland = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))

    def test_preferred_input_is_the_highest_ranked_present_tool(self):
        e = dataclasses.replace(self.wayland, input_tools=("wdotool", "ydotool"))
        self.assertEqual(e.preferred_input, "wdotool")
        self.assertTrue(e.can_inject_input)

    def test_no_tools_means_no_input(self):
        bare = dataclasses.replace(
            self.wayland,
            input_tools=(),
            has_libei=False,
            has_portal=False,
            uinput_writable=False,
        )
        self.assertIsNone(bare.preferred_input)
        self.assertFalse(bare.can_inject_input)

    def test_libei_without_a_tool_still_counts_as_injectable(self):
        # libei is usable through a backend even with no CLI on PATH; it
        # just has no adapter yet.
        e = dataclasses.replace(self.wayland, input_tools=(), has_libei=True)
        self.assertTrue(e.can_inject_input)
        self.assertIsNone(e.preferred_input)

    def test_transport_names_the_tool_when_a_keymap_safe_one_is_present(self):
        e = dataclasses.replace(self.wayland, input_tools=("wdotool", "ydotool"))
        self.assertEqual(e.input_transport, "wdotool")

    def test_transport_names_uinput_where_preferred_input_says_nothing(self):
        # The reported bug: `summary()` printed "input none available" on a
        # box injecting perfectly well through in-process uinput, while the
        # `mechanisms` line two rows below it said `uinput`.
        e = dataclasses.replace(
            self.wayland, input_tools=(), uinput_writable=True, has_evdev=True
        )
        self.assertIsNone(e.preferred_input)
        self.assertEqual(e.input_transport, "uinput (in-process)")
        self.assertIn("uinput", e.summary())
        self.assertNotIn("none available", e.summary())

    def test_uinput_outranks_a_keymap_unsafe_tool(self):
        # Mirrors backends._input_factory, which prefers in-process uinput
        # to ydotool: same keymap limitation, without a process per event.
        e = dataclasses.replace(
            self.wayland,
            input_tools=("ydotool",),
            uinput_writable=True,
            has_evdev=True,
        )
        self.assertEqual(e.preferred_input, "ydotool")
        self.assertEqual(e.input_transport, "uinput (in-process)")

    def test_a_keymap_unsafe_tool_still_beats_nothing(self):
        e = dataclasses.replace(
            self.wayland,
            input_tools=("ydotool",),
            uinput_writable=False,
            has_evdev=False,
        )
        self.assertEqual(e.input_transport, "ydotool")

    def test_libei_is_named_last_and_marked_opt_in(self):
        # It is never chosen by automatic composition -- naming it without
        # the caveat would describe a session nobody gets by default.
        e = dataclasses.replace(
            self.wayland,
            input_tools=(),
            has_libei=True,
            uinput_writable=False,
        )
        self.assertIn("libei", e.input_transport)
        self.assertIn("opt-in", e.input_transport)

    def test_no_transport_at_all_is_still_none(self):
        bare = dataclasses.replace(
            self.wayland,
            input_tools=(),
            has_libei=False,
            has_portal=False,
            uinput_writable=False,
            has_evdev=False,
        )
        self.assertIsNone(bare.input_transport)
        self.assertIn("input        none available", bare.summary())

    def test_portal_alone_does_not_count_as_injectable(self):
        # Regression: has_portal used to count on its own, but nothing in
        # this package can actually drive a portal transport -- there is no
        # libei binding here, only external CLI tools and in-process
        # uinput. Reporting "injectable" here suppressed the "install an
        # input tool" hint on a machine that cannot inject at all.
        e = dataclasses.replace(
            self.wayland,
            input_tools=(),
            has_libei=False,
            has_portal=True,
            uinput_writable=False,
        )
        self.assertFalse(e.can_inject_input)


class TestToolDiscoveryMatchesTheSession(unittest.TestCase):
    """What `linux_detect()` lists has to be what a backend could actually use.

    `input_tools` is not decoration: `preferred_input` reads it, `doctor`
    prints it, and `_input_factory` makes the same discovery call to pick
    a real backend. A tool listed here that cannot work on this session is
    a wrong answer in all three places.
    """

    def _tools(self, environment):
        with mock.patch(
            "pyguitest.tools.shutil.which", lambda name: f"/usr/bin/{name}"
        ):
            return linux_detect(environment).input_tools

    def test_a_compositor_gated_tool_is_not_listed_for_a_plain_x11_session(self):
        # Regression: the compositor gate was `compositor is WLROOTS or
        # x11_session`, so wtype was listed wherever an X display existed
        # -- including a session with no Wayland compositor at all.
        tools_found = self._tools(env(DISPLAY=":0", XDG_SESSION_TYPE="x11"))
        self.assertNotIn("wtype", tools_found)
        self.assertIn("xdotool", tools_found)

    def test_a_compositor_gated_tool_is_not_listed_for_gnome_xwayland(self):
        tools_found = self._tools(
            env(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0", XDG_CURRENT_DESKTOP="GNOME")
        )
        self.assertNotIn("wtype", tools_found)

    def test_a_cosmic_session_lists_wtype(self):
        # COSMIC implements zwp_virtual_keyboard_manager_v1, which wtype needs.
        tools_found = self._tools(
            env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="COSMIC")
        )
        self.assertIn("wtype", tools_found)

    def test_a_wlroots_session_still_lists_its_own_tools(self):
        tools_found = self._tools(
            env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="sway")
        )
        self.assertIn("wtype", tools_found)

    def test_an_x11_only_tool_is_not_listed_for_a_pure_wayland_session(self):
        tools_found = self._tools(
            env(WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="sway")
        )
        self.assertNotIn("xdotool", tools_found)


class TestInProcessInput(unittest.TestCase):
    """`x11` and `eiinput` inject with no tool installed, and say so."""

    def _bare(self, session_type, **fields):
        return dataclasses.replace(
            linux_detect(env(DISPLAY=":0")),
            session_type=session_type,
            input_tools=(),
            has_libei=False,
            uinput_writable=False,
            **fields,
        )

    def test_python_xlib_alone_injects_on_x11(self):
        e = self._bare(SessionType.X11, has_xlib=True)
        self.assertTrue(e.can_inject_input)
        self.assertEqual(e.input_transport, "XTest (in-process)")
        self.assertNotIn("input injection", [h.component for h in hints.hints_for(e)])

    def test_it_reaches_no_native_wayland_client(self):
        e = self._bare(SessionType.XWAYLAND, has_xlib=True)
        self.assertFalse(e.can_inject_input)
        self.assertIsNone(e.input_transport)

    def test_the_library_without_the_binding_is_not_libei(self):
        # It ships with most Wayland desktops, and the binding with none.
        for library, binding in ((True, False), (False, True), (True, True)):
            with (
                self.subTest(library=library, binding=binding),
                mock.patch("pyguitest.session._lib", return_value=library),
                mock.patch("pyguitest.session._module", return_value=binding),
            ):
                e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
                self.assertEqual(e.has_libei, library and binding)


class TestAtspiDetection(unittest.TestCase):
    def test_c_library_alone_is_not_reported_as_usable(self):
        # The bug this guards: find_library("atspi") succeeds on most desktops
        # while the Python binding is missing, and an empty namespace directory
        # makes find_spec("gi") succeed too.
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        both = dataclasses.replace(
            e, has_atspi=True, has_pygobject=True, has_dogtail=True
        )
        self.assertTrue(both.can_use_atspi)
        c_only = dataclasses.replace(
            e, has_atspi=True, has_pygobject=False, has_dogtail=True
        )
        self.assertFalse(c_only.can_use_atspi)

    def test_distro_halves_alone_are_not_reported_as_usable(self):
        # Regression: libatspi and PyGObject both come from the distro and
        # can be present with dogtail -- the one part pip actually
        # installs -- still missing. AtspiBackend cannot construct without
        # it, so reporting can_use_atspi True here silences the hint that
        # says to `pip install pyguitest[atspi]`.
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        no_dogtail = dataclasses.replace(
            e, has_atspi=True, has_pygobject=True, has_dogtail=False
        )
        self.assertFalse(no_dogtail.can_use_atspi)


class _FakeGi:
    """Stands in for the real `gi` module, with a controllable pin.

    Used instead of calling the real `gi.require_version` to probe this:
    that call's effect is permanent for the life of the interpreter, so
    exercising it for real in one test would leak into every other test
    that happens to run in the same process afterward. Patched into
    `sys.modules["gi"]` for the duration of one test and restored after,
    the same way this suite fakes `dogtail`/`pyatspi` elsewhere.
    """

    def __init__(self, pinned):
        self._pinned = pinned

    def get_required_version(self, namespace):
        assert namespace == "Gtk"
        return self._pinned


class TestDogtailGtkVersionConflict(unittest.TestCase):
    """dogtail's own hard `gi.require_version("Gtk", "3.0")` pin.

    And what happens when something else in the process already chose
    differently.

    `_module("dogtail")` only confirms the package has a spec and a loader
    -- it never imports anything, so it cannot see this: a conflict is a
    fact about *this interpreter's* state, not about what is installed on
    disk. `_dogtail_gtk_conflict` is the part of `detect()` that can see
    it, checked without ever calling the real `gi.require_version` --
    see `_FakeGi` for why that distinction matters to how these are
    written.
    """

    def test_no_conflict_when_gtk_was_never_pinned(self):
        with mock.patch.dict("sys.modules", {"gi": _FakeGi(None)}):
            self.assertIsNone(session._dogtail_gtk_conflict())

    def test_no_conflict_when_gtk_is_pinned_to_dogtail_s_own_version(self):
        with mock.patch.dict("sys.modules", {"gi": _FakeGi("3.0")}):
            self.assertIsNone(session._dogtail_gtk_conflict())

    def test_a_conflicting_pin_is_named(self):
        # The exact scenario measured live: a caller's own GTK4 application
        # under test pins the namespace before dogtail ever gets a chance
        # to, which is the version this returns so a note can name it.
        with mock.patch.dict("sys.modules", {"gi": _FakeGi("4.0")}):
            self.assertEqual(session._dogtail_gtk_conflict(), "4.0")

    def test_no_gi_at_all_is_not_itself_a_conflict(self):
        # PyGObject genuinely absent is a different, already-reported fact
        # (has_pygobject); this function's own question -- "does an
        # *already-pinned* version disagree with dogtail's" -- has no
        # answer without gi to ask, and must not be confused with "yes,
        # there is a conflict".
        with mock.patch.dict("sys.modules", {"gi": None}):
            self.assertIsNone(session._dogtail_gtk_conflict())

    def test_has_dogtail_is_false_when_the_package_is_installed_but_conflicted(self):
        # The regression this whole fix is for: dogtail genuinely on disk
        # (_module("dogtail") True) must still report has_dogtail=False
        # when importing it right now would raise.
        with mock.patch.object(session, "_module", lambda name: name == "dogtail"):
            with mock.patch.dict("sys.modules", {"gi": _FakeGi("4.0")}):
                e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        self.assertFalse(e.has_dogtail)

    def test_the_conflict_note_is_distinct_from_the_not_installed_note(self):
        # Both read "dogtail is not usable" from has_dogtail alone; the
        # note is what has to tell a reader which of two unrelated fixes
        # applies -- reinstalling the atspi extra does nothing for a
        # process-state conflict, and importing GTK later does nothing for
        # a package that is genuinely missing.
        with mock.patch.object(session, "_lib", return_value=True):
            with mock.patch.object(
                session, "_module", lambda name: name in ("dogtail", "gi.repository")
            ):
                with mock.patch.dict("sys.modules", {"gi": _FakeGi("4.0")}):
                    conflicted = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
            with mock.patch.object(
                session, "_module", lambda name: name == "gi.repository"
            ):
                not_installed = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        # "pip install" alone is too broad to assert on: an unrelated note
        # (python-evdev missing for /dev/uinput) also uses that phrase in
        # this same minimal environment, for a package that has nothing
        # to do with dogtail. The "atspi" extra specifically is the one
        # this fix must not say when the real problem is a GTK version
        # conflict, not a missing package.
        self.assertTrue(any("already pinned" in n for n in conflicted.notes))
        self.assertFalse(any("'atspi' extra" in n for n in conflicted.notes))
        self.assertTrue(any("'atspi' extra" in n for n in not_installed.notes))
        self.assertFalse(any("already pinned" in n for n in not_installed.notes))

    def test_no_note_at_all_when_there_is_no_conflict(self):
        with mock.patch.object(session, "_lib", return_value=True):
            with mock.patch.object(session, "_module", return_value=True):
                with mock.patch.dict("sys.modules", {"gi": _FakeGi(None)}):
                    e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        self.assertTrue(e.has_dogtail)
        self.assertFalse(any("already pinned" in n for n in e.notes))
        self.assertFalse(any("dogtail" in n for n in e.notes))


class TestPortalDetectionHonoursTheFakeEnvironment(unittest.TestCase):
    """has_portal must read the injected env, not the real process one.

    Regression: it used to read os.environ directly, so a fake env passed
    to linux_detect() for a test silently inherited the real host's D-Bus session
    instead of the one being simulated.
    """

    def test_no_dbus_session_in_the_fake_env_means_no_portal(self):
        # Patch the real process environment to have a bus address, so the
        # only way this could pass is by actually reading the fake `env`.
        with mock.patch.dict(
            "os.environ", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/bus"}
        ):
            e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        self.assertFalse(e.has_portal)

    def test_dbus_session_in_the_fake_env_is_read(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            with mock.patch("shutil.which", return_value="/usr/bin/xdg-desktop-portal"):
                e = linux_detect(
                    env(
                        WAYLAND_DISPLAY="wayland-0",
                        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/fake-bus",
                    )
                )
        self.assertTrue(e.has_portal)


class TestTheForegroundIntegrityProbe(unittest.TestCase):
    """`_foreground_is_elevated`, driven through a fake set of DLLs.

    Three answers, and all three matter: True for a target that outranks this
    process, False for an ordinary one, and None -- never False -- for every
    way the question can fail to be answerable. The hint that reads this stays
    silent on None, so a protected process declining to be asked about must
    not come back looking like a finding.

    One fake serves as user32, kernel32 and advapi32: no function name appears
    in two of them, and the probe takes them one name at a time through
    `_win32_lib`.
    """

    class _FakeLibraries:
        """What the three DLLs answer, and what the probe then did with them."""

        def __init__(
            self,
            rid=0x2000,
            window=0x10,
            pid=4242,
            process=0xA1,
            token=0xB2,
            read_fails=False,
        ):
            self.rid = rid
            self.window = window
            self.pid = pid
            self.process = process
            self.token = token
            self.read_fails = read_fails
            self.opened = None
            self.closed = []
            self.GetForegroundWindow = _Function(lambda: self.window)
            self.GetWindowThreadProcessId = _Function(self._thread_of)
            self.OpenProcess = _Function(self._open_process)
            self.OpenProcessToken = _Function(self._open_token)
            self.GetTokenInformation = _Function(self._token_information)
            self.CloseHandle = _Function(self._close)

        def _thread_of(self, _window, pid):
            """Write this fake's pid out, the way the real call writes it."""
            ctypes.cast(pid, ctypes.POINTER(ctypes.c_ulong))[0] = self.pid
            return 1

        def _open_process(self, access, _inherit, pid):
            self.opened = (access, pid)
            # A ctypes handle, not a bare integer: the probe hands it back to
            # CloseHandle, exactly as it does with a real OpenProcess result.
            return ctypes.c_void_p(self.process or None)

        def _open_token(self, _process, _access, token):
            if not self.token:
                return 0
            ctypes.cast(token, ctypes.POINTER(ctypes.c_void_p))[0] = self.token
            return 1

        def _token_information(self, _token, _class, buffer, _size, needed):
            """Size on the first call -- buffer None -- then hand the label over."""
            label = token_label(16, self.rid)
            ctypes.cast(needed, ctypes.POINTER(ctypes.c_ulong))[0] = ctypes.sizeof(
                label
            )
            if buffer is None or self.read_fails:
                return 0
            ctypes.memmove(buffer, label, ctypes.sizeof(label))
            self.label = label  # the copy points at this one's SID
            return 1

        def _close(self, handle):
            self.closed.append(handle)
            return 1

    def _answer(self, **kwargs):
        from pyguitest import session

        libraries = self._FakeLibraries(**kwargs)
        with mock.patch.object(session, "_win32_lib", lambda _name: libraries):
            return session._foreground_is_elevated(), libraries

    @staticmethod
    def _closed(libraries):
        """The handles handed to CloseHandle, as plain integers.

        The probe passes ctypes objects through, as it must with a real DLL,
        so they are unwrapped here rather than compared as objects.
        """
        return sorted(int(handle.value or 0) for handle in libraries.closed)

    def test_a_target_that_outranks_this_process_reads_true(self):
        answer, _ = self._answer(rid=0x3000)
        self.assertIs(answer, True)

    def test_an_ordinary_target_reads_false(self):
        answer, _ = self._answer(rid=0x2000)
        self.assertIs(answer, False)

    def test_the_query_uses_the_right_that_reaches_upwards(self):
        # PROCESS_QUERY_LIMITED_INFORMATION, not PROCESS_QUERY_INFORMATION:
        # the point of asking about a process that outranks this one is that
        # the older right is refused for exactly that case.
        _, libraries = self._answer()
        self.assertEqual(libraries.opened, (0x1000, 4242))

    def test_no_foreground_window_is_cannot_tell(self):
        answer, libraries = self._answer(window=0)
        self.assertIsNone(answer)
        # Nothing was opened, so there is nothing to have failed to close.
        self.assertIsNone(libraries.opened)
        self.assertEqual(libraries.closed, [])

    def test_a_process_that_will_not_open_is_cannot_tell(self):
        # Access denied is the ordinary answer for a protected process, and it
        # is not the same finding as a target that is elevated.
        answer, _ = self._answer(process=0)
        self.assertIsNone(answer)

    def test_a_token_that_will_not_open_is_cannot_tell(self):
        answer, _ = self._answer(token=0)
        self.assertIsNone(answer)

    def test_a_failed_read_is_cannot_tell_rather_than_not_elevated(self):
        answer, _ = self._answer(read_fails=True)
        self.assertIsNone(answer)

    def test_every_handle_that_was_opened_is_closed_again(self):
        _, libraries = self._answer()
        self.assertEqual(self._closed(libraries), [0xA1, 0xB2])

    def test_the_handles_are_closed_even_when_the_read_fails(self):
        # linux_detect() runs in every process that connects, and a token left open
        # is exactly the side effect this module refuses to have.
        _, libraries = self._answer(read_fails=True)
        self.assertEqual(self._closed(libraries), [0xA1, 0xB2])

    def test_a_dll_that_will_not_load_is_cannot_tell(self):
        from pyguitest import session

        with mock.patch.object(session, "_win32_lib", lambda _name: None):
            self.assertIsNone(session._foreground_is_elevated())


class TestCaptureDetection(unittest.TestCase):
    """can_capture: a CLI tool is only one of three routes to pixels.

    Reporting "no screen capture" purely on an empty capture_tools sends
    someone off to install gnome-screenshot on a session that can already
    capture -- an X11 login with python-xlib, or any desktop with the
    Screenshot portal.
    """

    def _env(self, **overrides):
        base = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        blank = {
            "capture_tools": (),
            "has_xlib": False,
            "has_portal": False,
            "has_pygobject": False,
        }
        return dataclasses.replace(base, **{**blank, **overrides})

    def test_a_tool_is_enough(self):
        self.assertTrue(self._env(capture_tools=("grim",)).can_capture)

    def test_python_xlib_on_a_real_x_session_is_enough(self):
        self.assertTrue(
            self._env(has_xlib=True, session_type=SessionType.X11).can_capture
        )

    def test_python_xlib_under_xwayland_is_not_enough(self):
        # X11Backend withdraws SCREEN_CAPTURE under XWayland -- the X root
        # window does not contain the Wayland desktop -- so counting it
        # here would suppress the "install a screenshot tool" hint on
        # precisely the session that needs it.
        self.assertFalse(
            self._env(has_xlib=True, session_type=SessionType.XWAYLAND).can_capture
        )

    def test_python_xlib_without_an_x_session_is_not(self):
        # There is no X connection to make, so X11Backend cannot be built.
        self.assertFalse(
            self._env(has_xlib=True, session_type=SessionType.WAYLAND).can_capture
        )

    def test_the_portal_needs_both_halves(self):
        self.assertTrue(self._env(has_portal=True, has_pygobject=True).can_capture)
        self.assertFalse(self._env(has_portal=True, has_pygobject=False).can_capture)
        self.assertFalse(self._env(has_portal=False, has_pygobject=True).can_capture)

    def test_nothing_at_all_reports_no_capture(self):
        self.assertFalse(self._env().can_capture)


class TestWindowsSession(unittest.TestCase):
    """A Windows session, driven from a Linux machine.

    `_platform` is the seam, and patching it is what takes the Windows branch.
    Everything the probes then report is read from this host, so what is
    asserted is the *shape* of a Windows answer -- the classification order,
    the properties that were Linux-shaped until now, and the facts the summary
    reports -- rather than values only a Windows machine has.
    """

    def _detect(self, **variables):
        from pyguitest import session

        with mock.patch.object(session, "_platform", lambda: "win32"):
            return detect(env(**variables))

    def test_the_platform_wins_over_a_display_that_is_set(self):
        # Xming, VcXsrv and Exceed all set DISPLAY on Windows, and a Cygwin or
        # MSYS2 session sets both it and WAYLAND_DISPLAY. None of them means
        # what it means on Linux, and reading them first handed X11Backend a
        # fraction of the desktop while reporting full support for it.
        e = self._detect(
            DISPLAY=":0",
            WAYLAND_DISPLAY="wayland-0",
            XDG_SESSION_TYPE="x11",
            XDG_CURRENT_DESKTOP="GNOME",
        )
        self.assertIs(e.session_type, SessionType.WIN32)
        self.assertIs(e.compositor, Compositor.DWM)

    def test_the_capability_properties_agree_with_the_backend(self):
        # These three answer the same question the backend answers with a
        # capability, and disagreeing with it is the failure worth pinning:
        # `Win32Backend` declares SCREEN_CAPTURE and CLIPBOARD and reaches
        # both through user32/gdi32 with no tool on PATH, so an empty
        # `capture_tools`/`clipboard_tools` says nothing about Windows.
        #
        # Measured on Windows 11 before the fix: can_capture and
        # can_use_clipboard were both False beside a backend declaring both.
        # The Windows work gave can_inject_input its branch and missed these.
        e = dataclasses.replace(
            self._detect(),
            has_sendinput=True,
            capture_tools=(),
            clipboard_tools=(),
            input_tools=(),
        )
        self.assertTrue(e.can_inject_input)
        self.assertTrue(e.can_capture)
        self.assertTrue(e.can_use_clipboard)

    def test_a_linux_session_still_needs_a_tool_for_those(self):
        # The Windows branch must not leak: on Linux a clipboard genuinely
        # needs a tool, and claiming otherwise would suppress the hint that
        # says so.
        #
        # `linux_detect`, not `detect`: run on Windows, a bare detect()
        # classifies as WIN32 and this asserted the branch it is checking
        # cannot leak -- which is the one thing it must not do.
        # `linux_detect`, not `detect`: run on Windows, a bare detect()
        # classifies as WIN32 and this asserted the branch it is checking
        # cannot leak -- which is the one thing it must not do. `has_xlib` is
        # pinned too, since this host has python-xlib and X11 + xlib is its
        # own route to capture.
        e = dataclasses.replace(
            linux_detect(env(DISPLAY=":0", XDG_SESSION_TYPE="x11")),
            capture_tools=(),
            clipboard_tools=(),
            has_xlib=False,
            has_portal=False,
        )
        self.assertFalse(e.can_use_clipboard)
        self.assertFalse(e.can_capture)

    def test_the_compositor_is_not_read_out_of_the_desktop_name(self):
        # A desktop name a Cygwin session leaked is not evidence of a KWin or
        # Mutter session; DWM is the compositor whatever the variable says.
        e = self._detect(XDG_CURRENT_DESKTOP="KDE")
        self.assertIs(e.compositor, Compositor.DWM)

    def test_input_is_claimed_through_sendinput(self):
        # The lying Environment the Windows analysis predicted in the
        # abstract: every mechanism can_inject_input looks at is a Linux one,
        # so a Windows session injected input perfectly well and reported
        # False here -- after which the hints said to install ydotool.
        e = dataclasses.replace(self._detect(), has_sendinput=True, input_tools=())
        self.assertTrue(e.can_inject_input)
        self.assertEqual(e.input_transport, "SendInput")
        self.assertIn("SendInput", e.summary())

    def test_without_sendinput_nothing_is_claimed(self):
        e = dataclasses.replace(self._detect(), has_sendinput=False)
        self.assertFalse(e.can_inject_input)
        self.assertIsNone(e.input_transport)

    def test_atspi_is_unreachable_on_windows_even_with_all_its_parts(self):
        # A hand-built Environment can carry the Linux fields -- a Cygwin
        # session with pyatspi installed, say -- and AT-SPI still does not
        # exist on Windows. What says whether elements are reachable there is
        # has_comtypes, and it is deliberately not folded into this property.
        e = dataclasses.replace(
            self._detect(), has_atspi=True, has_pygobject=True, has_dogtail=True
        )
        self.assertFalse(e.can_use_atspi)

    def test_the_summary_names_the_window_station_and_the_integrity_level(self):
        e = dataclasses.replace(
            self._detect(), is_interactive_desktop=False, is_elevated=True
        )
        text = e.summary()
        self.assertIn("not on an interactive desktop", text)
        self.assertIn("elevated", text)

    def test_the_summary_reports_what_a_bug_report_needs(self):
        e = dataclasses.replace(
            self._detect(),
            windows_build=22621,
            windows_edition="Windows 11 Pro",
            dpi_awareness="per-monitor-v2",
            has_comtypes=True,
            has_sendinput=True,
        )
        text = e.summary()
        self.assertIn("build 22621", text)
        self.assertIn("Windows 11 Pro", text)
        self.assertIn("per-monitor-v2", text)
        # The mechanisms line cannot say "none detected" beside an `input` line
        # that names a transport: that disagreement is why this line exists.
        self.assertIn("sendinput", text)
        self.assertNotIn("none detected", text)

    def test_the_edition_is_corrected_once_and_agrees_everywhere(self):
        # Measured on a real build 26200 box, where the registry says
        # "Windows 10 Pro" and `doctor` printed that beside a `report --json`
        # already saying "Windows 11 Pro (build 26200)" -- one machine, one
        # run, two answers. The correction lives in session so both readers
        # get it; this pins the field, and the hints test pins the other side.
        from pyguitest import hints, session

        self.assertEqual(
            session._windows_edition_name(26200, "Windows 10 Pro"), "Windows 11 Pro"
        )
        # Below the floor, the registry is simply right and is left alone.
        self.assertEqual(
            session._windows_edition_name(19045, "Windows 10 Pro"), "Windows 10 Pro"
        )
        # Unreadable stays unreadable: "" is not an edition to fix up, and
        # each caller says what it wants in its place.
        self.assertEqual(session._windows_edition_name(26200, ""), "")
        with mock.patch.object(
            session, "_windows_version", lambda: (26200, "Windows 10 Pro")
        ):
            self.assertEqual(hints._windows_release(), "Windows 11 Pro (build 26200)")

    def test_the_notes_name_the_failures_that_are_silent(self):
        # Both failures are invisible from inside the process: UIPI drops the
        # input without an error, and a missing comtypes only means every
        # element query finds nothing.
        from pyguitest import session

        # The window station is pinned rather than inherited: this asserts the
        # *absence* of that note, and on a real Windows box reached over ssh
        # the station genuinely is not interactive -- so the note fired and
        # this failed for the one reason that is not a bug. The sibling test
        # below pins it the other way and asserts the note is there.
        # Both halves of the UIPI gate: an unelevated process *and* an
        # elevated window in front of it. Either alone is not the failure.
        with mock.patch.object(session, "_elevated", lambda: False):
            with mock.patch.object(session, "_foreground_is_elevated", lambda: True):
                with mock.patch.object(session, "_module", lambda name: False):
                    with mock.patch.object(
                        session, "_interactive_window_station", lambda: True
                    ):
                        e = self._detect()
        self.assertTrue(any("UIPI" in n for n in e.notes))
        self.assertTrue(any("pyguitest[windows]" in n for n in e.notes))
        self.assertFalse(any("interactive desktop" in n for n in e.notes))

    def test_an_ordinary_unelevated_session_is_not_warned_about_uipi(self):
        # Not elevated is the state of every normal login, so gating the note
        # on that alone put it in every Windows report ever printed -- which
        # is how a reader learns to skip the notes entirely. UIPI only bites
        # where the *target* is the more privileged of the two.
        from pyguitest import session

        for foreground in (False, None):
            with self.subTest(foreground_is_elevated=foreground):
                with mock.patch.object(session, "_elevated", lambda: False):
                    with mock.patch.object(
                        session,
                        "_foreground_is_elevated",
                        lambda value=foreground: value,
                    ):
                        with mock.patch.object(
                            session, "_interactive_window_station", lambda: True
                        ):
                            e = self._detect()
                self.assertFalse(any("UIPI" in n for n in e.notes))

    def test_a_non_interactive_window_station_is_reported_and_noted(self):
        from pyguitest import session

        with mock.patch.object(session, "_interactive_window_station", lambda: False):
            e = self._detect()
        self.assertFalse(e.is_interactive_desktop)
        self.assertTrue(any("no windows are visible" in n for n in e.notes))


class TestTheDpiAwarenessProbe(unittest.TestCase):
    """`_dpi_awareness`, against the opaque handle a real Windows hands back.

    A `DPI_AWARENESS_CONTEXT` is a handle, not one of the pseudo-handle
    constants: on Windows 11 build 26200 the thread context came back as `18`
    and compared equal to `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE` (-3) only
    through `AreDpiAwarenessContextsEqual`. The first version of this probe
    looked the value up directly and reported "" on that machine -- a gap no
    fake could have exposed, because a fake written from the documentation
    hands back the documented constant. So this one deliberately does not.
    """

    class _FakeUser32:
        """user32 answering an opaque context, as a real one does."""

        def __init__(self, context=18, equal_to=-3, comparer=True):
            self.context = context
            self.equal_to = equal_to
            self.GetThreadDpiAwarenessContext = _Function(lambda: self.context)
            if comparer:
                self.AreDpiAwarenessContextsEqual = _Function(self._equal)

        def _equal(self, left, right):
            return 1 if left == self.context and right == self.equal_to else 0

    def _awareness(self, **kwargs):
        from pyguitest import session

        user32 = self._FakeUser32(**kwargs)
        with mock.patch(
            "pyguitest.session._win32_lib",
            lambda name: user32 if name == "user32" else None,
        ):
            return session._dpi_awareness()

    def test_an_opaque_context_is_resolved_by_comparison(self):
        self.assertEqual(self._awareness(), "per-monitor")

    def test_per_monitor_v2_is_still_told_apart_from_per_monitor(self):
        # The whole reason the thread context is asked before
        # GetProcessDpiAwareness, which cannot express v2 at all.
        self.assertEqual(self._awareness(equal_to=-4), "per-monitor-v2")

    def test_a_context_matching_nothing_is_not_guessed_at(self):
        self.assertEqual(self._awareness(equal_to=-99), "")

    def test_an_older_windows_falls_back_to_the_direct_lookup(self):
        # Before 10 1607 there is no comparison function -- and no context
        # that can be anything but one of the documented values either.
        self.assertEqual(self._awareness(context=-2, comparer=False), "system")


class TestOtherSessionsGainNoWindowsFacts(unittest.TestCase):
    """The new fields default, and the defaults have to be safe ones."""

    def test_the_defaults_cannot_mislead_a_linux_session(self):
        e = linux_detect(env(WAYLAND_DISPLAY="wayland-0"))
        self.assertEqual(e.windows_build, 0)
        self.assertEqual(e.windows_edition, "")
        self.assertEqual(e.dpi_awareness, "")
        self.assertEqual(e.low_level_hooks_timeout_ms, 0)
        self.assertFalse(e.has_sendinput)
        self.assertFalse(e.has_comtypes)
        self.assertFalse(e.has_wgc)
        self.assertFalse(e.is_elevated)
        # None, not False: this is a Windows question, and False would be a
        # finding -- "the window in front is not elevated" -- on a session
        # where there is no such window.
        self.assertIsNone(e.foreground_is_elevated)
        # True, not False: the window-station question is about Windows, and a
        # session that has no window stations is not a more limited one -- so a
        # hint gated on this stays silent everywhere it does not apply.
        self.assertTrue(e.is_interactive_desktop)

    def test_no_windows_note_and_no_windows_line_reach_a_linux_session(self):
        e = linux_detect(env(DISPLAY=":0"))
        self.assertNotIn("windows      build", e.summary())
        for note in e.notes:
            with self.subTest(note=note):
                self.assertNotIn("UIPI", note)
                self.assertNotIn("pyguitest[windows]", note)
                self.assertNotIn("window station", note)


class TestTheUser32FreeProbes(unittest.TestCase):
    """The two Windows probes whose bodies can be driven with a fake DLL.

    Everything else in `_windows_environment` is a ctypes call whose shape is
    read from the documentation and cannot be exercised here; these two can
    be, so they are -- the comparison that decides `is_interactive_desktop`,
    and the arithmetic that reads a token's integrity level.
    """

    class _FakeUser32:
        """Answers the window-station calls, the way a real user32 does."""

        def __init__(self, station_name):
            self.station_name = station_name
            self.GetProcessWindowStation = _Function(lambda: 0x1234)
            self.GetUserObjectInformationW = _Function(self._name_of_station)

        def _name_of_station(self, station, index, buffer, size, needed):
            buffer.value = self.station_name
            return 1

    def _station_with(self, name):
        from pyguitest import session

        with mock.patch.object(
            session, "_win32_lib", lambda _name: self._FakeUser32(name)
        ):
            return session._interactive_window_station()

    def test_winsta0_is_the_interactive_station(self):
        self.assertTrue(self._station_with("WinSta0"))

    def test_the_comparison_does_not_depend_on_the_spelling(self):
        # Windows reports it as "WinSta0"; nothing about that casing is
        # guaranteed by anything, so both sides are folded.
        self.assertTrue(self._station_with("WINSTA0"))

    def test_a_service_station_is_not_interactive(self):
        # Session 0's station: everything enumerates as empty from there, and
        # nothing says why.
        self.assertFalse(self._station_with("Service-0x0-3e7$"))

    def test_a_dll_that_will_not_load_answers_cannot_tell(self):
        # True, not False: a machine with no user32 has no session-0 problem,
        # and a note saying it does would point the reader at the wrong thing.
        from pyguitest import session

        with mock.patch.object(session, "_win32_lib", lambda _name: None):
            self.assertTrue(session._interactive_window_station())


class TestTheIntegrityLevelArithmetic(unittest.TestCase):
    """The SID offsets in `_integrity_rid`, against the documented layout.

    This pins the arithmetic, not the Windows behaviour: the buffer here is
    built to the layout the documentation describes, and the first run on a
    real Windows machine is what confirms that the layout is right. What is
    worth having now is that a later edit cannot move an offset unnoticed.
    """

    def _label(self, *subauthorities):
        """A stand-in TOKEN_MANDATORY_LABEL: one SID_AND_ATTRIBUTES + a SID."""
        return token_label(*subauthorities)

    def _rid(self, *subauthorities):
        from pyguitest import session

        return session._integrity_rid(self._label(*subauthorities))

    def test_a_medium_integrity_sid_reads_as_medium(self):
        # S-1-16-8192, which is what an ordinary logged-in process carries.
        self.assertEqual(self._rid(16, 8192), 8192)

    def test_a_high_integrity_sid_reads_as_high(self):
        # S-1-16-12288, an elevated process: what UIPI is gated on.
        self.assertEqual(self._rid(16, 12288), 12288)

    def test_the_last_subauthority_is_the_one_that_counts(self):
        self.assertEqual(self._rid(16, 8192, 12288), 12288)

    def test_a_sid_with_no_subauthorities_is_zero_rather_than_a_crash(self):
        # Never happens on a real token; reading past the end of a short
        # buffer would be the alternative.
        self.assertEqual(self._rid(), 0)


class TestTheKeymapUnsafeNoteIsNotSuppressed(unittest.TestCase):
    """The note has to be decided by the tools this session can actually use.

    It used to ask `tools.best(INPUT_TOOLS, keymap_safe_only=True)`, which
    calls `discover()` with its defaults -- no compositor filtering, which
    `discover`'s own docstring says `best()` relies on. So it searched a
    strictly larger set than the list the note names: on a GNOME/Mutter
    Wayland session with both `wtype` and `ydotool` installed, the usable
    list is `('ydotool',)` and is keymap-unsafe, but `best()` answered
    `wtype` -- installed, keymap-safe, and excluded here by its own
    `compositors={"wlroots","cosmic"}`. The guard read "a keymap-safe tool
    exists" and stayed silent in exactly the session where the warning is
    true, and where trusting `wtype` means typing nothing at all.
    """

    @staticmethod
    def _installed():
        """The real wtype/ydotool entries, as a stand-in PATH would offer."""
        from pyguitest import tools as real_tools

        wanted = {"wtype": None, "ydotool": None}
        for tool in real_tools.INPUT_TOOLS:
            if tool.name in wanted:
                wanted[tool.name] = tool
        missing = [name for name, tool in wanted.items() if tool is None]
        if missing:
            raise AssertionError(f"INPUT_TOOLS no longer carries {missing}")
        return tuple(wanted.values())

    def test_the_note_appears_when_only_unusable_tools_are_keymap_safe(self):
        from pyguitest import tools as real_tools

        installed = self._installed()
        by_name = {tool.name: tool for tool in installed}
        # The scenario only means anything if these two really do differ.
        self.assertTrue(by_name["wtype"].keymap_safe)
        self.assertFalse(by_name["ydotool"].keymap_safe)
        self.assertNotIn("mutter", by_name["wtype"].compositors)

        def fake_discover(group, **kwargs):
            if group is not real_tools.INPUT_TOOLS:
                return ()
            compositor = kwargs.get("compositor")
            if compositor is None:
                return installed  # what the unfiltered best() used to see
            return tuple(
                tool
                for tool in installed
                if not tool.compositors or compositor in tool.compositors
            )

        with mock.patch.object(session._tools, "discover", fake_discover):
            environment = detect(
                {
                    "XDG_SESSION_TYPE": "wayland",
                    "WAYLAND_DISPLAY": "wayland-0",
                    "XDG_CURRENT_DESKTOP": "GNOME",
                }
            )
        note = [n for n in environment.notes if "keymap-unsafe" in n]
        self.assertTrue(
            note, f"the note was suppressed; notes were {environment.notes}"
        )
        self.assertIn("ydotool", note[0])
        self.assertNotIn("wtype", note[0])


if __name__ == "__main__":
    unittest.main()
