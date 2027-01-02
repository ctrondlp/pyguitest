"""Install advice: distribution detection and what it recommends."""

import contextlib
import dataclasses
import subprocess
import unittest
from unittest import mock

from pyguitest import hints
from pyguitest.capabilities import Capability, CapabilitySet
from pyguitest.hints import advice, detect_distro, hints_for
from pyguitest.session import (
    Compositor,
    Environment,
    SessionType,
    detect,
    toolkit_accessibility,
)

# The fields a fixture states for itself: the session's shape, read from
# `detect()` on a platform pinned by hand. Everything else in `Environment` is a
# probe of the machine, and belongs in `_ABSENT` -- `notes` included, which
# `detect()` writes from those probes ("libatspi is present but PyGObject is
# not") and which no hint reads. The guard below put `notes` here in the first
# draft of this set, and failed until it moved.
_SESSION_SHAPE = frozenset(
    {"session_type", "compositor", "desktop", "display", "wayland_display"}
)

# Every machine-read field, at the value `Environment` declares for it: no tools
# on PATH, no xlib, no portal, no SendInput, none of macOS' four grants. Those
# defaults are the package's own statement of what a hand-built Environment means
# -- "off Windows on purpose", "so a hint gated on this stays silent wherever it
# does not apply" -- and a fixture *is* a hand-built Environment, so it should
# say exactly that rather than describe the box the suite happens to run on.
#
# Derived from the dataclass instead of listed by hand, so a field added to
# `Environment` is covered by every fixture in this file the moment it exists.
# The one thing a derivation cannot know is a field whose declared default is
# not the bare answer, and that is the guards' job -- see
# `TestTheFixturesIgnoreTheMachine`.
_ABSENT = {
    f.name: (f.default_factory() if f.default is dataclasses.MISSING else f.default)
    for f in dataclasses.fields(Environment)
    if f.name not in _SESSION_SHAPE
}


def _every_tool(group, **flags):
    """`discover()`'s answer on a machine that has every tool it looks for.

    A macOS runner is one such machine without anybody installing anything:
    `pbcopy`, `pbpaste` and `screencapture` ship with the OS.
    """
    return tuple(group)


def _every_module(name):
    """`_module()`'s answer on a box with every binding this package can use.

    Named rather than a blanket True, which would also claim PyObjC on a machine
    that has none and send `detect()` down code paths only a Mac can walk.
    """
    return name in {"Xlib", "evdev", "gi", "dogtail", "dbus"}


@contextlib.contextmanager
def a_machine_that_has_everything():
    """`detect()`'s probes, answered as a host that has all of it.

    The five things `detect()` asks the machine beyond the platform: which tools
    are on PATH, which bindings import, whether a libei/Xtst library is there,
    whether a session portal answered, and whether there is an 'input' group to
    join. All of them answer "yes" inside this block, which is what lets a
    Windows box run the macOS runner's case -- see the guards for why that
    matters, and PR #41 for what it cost to learn.
    """
    with (
        mock.patch("pyguitest.session._tools.discover", side_effect=_every_tool),
        mock.patch("pyguitest.session._module", side_effect=_every_module),
        mock.patch("pyguitest.session._lib", return_value=True),
        mock.patch("pyguitest.session._portal", return_value=True),
        mock.patch("pyguitest.session._has_input_group", return_value=True),
    ):
        yield


def linux_detect(env):
    """`detect(env)` as it would answer on Linux, on a machine with nothing.

    Every fixture in this file goes through here, and there are two pins, for
    two leaks that each cost a CI run.

    The first is the platform: `_classify` asks `_platform()` *first* and, on
    Windows, asks nothing else -- the variables below mean nothing there, since
    several of them can be set by something that is not the OS. Without this
    pin, every "X11 session" and "wlroots session" in this file became a Windows
    one when the suite ran on Windows, and 47 tests asserted Linux advice
    against a Windows report. `detect()`'s own docstring names patching
    `_platform` as the way to test a platform you are not on; it applies just as
    much to the one you are not on by accident.

    The second is subtler, because it was invisible everywhere the suite had
    ever run: everything `detect()` does after the platform is a probe of the
    *machine*, and on CI's Windows and Linux runners every answer is "nothing",
    so the bare session this file is written against came out right there by
    luck. A macOS runner is not those runners. `pbcopy`, `pbpaste` and
    `screencapture` ship with the OS, so "a GNOME Wayland session with nothing
    installed" was quietly a session with a clipboard and a screenshot path,
    `can_use_clipboard` answered True, and the row producing "the clipboard"
    never fired -- PR #41's macOS job, the only job that failed, on a test no
    local run could have caught, because nothing on Windows or Linux has a
    `pbcopy` to find.

    So the machine's answers are replaced with `_ABSENT` rather than inherited,
    and a fixture built on this describes a session instead of a runner.
    `a_machine_that_has_everything()` puts the leak back deliberately, for the
    guards that require the fixtures not to notice it.
    """
    with mock.patch("pyguitest.session._platform", return_value="linux"):
        return dataclasses.replace(detect(env), **_ABSENT)


def environment(**overrides):
    """The default fixture: a GNOME Wayland session, on a bare machine."""
    base = linux_detect(
        {"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "GNOME"}
    )
    return dataclasses.replace(base, **overrides)


def windows_environment(**overrides):
    """A Windows Environment, as detect() would build one on that machine.

    Made by replacing fields on a Linux one, so everything this session has
    nothing of -- no tools on PATH, no xlib, no portal -- is inherited rather
    than restated in a second place. That inheritance is host-free by
    construction now rather than by the luck of the runner: see `linux_detect`.
    What differs is what a Windows detect() sets, and the values here are the
    unremarkable ones: an interactive desktop, no elevated window in front, a
    build past every version floor, and the two things that really are
    installable already installed.

    Merged rather than passed twice, so that an override naming one of these
    fields wins instead of colliding with the default.
    """
    baseline = {
        "session_type": SessionType.WIN32,
        "compositor": Compositor.DWM,
        "has_comtypes": True,
        "has_sendinput": True,
        "is_interactive_desktop": True,
        "is_elevated": False,
        "foreground_is_elevated": False,
        "windows_build": 22631,
        "windows_edition": "Windows 11 Pro",
        "image_tools": ("compare",),
    }
    return dataclasses.replace(environment(), **{**baseline, **overrides})


class TestTheFixturesIgnoreTheMachine(unittest.TestCase):
    """Neither fixture may describe whichever box built it.

    This is PR #41's macOS runner, runnable anywhere: a host that answers every
    probe `detect()` makes with "yes" -- the clipboard tools macOS ships, its
    screenshot tool, python-xlib, a portal, an 'input' group -- must build the
    same environments, and render the same advice, as the bare machine the
    Windows and Linux runners already are. It failed on macOS and nowhere else,
    because no other runner has a `pbcopy` to find, and this is the only place
    that class of bug is caught before a push.
    """

    def test_the_split_of_shape_and_machine_is_exhaustive_and_spelled_right(self):
        """`_ABSENT` is derived, so only the shape set can be wrong.

        A name in `_SESSION_SHAPE` that is not a field is a machine-read field
        left un-reset -- silently, since it is missing from `_ABSENT` too -- and
        a field in neither set is one this file stopped resetting.
        """
        known = {f.name for f in dataclasses.fields(Environment)}
        self.assertEqual(_SESSION_SHAPE - known, set())
        self.assertEqual(set(_ABSENT) | _SESSION_SHAPE, known)

    def test_a_loaded_host_builds_the_same_environments(self):
        for build in (environment, windows_environment):
            with self.subTest(fixture=build.__name__):
                bare = build()
                with a_machine_that_has_everything():
                    loaded = build()
                self.assertEqual(bare, loaded)

    def test_a_loaded_host_renders_the_same_advice(self):
        """The whole report, not just the rows: the wording is compared too."""
        for build in (environment, windows_environment):
            with self.subTest(fixture=build.__name__):
                bare = advice(build(), distro="fedora")
                with a_machine_that_has_everything():
                    loaded = advice(build(), distro="fedora")
                self.assertEqual(bare, loaded)


class TestDistroDetection(unittest.TestCase):
    def test_direct_id(self):
        self.assertEqual(detect_distro("ID=fedora\nVERSION_ID=44"), "fedora")
        self.assertEqual(detect_distro("ID=arch"), "arch")

    def test_the_bsds_are_recognised(self):
        # Verified against a live GhostBSD 26.1 box: it sets ID=ghostbsd and
        # carries no ID_LIKE line at all, so it needs its own entry rather
        # than resolving onto FreeBSD the way a Linux derivative would.
        self.assertEqual(detect_distro('ID=freebsd\nVERSION_ID="15.0"'), "freebsd")
        self.assertEqual(
            detect_distro('NAME="GhostBSD"\nID="ghostbsd"\nVERSION_ID="26.1"'),
            "freebsd",
        )

    def test_pacman_distributions_that_name_no_parent(self):
        # KaOS sets ID=kaos and carries no ID_LIKE, so without an entry the
        # doctor printed no install command at all -- confirmed on the live
        # box. It resolves to its own family rather than onto arch, because
        # its package names genuinely differ: python3-gobject3 rather than
        # python-gobject, no pyatspi at all, and spectacle in place of grim.
        # Borrowing Arch's names produced a command that failed on the
        # first one.
        self.assertEqual(detect_distro('NAME="KaOS"\nID=kaos'), "kaos")
        self.assertIn("python3-gobject3", hints._PACKAGES["kaos"]["atspi"])
        self.assertEqual(hints._PACKAGES["kaos"]["capture"], "spectacle")

    def test_id_like_is_used_when_the_id_is_unknown(self):
        # Derivatives name their parent, so Mint resolves through Ubuntu.
        self.assertEqual(
            detect_distro('ID=linuxmint\nID_LIKE="ubuntu debian"'), "debian"
        )

    def test_quotes_are_stripped(self):
        self.assertEqual(detect_distro('ID="opensuse-leap"\nID_LIKE="suse"'), "suse")

    def test_unknown_distribution_is_none_not_an_error(self):
        self.assertIsNone(detect_distro("ID=plan9"))
        self.assertIsNone(detect_distro(""))

    def test_specific_id_wins_regardless_of_line_order(self):
        # Regression: ID and ID_LIKE were merged in file order, so a file
        # listing ID_LIKE before ID let the generic family beat the
        # specific one. Both are recognised families here but disagree, so
        # the wrong answer ("arch") is distinguishable from the right one.
        self.assertEqual(detect_distro('ID_LIKE="arch"\nID=fedora'), "fedora")

        # A derivative whose own ID is unrecognised still falls through to
        # ID_LIKE, in either line order.
        self.assertEqual(
            detect_distro('ID_LIKE="ubuntu debian"\nID=linuxmint'), "debian"
        )


class TestHints(unittest.TestCase):
    def test_missing_atspi_is_reported_first(self):
        found = list(hints_for(environment(has_pygobject=False), distro="fedora"))
        self.assertEqual(found[0].component, "AT-SPI")
        self.assertIn("dnf install", found[0].command)
        self.assertIn("python3-gobject", found[0].command)

    def test_package_names_differ_by_distribution(self):
        env = environment(has_pygobject=False)
        debian = next(iter(hints_for(env, distro="debian")))
        self.assertIn("apt install", debian.command)
        self.assertIn("python3-gi", debian.command)
        arch = next(iter(hints_for(env, distro="arch")))
        self.assertIn("pacman", arch.command)

    def test_missing_imagemagick_is_hinted_with_the_right_package_name(self):
        env = environment(
            has_atspi=True,
            has_pygobject=True,
            has_dogtail=True,
            capture_tools=("grim",),
            input_tools=("wdotool",),
            image_tools=(),
        )
        fedora = next(
            h
            for h in hints_for(env, distro="fedora")
            if h.component == "template matching"
        )
        self.assertIn("dnf install", fedora.command)
        self.assertIn("ImageMagick", fedora.command)
        debian = next(
            h
            for h in hints_for(env, distro="debian")
            if h.component == "template matching"
        )
        self.assertIn("apt install", debian.command)
        self.assertIn("imagemagick", debian.command)

    def test_unknown_distribution_still_names_the_component(self):
        hint = next(iter(hints_for(environment(has_pygobject=False), distro="plan9")))
        self.assertEqual(hint.component, "AT-SPI")
        self.assertIsNone(hint.command)
        text = advice(environment(has_pygobject=False), distro="plan9")
        self.assertIn("install through your distribution", text)
        # There is no package name to give on an unrecognised distribution,
        # but the upstream project names still are: what the reader needs
        # is something to search their own repository for, and "ask your
        # distribution" on its own was not that.
        self.assertIn("PyGObject", text)

    def test_nothing_missing_says_so(self):
        complete = environment(
            has_atspi=True,
            has_pygobject=True,
            has_dogtail=True,
            capture_tools=("grim",),
            input_tools=("wdotool",),
            image_tools=("compare",),
            # Discovery never finds one on this fixture's GNOME/Wayland
            # session -- wl-copy needs wlr-data-control and the X11 tools
            # cannot see a Wayland client -- so "complete" has to say so
            # explicitly or the clipboard hint fires and nothing is
            # complete anywhere.
            clipboard_tools=("wl-copy",),
        )
        self.assertEqual(list(hints_for(complete)), [])
        self.assertIn("Nothing missing", advice(complete))

    def test_advice_mentions_the_extra_only_when_atspi_is_missing(self):
        with_atspi = environment(
            has_atspi=True,
            has_pygobject=True,
            has_dogtail=True,
            capture_tools=("grim",),
            input_tools=("wdotool",),
            image_tools=("compare",),
        )
        self.assertNotIn("[atspi]", advice(with_atspi))
        self.assertIn("[atspi]", advice(environment(has_pygobject=False)))

    def test_end_user_advice_never_suggests_an_editable_install(self):
        # `-e` is for developing this package, not for using it. Match the
        # whole flag: package names like python3-evdev contain "-e".
        text = advice(environment(has_pygobject=False))
        self.assertNotIn("pip install -e", text)
        self.assertIn("pip install 'pyguitest[atspi]'", text)


class TestToolkitAccessibilityHint(unittest.TestCase):
    """The GTK accessibility bridge hint, and where it must stay quiet.

    The setting being off is not evidence of a problem on its own -- the
    machine this was written on is a GNOME session with it off and AT-SPI
    working perfectly -- so most of these assert silence. A hint that fires
    where nothing is wrong costs more than one that never fires at all: it
    teaches people to skim past `doctor`.
    """

    def _hints(self, compositor, probe, **overrides):
        # Passed in, not mocked: hints_for is pure by design -- calling the
        # probe from inside it would make every hint test open a session-bus
        # connection through dconf. See hints_for's own docstring for what
        # that did to tests/test_portal_dbusmock.py.
        env = environment(compositor=compositor, **overrides)
        return list(hints_for(env, distro="fedora", toolkit_accessibility=probe))

    def _fired(self, hints):
        return [h for h in hints if h.component == "the GTK accessibility bridge"]

    def _usable_atspi(self):
        return {"has_atspi": True, "has_pygobject": True, "has_dogtail": True}

    def test_it_fires_on_kde_when_the_setting_is_off(self):
        hints = self._hints(Compositor.KWIN, False, **self._usable_atspi())
        (hint,) = self._fired(hints)
        self.assertIn("gsettings set", hint.command)
        self.assertIn("toolkit-accessibility", hint.command)

    def test_it_stays_quiet_on_gnome_with_the_setting_off(self):
        # The false positive this scoping exists to avoid: measured live,
        # GNOME has it off and AT-SPI works.
        self.assertEqual(
            self._fired(self._hints(Compositor.MUTTER, False, **self._usable_atspi())),
            [],
        )

    def test_it_stays_quiet_on_wlroots_where_nothing_was_observed(self):
        self.assertEqual(
            self._fired(self._hints(Compositor.WLROOTS, False, **self._usable_atspi())),
            [],
        )

    def test_it_stays_quiet_when_the_setting_is_on(self):
        self.assertEqual(
            self._fired(self._hints(Compositor.KWIN, True, **self._usable_atspi())), []
        )

    def test_it_stays_quiet_when_the_question_could_not_be_asked(self):
        # None is "unknowable", not "off": no PyGObject, or no GNOME schemas
        # installed at all, which is the normal state of a minimal box.
        self.assertEqual(
            self._fired(self._hints(Compositor.KWIN, None, **self._usable_atspi())), []
        )

    def test_it_defers_to_the_install_hint_when_atspi_is_not_usable_at_all(self):
        # Telling someone to flip a setting for a bridge they have not
        # installed is noise; the AT-SPI hint already covers that case.
        hints = self._hints(Compositor.KWIN, False, has_dogtail=False)
        self.assertEqual(self._fired(hints), [])
        self.assertTrue([h for h in hints if h.component == "AT-SPI"])


class TestAccessibilityBusHint(unittest.TestCase):
    """A bus that refuses connections, which installing nothing will fix."""

    _USABLE = {"has_atspi": True, "has_pygobject": True, "has_dogtail": True}

    def _components(self, answer, **overrides):
        env = environment(**{**self._USABLE, **overrides})
        return [h.component for h in hints_for(env, distro="fedora", a11y_bus=answer)]

    def test_a_refused_bus_is_named(self):
        text = advice(environment(**self._USABLE), distro="fedora", a11y_bus=False)
        self.assertIn("the accessibility bus", text)
        self.assertIn("Log out and back in", " ".join(text.split()))

    def test_an_answering_or_unasked_bus_is_not(self):
        for answer in (True, None):
            with self.subTest(answer=answer):
                self.assertNotIn("the accessibility bus", self._components(answer))

    def test_it_defers_to_the_install_hint(self):
        components = self._components(False, has_dogtail=False)
        self.assertIn("AT-SPI", components)
        self.assertNotIn("the accessibility bus", components)

    def test_it_replaces_the_kde_bridge_hint(self):
        env = environment(compositor=Compositor.KWIN, **self._USABLE)
        components = [
            h.component
            for h in hints_for(
                env, distro="fedora", toolkit_accessibility=False, a11y_bus=False
            )
        ]
        self.assertIn("the accessibility bus", components)
        self.assertNotIn("the GTK accessibility bridge", components)


class TestTheProbeItself(unittest.TestCase):
    """`gsettings get`, and every way it can decline to answer.

    The probe shells out rather than reading GSettings in-process, which is
    not a style preference: an in-process read goes through dconf, which
    opens a session-bus connection that GDBus then caches for the whole
    process -- and that cached connection survives the
    DBUS_SESSION_BUS_ADDRESS swap tests/test_portal_dbusmock.py makes, so
    those tests end up negotiating against the real portal and raising real
    consent dialogs. That is measured, not theoretical: it happened.
    """

    def _run(self, **result):
        completed = subprocess.CompletedProcess(
            args=["gsettings"],
            returncode=result.get("returncode", 0),
            stdout=result.get("stdout", ""),
            stderr="",
        )
        return mock.patch("subprocess.run", return_value=completed)

    def test_true_and_false_are_read(self):
        with self._run(stdout="true\n"):
            self.assertIs(toolkit_accessibility(), True)
        with self._run(stdout="false\n"):
            self.assertIs(toolkit_accessibility(), False)

    def test_a_missing_schema_reports_none_rather_than_false(self):
        # gsettings exits non-zero when the schema is not installed, which
        # is "cannot ask" -- reporting it as False would make every machine
        # without GNOME schemas look misconfigured.
        with self._run(returncode=1, stdout=""):
            self.assertIsNone(toolkit_accessibility())

    def test_a_missing_gsettings_binary_reports_none(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertIsNone(toolkit_accessibility())

    def test_a_hanging_gsettings_reports_none_rather_than_hanging(self):
        # doctor and debug call this; a diagnostic that hangs is worse than
        # one that says it could not tell.
        with mock.patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="gsettings", timeout=5),
        ):
            self.assertIsNone(toolkit_accessibility())

    def test_unexpected_output_reports_none(self):
        with self._run(stdout="something else entirely"):
            self.assertIsNone(toolkit_accessibility())

    def test_it_never_imports_gi(self):
        # The property the subprocess exists to provide, pinned so a future
        # "simplification" back to Gio.Settings fails here rather than in
        # two unrelated portal tests a week later.
        with self._run(stdout="true\n") as run:
            toolkit_accessibility()
        self.assertEqual(run.call_args.args[0][0], "gsettings")


class TestInputAdvice(unittest.TestCase):
    """A live Fedora run showed the advice naming an uninstallable package.

    libei and the portal were both present, so the mechanism existed -- but the
    only tool that speaks them, wdotool, is packaged by no distribution. The
    advice now leads with what dnf can actually install.
    """

    def _input_only(self, **overrides):
        base = {
            "has_atspi": True,
            "has_pygobject": True,
            "has_dogtail": True,
            "capture_tools": ("grim",),
            "input_tools": (),
            "uinput_writable": False,
            # Pinned rather than inherited from the host: detect() reads
            # this off the real machine, so leaving it would make the
            # assertions below depend on whether the box running the suite
            # happens to have an 'input' group. FreeBSD does not.
            "has_input_group": True,
        }
        return environment(**{**base, **overrides})

    def test_recommends_installable_packages_not_a_source_build(self):
        hints = list(hints_for(self._input_only(has_libei=True), distro="fedora"))
        commands = " ".join(h.command or "" for h in hints)
        self.assertIn("dnf install", commands)
        self.assertIn("python3-evdev", commands)
        self.assertIn("ydotool", commands)

    def test_the_input_group_step_is_stated(self):
        # Installing the package alone is not enough; /dev/uinput is root-only.
        hints = list(hints_for(self._input_only(), distro="fedora"))
        components = [h.component for h in hints]
        self.assertIn("membership of the 'input' group", components)
        group_hint = next(h for h in hints if "input' group" in h.component)
        self.assertIn("usermod -aG input", group_hint.command)

    def test_no_input_group_means_no_advice_to_join_one(self):
        # FreeBSD has /dev/uinput through cuse, owned root:wheel 0600, and
        # no 'input' group -- so the old advice named a group that was not
        # there, then followed it with a udev rule for a system with no udev.
        hints = list(
            hints_for(self._input_only(has_input_group=False), distro="freebsd")
        )
        components = [h.component for h in hints]
        self.assertNotIn("membership of the 'input' group", components)
        # The injection advice itself still stands; only the group step goes.
        self.assertIn("input injection", components)

    def test_freebsd_is_given_pkg_names_not_generic_advice(self):
        hints = list(hints_for(self._input_only(), distro="freebsd"))
        commands = " ".join(h.command or "" for h in hints)
        self.assertIn("sudo pkg install", commands)

    def test_wdotool_is_mentioned_only_as_a_caveat(self):
        # It is the sole keymap-safe option on GNOME, but no distro ships it,
        # so it must not appear as an install instruction.
        text = advice(self._input_only(has_libei=True), distro="fedora")
        self.assertIn("wdotool", text)
        self.assertIn("no distribution packages", text)
        self.assertNotIn("install wdotool", text)

    def test_writable_uinput_needs_no_input_advice(self):
        env = environment(
            has_atspi=True,
            has_pygobject=True,
            has_dogtail=True,
            capture_tools=("grim",),
            input_tools=(),
            uinput_writable=True,
            has_evdev=True,
        )
        components = [h.component for h in hints_for(env)]
        self.assertNotIn("input injection", components)

    def test_writable_uinput_without_evdev_still_needs_input_advice(self):
        # Regression: a writable /dev/uinput proves permissions are fine, not
        # that python-evdev is importable -- UinputBackend needs both. A box
        # with the device already writable but the pip package never
        # installed used to be told nothing was missing.
        env = environment(
            has_atspi=True,
            has_pygobject=True,
            has_dogtail=True,
            capture_tools=("grim",),
            input_tools=(),
            uinput_writable=True,
            has_evdev=False,
        )
        hints = list(hints_for(env, distro="fedora"))
        components = [h.component for h in hints]
        self.assertIn("input injection", components)
        input_hint = next(h for h in hints if h.component == "input injection")
        self.assertIn("python3-evdev", input_hint.command)
        # The device is already writable, so telling the user to join the
        # 'input' group would be a dead end -- nothing here is a permission
        # problem.
        self.assertNotIn("membership of the 'input' group", components)


class TestClipboardAdvice(unittest.TestCase):
    """The one gap where installing something is not always the answer.

    `can_use_clipboard` existed and nothing consulted it, so `doctor` was
    silent on a session with no clipboard path at all -- including every
    GNOME session, where that is permanent rather than a missing package.
    """

    def _no_clipboard(self, **overrides):
        base = {
            "has_atspi": True,
            "has_pygobject": True,
            "has_dogtail": True,
            "capture_tools": ("grim",),
            "input_tools": ("wdotool",),
            "image_tools": ("compare",),
            "clipboard_tools": (),
        }
        return environment(**{**base, **overrides})

    def _hint(self, env):
        # distro is pinned for the reason _hints pins it: left unset,
        # hints_for reads the *host's* /etc/os-release, and `command` is
        # None for any distro _FAMILIES does not know -- so these tests
        # passed on Fedora and errored on FreeBSD, Alpine or NixOS.
        hints = hints_for(env, distro="fedora")
        return next(h for h in hints if h.component == "the clipboard")

    def test_gnome_is_pointed_at_the_portal_not_at_a_package(self):
        # Mutter implements no wlr-data-control, so there is nothing to
        # install: recommending wl-clipboard here would send someone off to
        # install a tool that runs, exits 0 and copies nothing.
        hint = self._hint(self._no_clipboard())
        self.assertFalse(hint.installable)
        self.assertIsNone(hint.command)
        self.assertIn('backend="portal"', hint.why)
        self.assertIn('"clipboard": True', hint.why)

    def test_kwin_is_told_to_install_wl_clipboard(self):
        # KWin is not a wlroots compositor but carries the protocol anyway,
        # which is why the tool is keyed off the compositor and not off
        # whether the session is Wayland.
        hint = self._hint(self._no_clipboard(compositor=Compositor.KWIN))
        self.assertIn("wl-clipboard", hint.command)
        self.assertTrue(hint.installable)

    def test_x11_is_told_to_install_xclip(self):
        hint = self._hint(
            self._no_clipboard(
                compositor=Compositor.OTHER, session_type=SessionType.X11
            )
        )
        self.assertIn("xclip", hint.command)

    def test_a_session_with_a_clipboard_tool_hears_nothing(self):
        env = self._no_clipboard(
            compositor=Compositor.KWIN, clipboard_tools=("wl-copy",)
        )
        self.assertNotIn("the clipboard", [h.component for h in hints_for(env)])


class TestToolRecommendationsAreKeyedByCompositor(unittest.TestCase):
    """Recommendations must fit the compositor, not just the distro.

    Regression: input and capture recommendations were keyed only on distro
    family, so a Fedora+sway user was told to install gnome-screenshot
    (captures nothing there) and ydotool (the keymap-unsafe tool tools.py
    ranks last) even though grim and wtype are both ordinarily packaged and
    actually work on that compositor.
    """

    def _wlroots(self, **overrides):
        from pyguitest.session import Compositor, SessionType

        base = linux_detect(
            {"WAYLAND_DISPLAY": "wayland-0", "SWAYSOCK": "/run/sway.sock"}
        )
        self.assertIs(base.compositor, Compositor.WLROOTS)
        self.assertIs(base.session_type, SessionType.WAYLAND)
        return dataclasses.replace(
            base,
            capture_tools=(),
            input_tools=(),
            uinput_writable=False,
            **overrides,
        )

    def _x11(self, **overrides):
        from pyguitest.session import SessionType

        base = linux_detect({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"})
        self.assertIs(base.session_type, SessionType.X11)
        return dataclasses.replace(
            base,
            capture_tools=(),
            input_tools=(),
            uinput_writable=False,
            **overrides,
        )

    def test_wlroots_capture_recommends_grim_not_gnome_screenshot(self):
        hints = list(hints_for(self._wlroots(), distro="fedora"))
        hint = next(h for h in hints if h.component == "screenshots")
        self.assertIn("grim", hint.command)
        self.assertNotIn("gnome-screenshot", hint.command)

    def test_kwin_capture_recommends_spectacle_not_gnome_screenshot(self):
        # Same bug as the wlroots one above, unfixed on the other side:
        # gnome-screenshot reads the X root (tools.py's x_root_only), so on
        # a KDE Wayland session it installs a tool that captures nothing.
        # spectacle is KDE's own, and the distro table cannot express this
        # because it holds one capture name per distribution, not per
        # desktop.
        from pyguitest.session import Compositor

        env = environment(
            compositor=Compositor.KWIN, capture_tools=(), has_portal=False
        )
        hint = next(
            h for h in hints_for(env, distro="fedora") if h.component == "screenshots"
        )
        self.assertIn("spectacle", hint.command)
        self.assertNotIn("gnome-screenshot", hint.command)

    def test_wlroots_input_recommends_wtype_not_ydotool(self):
        hints = list(hints_for(self._wlroots(), distro="fedora"))
        input_hint = next(h for h in hints if h.component == "input injection")
        self.assertIn("wtype", input_hint.command)
        self.assertNotIn("ydotool", input_hint.command)
        # wtype needs no /dev/uinput access, so the group hint is moot here.
        self.assertNotIn(
            "membership of the 'input' group", [h.component for h in hints]
        )

    def test_x11_input_recommends_xdotool_not_ydotool(self):
        hints = list(hints_for(self._x11(), distro="debian"))
        input_hint = next(h for h in hints if h.component == "input injection")
        self.assertIn("xdotool", input_hint.command)
        self.assertNotIn("ydotool", input_hint.command)

    def test_ydotool_caveat_is_absent_when_xdotool_is_recommended(self):
        text = advice(self._x11(), distro="debian")
        self.assertNotIn("ydotoold", text)

    def test_x11_still_recommends_xdotool_when_only_ydotool_is_present(self):
        # Confirmed live on Ubuntu 24.04/Xfce: a real X11 session with
        # ydotool installed but /dev/uinput unwritable used to get no input
        # hint at all, because "some input tool exists" short-circuited the
        # recommendation -- even though xdotool, which this exact session
        # can use without touching /dev/uinput, was never suggested.
        env = dataclasses.replace(self._x11(), input_tools=("ydotool",))
        input_hint = next(
            h
            for h in hints_for(env, distro="debian")
            if h.component == "input injection"
        )
        self.assertIn("xdotool", input_hint.command)

    def test_x11_says_nothing_once_xdotool_is_already_present(self):
        env = dataclasses.replace(self._x11(), input_tools=("xdotool",))
        components = [h.component for h in hints_for(env, distro="debian")]
        self.assertNotIn("input injection", components)

    def test_mutter_still_recommends_ydotool_as_the_true_last_resort(self):
        # Unchanged from before: Mutter implements no wlroots protocol, so
        # ydotool genuinely is the only packaged option there.
        hints = list(
            hints_for(
                environment(
                    capture_tools=(),
                    input_tools=(),
                    uinput_writable=False,
                    # Pinned: environment() builds on a real detect(), so
                    # without this the group assertion below depends on
                    # whether the host has an 'input' group. FreeBSD does not.
                    has_input_group=True,
                ),
                distro="fedora",
            )
        )
        input_hint = next(h for h in hints if h.component == "input injection")
        self.assertIn("ydotool", input_hint.command)
        self.assertIn("membership of the 'input' group", [h.component for h in hints])


class TestCaptureHintFollowsEveryRoute(unittest.TestCase):
    """The screenshot hint must not fire where capture already works.

    Regression risk introduced with the portal and X11 capture paths: the
    hint keyed on capture_tools alone, so an X11 login with python-xlib --
    which captures and encodes a PNG with no tool at all -- was still told
    to install one.
    """

    def _hint(self, **overrides):
        base = {
            "has_atspi": True,
            "has_pygobject": True,
            "has_dogtail": True,
            "capture_tools": (),
            "input_tools": ("wdotool",),
            "image_tools": ("compare",),
        }
        env = environment(**{**base, **overrides})
        found = hints_for(env, distro="fedora")
        return next((h for h in found if h.component == "screenshots"), None)

    def test_no_route_at_all_is_hinted(self):
        self.assertIsNotNone(self._hint())

    def test_python_xlib_on_an_x_session_silences_it(self):
        self.assertIsNone(self._hint(has_xlib=True, session_type=SessionType.X11))

    def test_the_portal_changes_the_advice_rather_than_silencing_it(self):
        # The portal captures, so "install a screenshot tool" would be
        # wrong -- but staying silent would be worse. Automatic composition
        # never reaches portalcapture (it is opt-in, because its first use
        # prompts), so a plain connect() on such a session cannot
        # screenshot at all, and nothing else would say so.
        hint = self._hint(has_portal=True, has_pygobject=True)
        self.assertIsNotNone(hint)
        self.assertIn("portalcapture", hint.why)
        # Nothing to install: no tool can work on this session.
        self.assertIsNone(hint.command)
        self.assertFalse(hint.installable)
        # Regression: advice() used to append a generic "(install it
        # through your distribution)" fallback whenever command was None,
        # contradicting the "no tool can work" text right above it.
        env = environment(
            has_atspi=True,
            has_pygobject=True,
            has_dogtail=True,
            capture_tools=(),
            has_portal=True,
            input_tools=("wdotool",),
            image_tools=("compare",),
        )
        self.assertNotIn("install it through your distribution", advice(env))

    def test_a_working_tool_silences_it_completely(self):
        self.assertIsNone(self._hint(capture_tools=("grim",)))

    def test_native_x11_capture_silences_it_completely(self):
        # python-xlib on a real X session captures with no tool and no
        # portal, so there is nothing to advise.
        self.assertIsNone(
            self._hint(has_xlib=True, session_type=SessionType.X11, has_portal=True)
        )


class TestGnomeShellExtensionHint(unittest.TestCase):
    """Whether the pyguitest-window-control extension is missing.

    Unlike every other hint, this one cannot be answered from `environment`
    alone -- detecting it needs a real D-Bus call, which session.py's
    detect() deliberately never makes (see its module docstring). So the
    signal instead comes from the capability set a live connect() actually
    assembled: WINDOW_PLACEMENT is a reliable stand-in for "the extension
    joined the composite", since AT-SPI never provides it on Mutter (Mutter
    exposes no foreign-toplevel protocol for AT-SPI to read placement from).
    """

    def _complete(self, **overrides):
        base = {
            "has_atspi": True,
            "has_pygobject": True,
            "has_dogtail": True,
            "capture_tools": ("grim",),
            "input_tools": ("wdotool",),
            "image_tools": ("compare",),
            "clipboard_tools": ("wl-copy",),
        }
        return environment(**{**base, **overrides})

    def test_fires_when_the_extension_never_joined_the_composite(self):
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST})
        found = list(hints_for(env, capabilities=caps))
        self.assertEqual([h.component for h in found], ["window control extension"])
        hint = found[0]
        self.assertIsNone(hint.command)
        self.assertFalse(hint.installable)
        self.assertIn("gnome-shell-extension/README.md", hint.why)

    def test_silent_once_the_extension_is_active(self):
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST, Capability.WINDOW_PLACEMENT})
        self.assertEqual(list(hints_for(env, capabilities=caps)), [])

    def test_silent_when_no_capability_set_was_supplied(self):
        # The common case: callers that never connected (or don't pass
        # capabilities through) get every other hint but not this one --
        # there is no live evidence either way, so staying silent beats
        # guessing "missing" and nagging a desktop that has it installed.
        env = self._complete()
        found = list(hints_for(env))
        self.assertNotIn("window control extension", [h.component for h in found])

    def test_silent_off_mutter_regardless_of_capabilities(self):
        # The extension is GNOME-specific; a wlroots or KWin session missing
        # WINDOW_PLACEMENT has an entirely different (and already-hinted)
        # cause, not "install a GNOME Shell extension".
        env = self._complete(compositor=Compositor.WLROOTS)
        caps = CapabilitySet({Capability.WINDOW_LIST})
        found = list(hints_for(env, capabilities=caps))
        self.assertNotIn("window control extension", [h.component for h in found])

    def test_advice_never_suggests_a_distro_package_for_it(self):
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST})
        text = advice(env, capabilities=caps)
        self.assertIn("window control extension", text)
        self.assertIn("gnome-extensions enable", text)
        self.assertNotIn("install it through your distribution", text)

    def test_inactive_extension_advises_a_relogin_not_a_reinstall(self):
        # The state that cost a full debugging session on Ubuntu .88: the
        # extension installed and enabled but not loaded, so clicks worked
        # while every keyboard-focus control silently failed. The advice must
        # say "log out and back in", not "install it by hand".
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST})
        found = list(hints_for(env, capabilities=caps, extension_state="inactive"))
        self.assertEqual(
            [h.component for h in found],
            ["window control extension (installed but not loaded)"],
        )
        hint = found[0]
        self.assertIsNone(hint.command)
        self.assertFalse(hint.installable)
        self.assertIn("Log out and back in", hint.why)
        self.assertNotIn("Install it by hand", hint.why)

    def test_errored_extension_points_at_the_shell_log(self):
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST})
        found = list(hints_for(env, capabilities=caps, extension_state="error"))
        self.assertEqual(
            [h.component for h in found],
            ["window control extension (failed to load)"],
        )
        self.assertIn("journalctl", found[0].why)

    def test_unknown_state_keeps_the_plain_install_wording(self):
        # None is the default and the honest answer when the probe could not
        # run or the extension is genuinely absent -- the plain advice is
        # correct there, so the wording must not change.
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST})
        found = list(hints_for(env, capabilities=caps, extension_state=None))
        self.assertEqual([h.component for h in found], ["window control extension"])
        self.assertIn("Install it by hand", found[0].why)

    def test_an_active_state_does_not_invent_a_second_hint(self):
        # extension_state only refines the wording; it never manufactures or
        # suppresses the hint, which is driven solely by WINDOW_PLACEMENT.
        # (A live session reporting "active" here would be contradictory, but
        # the function must not crash or invent a second hint if it happens.)
        env = self._complete()
        caps = CapabilitySet({Capability.WINDOW_LIST})
        found = list(hints_for(env, capabilities=caps, extension_state="active"))
        self.assertEqual([h.component for h in found], ["window control extension"])


class TestTierSixHint(unittest.TestCase):
    """Whether python-xlib is worth recommending for tier-6 queries.

    X11Backend is the only backend that serves POINTER_QUERY,
    INPUT_STATE_QUERY, WINDOW_TITLE_SET, WINDOW_LOWER and
    WINDOW_CURSOR_QUERY at all -- and it needs a real X11 connection, which
    XWayland still carries even in an otherwise-native-Wayland session. On a
    session with no X11 connection whatsoever (pure Wayland, no XWayland),
    installing python-xlib would not help, so the hint must stay silent
    there rather than recommending a package that cannot close the gap.
    """

    def _x11(self, **overrides):
        base = linux_detect({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"})
        self.assertIs(base.session_type, SessionType.X11)
        return dataclasses.replace(base, **{"has_xlib": False, **overrides})

    def _xwayland(self, **overrides):
        base = linux_detect({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"})
        self.assertIs(base.session_type, SessionType.XWAYLAND)
        return dataclasses.replace(base, **{"has_xlib": False, **overrides})

    def _pure_wayland(self, **overrides):
        base = linux_detect(
            {"WAYLAND_DISPLAY": "wayland-0", "SWAYSOCK": "/run/sway.sock"}
        )
        self.assertIs(base.session_type, SessionType.WAYLAND)
        return dataclasses.replace(base, **{"has_xlib": False, **overrides})

    def test_fires_on_x11_without_xlib(self):
        found = [h.component for h in hints_for(self._x11())]
        self.assertIn("tier-6 queries", found)

    def test_fires_on_xwayland_without_xlib(self):
        found = [h.component for h in hints_for(self._xwayland())]
        self.assertIn("tier-6 queries", found)

    def test_silent_once_xlib_is_present(self):
        found = [h.component for h in hints_for(self._xwayland(has_xlib=True))]
        self.assertNotIn("tier-6 queries", found)

    def test_silent_on_pure_wayland_regardless_of_xlib(self):
        # No X11 connection exists here at all, so python-xlib would not
        # help -- these five stay NO_PATH no matter what gets installed.
        found = [h.component for h in hints_for(self._pure_wayland())]
        self.assertNotIn("tier-6 queries", found)

    def test_recommends_pip_not_a_distro_package(self):
        hint = next(
            h for h in hints_for(self._x11()) if h.component == "tier-6 queries"
        )
        self.assertEqual(hint.command, "pip install 'pyguitest[x11]'")


class TestAdviceIsReadable(unittest.TestCase):
    """advice() has to survive being read in an 80-column terminal.

    Each hint used to be emitted as one unbroken line, and the longest of
    them runs to several hundred characters -- a wall of text wherever it
    is read, and `doctor` output is routinely pasted into bug reports.
    """

    def _every_line(self, **overrides):
        base = {
            "has_atspi": False,
            "capture_tools": (),
            "input_tools": (),
            "image_tools": (),
            "uinput_writable": False,
        }
        return advice(
            environment(**{**base, **overrides}), distro="fedora"
        ).splitlines()

    # Lines that are a command to copy, not prose. These are exempt from the
    # width rule on purpose: the udev rule below is a single shell statement
    # that has to survive being pasted, and breaking it to fit a terminal
    # would produce something that does not run.
    _COPYABLE = ("echo ", "sudo ", "ls ", "| ", "pip ")

    def test_no_prose_line_overruns_a_terminal(self):
        for line in self._every_line():
            stripped = line.strip()
            if stripped.startswith(self._COPYABLE) or stripped.endswith("\\"):
                continue
            with self.subTest(line=line):
                self.assertLessEqual(len(line), 80)

    def test_a_long_hint_really_is_wrapped_rather_than_truncated(self):
        # Wrapping must not lose text: the tail of the longest hint has to
        # still be there, on some later line.
        text = advice(
            dataclasses.replace(
                environment(), has_xlib=False, session_type=SessionType.XWAYLAND
            ),
            distro="fedora",
        )
        self.assertIn("tier-6 queries", text)
        self.assertIn("themed desktop", text)

    def test_commands_are_never_split_across_lines(self):
        # A command the reader is meant to copy has to survive on one line,
        # which is why _wrap leaves long words and hyphens alone.
        lines = self._every_line()
        self.assertTrue(
            any(line.strip() == "sudo dnf install ImageMagick" for line in lines),
            f"the install command was reflowed apart: {lines}",
        )


class TestEveryHintNamesSomething(unittest.TestCase):
    """No hint may say only "ask your distribution".

    On an unrecognised distribution there is no package name to give, but
    there is always a tool or project name to go looking for -- and naming
    nothing was the least actionable thing this could print.
    """

    def test_no_hint_is_nameless_on_an_unrecognised_distribution(self):
        env = environment(
            has_atspi=False,
            capture_tools=(),
            input_tools=(),
            image_tools=(),
            uinput_writable=False,
        )
        for hint in hints_for(env, distro="plan9"):
            with self.subTest(component=hint.component):
                if not hint.installable:
                    continue  # nothing exists to install; says so itself
                # Either half satisfies this: a runnable command is already
                # the most actionable form, and the 'input' group hint has
                # one (usermod) while naming no package at all.
                self.assertTrue(
                    hint.command or hint.packages,
                    f"{hint.component!r} names no tool and has no command",
                )


class TestTheWindowsReleaseLine(unittest.TestCase):
    """detect_distro() off Linux: an OS description, never a package family.

    The value is deliberately not a `_PACKAGES` key. On Windows there is no
    distribution to install from, and under Cygwin and MSYS2 the os-release
    that *does* exist describes the emulation layer, which is how a Cygwin
    Python came to be offered `sudo apt install python3-gi` for a machine that
    has never had apt.
    """

    def _windows(self, build, edition, platform="win32"):
        from pyguitest import hints, session

        with mock.patch.object(session, "_windows_version", lambda: (build, edition)):
            return hints.detect_distro(platform=platform)

    def test_the_edition_and_the_build_are_both_named(self):
        self.assertEqual(
            self._windows(19045, "Windows 10 Pro"), "Windows 10 Pro (build 19045)"
        )

    def test_build_22000_and_up_is_windows_11_whatever_the_registry_says(self):
        # The documented quirk: ProductName still reads "Windows 10 Pro" on a
        # Windows 11 machine, so the build is what settles the version line.
        self.assertEqual(
            self._windows(22631, "Windows 10 Pro"), "Windows 11 Pro (build 22631)"
        )

    def test_an_edition_that_already_says_11_is_left_alone(self):
        self.assertEqual(
            self._windows(22631, "Windows 11 Pro"), "Windows 11 Pro (build 22631)"
        )

    def test_another_windows_product_keeps_its_own_name(self):
        # A server build is not Windows 11 and must not be renamed into it.
        self.assertEqual(
            self._windows(20348, "Windows Server 2022"),
            "Windows Server 2022 (build 20348)",
        )

    def test_an_unreadable_registry_still_names_the_platform(self):
        # None here reads as "unrecognised distribution", which sends a reader
        # looking for a package manager that machine does not have.
        self.assertEqual(self._windows(0, ""), "Windows")

    def test_a_registry_value_without_the_prefix_is_still_recognisable(self):
        self.assertEqual(self._windows(22631, "Pro"), "Windows Pro (build 22631)")

    def test_cygwin_and_msys_are_not_linux_distributions(self):
        for platform in ("cygwin", "msys"):
            with self.subTest(platform=platform):
                self.assertTrue(self._windows(22631, "Windows 10", platform))

    def test_none_of_the_answers_is_a_family_with_packages_behind_it(self):
        from pyguitest import hints

        for answer in (
            "Windows",
            "Windows 11 Pro (build 22631)",
            "Windows Server 2022 (build 20348)",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(hints._PACKAGES.get(answer, {}), {})

    def test_a_supplied_os_release_still_wins_over_the_platform(self):
        # doctor's host-image read: the machine doing the reading has nothing
        # to do with the file being parsed.
        self.assertEqual(detect_distro("ID=fedora", platform="win32"), "fedora")
        self.assertEqual(detect_distro("ID=fedora", platform="cygwin"), "fedora")


class TestWindowsHints(unittest.TestCase):
    """The Windows rows, one per situation that can honestly be detected.

    The fifth situation the design document lists -- a UAC prompt holding the
    secure desktop -- has no test because it has no hint: nothing in this
    package can see that desktop, and a hint that fired on anything else would
    be a false alarm. docs/troubleshooting.md carries it instead.
    """

    def _components(self, **overrides):
        return [h.component for h in hints_for(windows_environment(**overrides))]

    def test_no_comtypes_asks_for_the_extra(self):
        found = list(hints_for(windows_environment(has_comtypes=False)))
        self.assertEqual(found[0].component, "UI Automation")
        self.assertEqual(found[0].command, "pip install 'pyguitest[windows]'")

    def test_a_session_that_has_comtypes_says_nothing_about_elements(self):
        self.assertNotIn("UI Automation", self._components())

    def test_a_session_with_no_desktop_is_told_nothing_can_be_installed(self):
        hint = next(
            h
            for h in hints_for(windows_environment(is_interactive_desktop=False))
            if h.component == "an interactive desktop"
        )
        self.assertFalse(hint.installable)
        self.assertIsNone(hint.command)
        self.assertIn("logged-in session", hint.why)

    def test_an_elevated_target_is_named_only_where_this_process_is_not(self):
        self.assertIn(
            "input to an elevated window",
            self._components(foreground_is_elevated=True, is_elevated=False),
        )
        # Elevated itself, so UIPI has nothing to drop: the same window is
        # reachable and the hint would be wrong.
        self.assertNotIn(
            "input to an elevated window",
            self._components(foreground_is_elevated=True, is_elevated=True),
        )

    def test_a_target_that_cannot_be_asked_is_not_an_alarm(self):
        # None is "cannot tell" -- a protected process refusing the query --
        # which is not the same finding as an elevated one.
        self.assertNotIn(
            "input to an elevated window",
            self._components(foreground_is_elevated=None),
        )

    def test_image_magick_is_offered_because_pip_cannot_supply_it(self):
        hint = next(iter(hints_for(windows_environment(image_tools=()))))
        self.assertEqual(hint.component, "ImageMagick")
        self.assertIn("winget", hint.command)

    def test_a_build_below_the_capture_floor_names_the_floor(self):
        hint = next(
            h
            for h in hints_for(windows_environment(windows_build=10240))
            if h.component == "Windows.Graphics.Capture"
        )
        self.assertIn("17134", hint.why)
        self.assertFalse(hint.installable)

    def test_an_unreadable_build_is_not_reported_as_an_old_one(self):
        # windows_build is 0 when it could not be read at all, and a hint
        # saying "your build is 0" would be wrong twice over.
        self.assertNotIn("Windows.Graphics.Capture", self._components(windows_build=0))

    def test_a_session_with_nothing_missing_is_told_so(self):
        self.assertEqual(list(hints_for(windows_environment())), [])
        self.assertIn("Nothing missing", advice(windows_environment()))

    def test_the_family_is_never_looked_up_for_a_windows_session(self):
        # The rows are chosen before detect_distro() is called at all, so a
        # Windows report cannot depend on a file that machine does not have.
        from pyguitest import hints as hints_module

        def explode(*_args, **_kwargs):
            raise AssertionError("detect_distro() was called for a Windows session")

        with mock.patch.object(hints_module, "detect_distro", explode):
            found = list(hints_for(windows_environment(has_comtypes=False)))
        self.assertEqual(found[0].component, "UI Automation")


# The component names the Linux rows produce, which is what advice() matches
# on to decide which Linux-only appendixes to append. Named here as well as
# gathered from live environments, so that renaming one fails a test rather
# than quietly making the disjointness check below vacuous.
LINUX_COMPONENTS = frozenset(
    {
        "AT-SPI",
        "the GTK accessibility bridge",
        "tier-6 queries",
        "window control extension",
        "screenshots",
        "template matching",
        "the clipboard",
        "input injection",
        "membership of the 'input' group",
    }
)


class TestHintsNeverBorrowALinuxComponentName(unittest.TestCase):
    """advice() appends Linux-only advice by matching on component names.

    The udev walkthrough hangs off "membership of the 'input' group" and the
    extra line off "AT-SPI". One Windows hint reusing either name would print
    a page about /dev/uinput underneath a hint about a build number, which is
    a one-line mistake with an embarrassing symptom -- so the two sets are
    held apart by tests rather than by a comment asking nicely.
    """

    def _linux_environments(self):
        """One environment per shape that produces Linux components.

        Several rather than one, because almost every row is conditional: the
        tier-6 row needs a session with an X connection and no python-xlib,
        the KWin row needs AT-SPI present with the toolkit setting off, and so
        on. A single environment would only prove the point for itself.

        Nothing here pins the machine, and nothing needs to: `environment()` is
        a bare one already (`_ABSENT`), which is what lets the guard below hand
        these environments a host that has everything and still expect the same
        components out of them. AT-SPI is set here because a row needs *some*
        environment that has it -- that this one does is the point of it -- and
        not because a runner might supply it.
        """
        with_atspi = {"has_atspi": True, "has_pygobject": True, "has_dogtail": True}
        return [
            environment(),
            dataclasses.replace(
                environment(), session_type=SessionType.X11, has_xlib=False
            ),
            dataclasses.replace(
                environment(),
                session_type=SessionType.XWAYLAND,
                has_xlib=False,
            ),
            dataclasses.replace(environment(**with_atspi), compositor=Compositor.KWIN),
            dataclasses.replace(environment(), compositor=Compositor.MUTTER),
        ]

    def _linux_components(self):
        produced = set()
        for env in self._linux_environments():
            produced |= {
                h.component
                for h in hints_for(
                    env,
                    distro="fedora",
                    capabilities=CapabilitySet(),
                    toolkit_accessibility=False,
                )
            }
        return produced

    def _windows_components(self):
        return {
            h.component
            for h in hints_for(
                windows_environment(
                    has_comtypes=False,
                    is_interactive_desktop=False,
                    foreground_is_elevated=True,
                    image_tools=(),
                    windows_build=10240,
                )
            )
        }

    def test_every_linux_component_is_still_produced_somewhere(self):
        # A rename would leave the check below comparing against a name nothing
        # emits, which passes for the wrong reason.
        self.assertEqual(self._linux_components(), LINUX_COMPONENTS)

    def test_no_machine_can_drop_a_component(self):
        """The same nine names on the macOS runner, run from anywhere.

        PR #41, one job red and the other two green: `pbcopy` and `pbpaste` ship
        with macOS, so on that runner `detect()` found clipboard tools where the
        Windows and Linux runners find none, `can_use_clipboard` answered True,
        and the row producing "the clipboard" never fired. Neither runner that
        lacks a pbcopy could have seen it, and no run of this suite on either
        one ever will -- unless it says so, which is what this does: every probe
        `detect()` makes answers "yes" inside the block, so a component that
        comes from a bare machine goes missing here, on any host.
        """
        with a_machine_that_has_everything():
            produced = self._linux_components()
        self.assertEqual(produced, set(LINUX_COMPONENTS))

    def test_the_windows_names_are_disjoint_from_the_linux_ones(self):
        windows = self._windows_components()
        # Every Windows row has to fire for this to mean anything.
        self.assertEqual(len(windows), 5)
        self.assertEqual(windows & self._linux_components(), set())

    def test_the_linux_appendixes_stay_out_of_a_windows_report(self):
        text = advice(
            windows_environment(
                has_comtypes=False,
                is_interactive_desktop=False,
                foreground_is_elevated=True,
                image_tools=(),
                windows_build=10240,
            )
        )
        for linux_only in (
            "/dev/uinput",
            "udev",
            "pyguitest[atspi]",
            "ydotool",
            "gnome-screenshot",
            "dnf install",
        ):
            with self.subTest(linux_only=linux_only):
                self.assertNotIn(linux_only, text)

    def test_no_windows_component_reaches_a_linux_session(self):
        windows = self._windows_components()
        for env in self._linux_environments():
            for hint in hints_for(env, distro="fedora"):
                with self.subTest(session=env.session_type, component=hint.component):
                    self.assertNotIn(hint.component, windows)


class TestWindowsAdviceFitsATerminal(unittest.TestCase):
    """The same width rule as the Linux rows, which is easy to lose here.

    The Windows prose is longer per row than most of the Linux rows are -- a
    build floor and a UIPI explanation both take saying -- so the wrapping has
    to hold for it too: `doctor` output is routinely pasted into bug reports.
    """

    _GAPS = {
        "has_comtypes": False,
        "is_interactive_desktop": False,
        "foreground_is_elevated": True,
        "image_tools": (),
        "windows_build": 10240,
    }

    def test_no_prose_line_overruns_a_terminal(self):
        for line in advice(windows_environment(**self._GAPS)).splitlines():
            if line.strip().startswith(("pip ", "winget ")):
                continue
            with self.subTest(line=line):
                self.assertLessEqual(len(line), 80)

    def test_the_winget_command_survives_on_one_line(self):
        lines = advice(windows_environment(image_tools=())).splitlines()
        want = "winget install ImageMagick.ImageMagick"
        self.assertTrue(
            any(line.strip() == want for line in lines),
            f"the install command was reflowed apart: {lines}",
        )


if __name__ == "__main__":
    unittest.main()
