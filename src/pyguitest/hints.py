"""Tell the user what to install to unlock more capabilities.

Most of what this package can do depends on pieces pip cannot supply: the
GNOME Python stack, which does not build from source cleanly, and the desktop's
own screenshot and input tools. An end user should not have to work out which
package provides which, so this maps the gaps onto commands they can paste.

Package names differ per distribution, so the family is detected from
/etc/os-release. An unrecognized distribution still gets the generic advice --
the component names, without a command.

Windows is a different shape, and gets its own rows rather than a share of
these: it has no distribution, so there is no package name to look up, and its
gaps are mostly things no package can fix -- a session that is not attached to
an interactive desktop, a window running at higher integrity than the process
driving it. `hints_for` branches on the session type before any Linux row is
reached, and no Windows row reuses a Linux component name, which is what keeps
`advice()`'s Linux-only appendixes -- the udev walkthrough and the atspi extra
line -- out of a Windows report. Both halves of that are tested.

macOS is the third shape, and the closest to Windows: no distribution to look
up either, and its gaps are mostly TCC permissions, which no package can grant
and no command can fix. It gets its own rows under the same rule about
component names, and `hints_for` dispatches to it the same way -- see
`_darwin_hints`, which also names the mistakes that rule prevents.
"""

from __future__ import annotations

import os
import pathlib
import sys
import textwrap
from collections.abc import Callable, Iterable, Iterator

from .capabilities import Capability, CapabilitySet
from .session import (
    _DARWIN,
    _INTERFACE_SCHEMA,
    _TOOLKIT_ACCESSIBILITY_KEY,
    _WGC_MIN_BUILD,
    Environment,
    _darwin_version,
    _platform,
)

__all__ = ["Hint", "detect_distro", "hints_for", "advice"]

# Package names per distribution family, keyed by the component we need.
_PACKAGES = {
    "fedora": {
        "install": "sudo dnf install",
        "atspi": "python3-gobject python3-pyatspi at-spi2-core gtk3",
        "capture": "gnome-screenshot",
        "input": "ydotool python3-evdev",
        "imagemagick": "ImageMagick",
    },
    "debian": {
        "install": "sudo apt install",
        "atspi": "python3-gi python3-pyatspi gir1.2-atspi-2.0 gir1.2-gtk-3.0",
        "capture": "gnome-screenshot",
        "input": "ydotool python3-evdev",
        "imagemagick": "imagemagick",
    },
    "arch": {
        "install": "sudo pacman -S",
        "atspi": "python-gobject python-atspi at-spi2-core gtk3",
        "capture": "grim",
        "input": "ydotool python-evdev",
        "imagemagick": "imagemagick",
    },
    # Names verified against the live KaOS box's own pacman catalogue, not
    # inherited from Arch -- which would have been wrong on the first
    # package name. KaOS uses python3- prefixes (`python3-gobject3`),
    # packages no pyatspi at all (0.17.0 does not need it), and ships
    # neither `grim` nor `wtype`; capture is KDE's `spectacle`, which this
    # library already supports. Input is deliberately empty: nothing here
    # packages ydotool or evdev, so `command()` returns None and the doctor
    # names the upstream projects instead of a command that cannot work.
    "kaos": {
        "install": "sudo pacman -S",
        "atspi": "python3-gobject3 at-spi2-core gtk3",
        "capture": "spectacle",
        "input": "",
        "imagemagick": "imagemagick",
    },
    "suse": {
        "install": "sudo zypper install",
        "atspi": "python3-gobject python3-atspi at-spi2-core typelib-1_0-Gtk-3_0",
        "capture": "gnome-screenshot",
        "input": "ydotool python3-evdev",
        "imagemagick": "ImageMagick",
    },
    # Names verified against a live FreeBSD 15 pkg catalogue, not guessed.
    # The `py312-` prefix is not decoration: FreeBSD ports build Python
    # modules per interpreter version and only for the ports tree's default
    # flavor, so this tracks that default and will need moving when it
    # does. Someone running a non-default python3 -- GhostBSD 26.1 ships
    # 3.11 against a 3.12 ports default -- installs a module their
    # interpreter cannot import, which is why `doctor` reports what it can
    # actually load rather than what is installed.
    "freebsd": {
        "install": "sudo pkg install",
        "atspi": "py312-pygobject py312-atspi at-spi2-core gtk3",
        "capture": "gnome-screenshot",
        "input": "ydotool py312-evdev",
        "imagemagick": "ImageMagick7",
    },
}

# The screenshot tool that actually works on a given compositor, which the
# per-distro `capture` entry above cannot express: it is one name per
# distribution, but the right answer is per *desktop*. Recommending
# gnome-screenshot on KDE or sway installs a tool that captures nothing
# there -- it reads the X root window (see tools.py's x_root_only), so it
# is wrong for the same reason grim was already special-cased here.
_CAPTURE_TOOL_BY_COMPOSITOR = {
    "wlroots": "grim",
    "kwin": "spectacle",
}

_WINDOWS_PLATFORMS = frozenset({"win32", "cygwin", "msys"})
"""`sys.platform` values that mean a Windows machine underneath.

Cygwin and MSYS2 are in here beside `win32` for one reason: they carry an
/etc/os-release, so without this a Cygwin Python is bucketed as a Linux
distribution and offered `sudo apt install python3-gi` -- a command that
cannot work on that machine. Their report names the Windows build instead,
and `_PACKAGES` is never consulted for them.
"""

_DEFAULT_CAPTURE_TOOL = "gnome-screenshot"
"""Named when neither the compositor nor the distribution settles it.

Only reached on an unrecognized distribution, where there is no package
name to give -- so this is the tool to go looking for, not a command to
run. Better than naming nothing at all, which is what a reader of an
unrecognized distro used to get."""

# os-release ID or ID_LIKE values that map onto a family above.
_FAMILIES = {
    "fedora": "fedora",
    "rhel": "fedora",
    "centos": "fedora",
    "debian": "debian",
    "ubuntu": "debian",
    "arch": "arch",
    "manjaro": "arch",
    # KaOS names no parent -- ID=kaos, no ID_LIKE -- so like GhostBSD below
    # it needs its own entry. It gets its own *packages* too rather than
    # borrowing Arch's: it uses python3- prefixes, packages no pyatspi, and
    # ships neither grim nor wtype. See `_PACKAGES["kaos"]`.
    "kaos": "kaos",
    "opensuse": "suse",
    "suse": "suse",
    # The BSDs ship /etc/os-release too. GhostBSD needs its own entry
    # rather than riding ID_LIKE: it sets ID=ghostbsd and no ID_LIKE line
    # at all, so nothing maps it onto FreeBSD by itself.
    "freebsd": "freebsd",
    "ghostbsd": "freebsd",
}


class Hint:
    """One missing piece, and how to install it."""

    __slots__ = ("command", "component", "installable", "packages", "why")

    def __init__(
        self,
        component: str,
        why: str,
        command: str | None,
        installable: bool = True,
        packages: str | None = None,
    ) -> None:
        """Describe a gap, what it costs, and the command that closes it.

        `command` is None either because a package exists but its name for
        this distro isn't known, or because nothing can be installed at all
        (`installable=False`) -- advice() renders those two cases
        differently: the former still points at "your distribution", the
        latter would be telling the user to install something that does not
        exist.

        `packages` names the tool(s) to look for even when `command` is
        None -- which backend needs which tool (grim vs. xdotool vs.
        gnome-screenshot) is decided before the distro's package manager is
        known, so this lets an unrecognized distro still get a concrete
        name instead of a bare "ask your distribution".
        """
        self.component = component
        self.why = why
        self.command = command
        self.installable = installable
        self.packages = packages

    def __repr__(self) -> str:
        """The component this hint is about, which is what identifies it."""
        return f"Hint({self.component!r})"


def _windows_release() -> str:
    """The Windows edition and build, where a distribution family would go.

    `session._windows_version()` is reused rather than re-derived, and so is
    `session._windows_edition_name()`: the registry's `ProductName` still says
    "Windows 10 Pro" on a Windows 11 machine, and what to make of that is a
    decision taken once, there, for the environment probe and for this string
    alike. Doing the comparison here as well is what let the two answers drift
    apart -- see that function.
    """
    from .session import _windows_edition_name, _windows_version

    build, edition = _windows_version()
    edition = _windows_edition_name(build, edition)
    if not edition:
        # The registry could not be read at all. Naming the platform is
        # still more use than None, which a reader takes for "unrecognized
        # distribution" and goes looking for a package manager for.
        edition = "Windows"
    elif not edition.startswith("Windows"):
        edition = f"Windows {edition}"
    return f"{edition} (build {build})" if build else edition


def _macos_release() -> str:
    """The macOS release, where a distribution family would go.

    `session._darwin_version()` rather than a second `platform.mac_ver()`
    call: what the OS reports, and what to make of it, is decided once there
    and this string is one of its readers -- the same reason `_windows_release`
    reuses the edition name rather than re-deriving it.

    There is no edition to add, so unlike the Windows string this is a
    version and nothing else. And like the Windows string it is deliberately
    not a key in `_PACKAGES`: that table holds package names, and there is no
    package manager here. What a Mac installs is the extra.
    """
    version = _darwin_version()
    return f"macOS {version}" if version else "macOS"


def detect_distro(
    os_release: str | None = None, platform: str | None = None
) -> str | None:
    """Return the distribution family, or None if it is not recognized.

    Reads /etc/os-release unless `os_release` supplies its contents, which is
    how the tests drive it.

    `platform` defaults to `sys.platform`, and exists for the three cases
    where that file is not the whole answer. On Windows there is no such file
    and no distribution, so the answer describes the OS instead ("Windows 11
    Pro (build 22631)"); under Cygwin and MSYS2 the file *does* exist, and
    describes the emulation layer rather than the machine, so those get the
    Windows string too instead of a family whose every package name would
    fail to install there; on macOS the answer is the release ("macOS 26.7").
    None of the three is a key in `_PACKAGES`, which is the point of
    returning them -- see `_WINDOWS_PLATFORMS`.

    A caller-supplied `os_release` is never overridden by the platform: that
    form is `doctor` reading a *host image's* os-release, and the machine
    running the read has nothing to do with the file.
    """
    if os_release is None:
        host = platform or _platform()
        if host in _WINDOWS_PLATFORMS:
            return _windows_release()
        if host == _DARWIN:
            return _macos_release()
        path = pathlib.Path("/etc/os-release")
        if not path.exists():
            return None
        os_release = path.read_text(encoding="utf-8", errors="replace")

    # Collected separately and tried in this order regardless of which line
    # comes first in the file: ID is the specific claim, ID_LIKE the
    # fallback family, and a file is not guaranteed to list them in that
    # order even though the common ones do.
    ids: list[str] = []
    likes: list[str] = []
    for line in os_release.splitlines():
        key, _, value = line.partition("=")
        if key == "ID":
            ids.extend(value.strip().strip("\"'").split())
        elif key == "ID_LIKE":
            likes.extend(value.strip().strip("\"'").split())

    for identifier in ids + likes:
        if identifier in _FAMILIES:
            return _FAMILIES[identifier]
    return None


def _windows_hints(environment: Environment) -> Iterator[Hint]:
    """The gaps a Windows session can have, and what closes each one.

    Four of the five situations the Windows design document lists, plus the
    one dependency pip is allowed to supply. The fifth -- a UAC prompt holding
    the secure desktop -- has no branch here on purpose, because nothing in
    this package can see that desktop. A consent prompt switches the *input*
    desktop, so this process stays on WinSta0, every probe on `Environment`
    keeps answering exactly as it did, `windows()` keeps listing the same
    windows, and only input stops arriving; a hint that cannot fire is worth
    less than the paragraph docs/troubleshooting.md carries instead, where a
    reader whose injections are going nowhere will look.

    Every component name here is deliberately unlike every Linux one, because
    `advice()` decides what to append by matching on them: the udev
    walkthrough on "membership of the 'input' group", the extra on "AT-SPI".
    Reusing one would print a page of Linux instructions underneath a Windows
    hint -- so a test holds the two sets apart rather than a comment asking
    nicely.
    """
    if not environment.has_comtypes:
        yield Hint(
            "UI Automation",
            "element automation: buttons, text boxes, dropdowns, and every "
            "query that names a control rather than a window. The Windows "
            "element tree is UI Automation, and this package reaches it "
            "through comtypes, which pip supplies",
            "pip install 'pyguitest[windows]'",
            packages="comtypes",
        )
    if not environment.is_interactive_desktop:
        yield Hint(
            "an interactive desktop",
            "this process is not attached to the interactive window station, "
            "so it can enumerate no window at all and no session running here "
            "can show one. A service, a scheduled task and an ssh session all "
            "land outside it; run the suite from the logged-in session",
            None,
            installable=False,
        )
    if environment.foreground_is_elevated and not environment.is_elevated:
        yield Hint(
            "input to an elevated window",
            "the window in the foreground belongs to a process running at "
            "high integrity and this one does not, and UIPI then drops every "
            "event aimed at it with no error: the call succeeds and the "
            "window never sees the keystroke. Restart the terminal elevated "
            "and run the suite from there",
            None,
            installable=False,
        )
    if not environment.image_tools:
        yield Hint(
            "ImageMagick",
            "locating a control by an image of it, for widgets no "
            "accessibility tree describes. It is one of the few parts of "
            "this package with a Windows answer that pip cannot supply, and "
            "what you get is enough as it comes: this package drives "
            "`magick compare`, which is the command the winget install "
            "provides, as well as the legacy `compare` on an install that "
            "added it",
            "winget install ImageMagick.ImageMagick",
            packages="ImageMagick",
        )
    if 0 < environment.windows_build < _WGC_MIN_BUILD:
        # The build is checked *and* compared, not just compared: 0 is what
        # `windows_build` reports when the version could not be read at all,
        # and a hint saying "your build is 0, upgrade" would be wrong twice.
        yield Hint(
            "Windows.Graphics.Capture",
            f"DirectX-fidelity capture starts at build {_WGC_MIN_BUILD} and "
            f"this machine is build {environment.windows_build}, so it is out "
            "of reach here. GDI capture still works -- that is what "
            "screenshot() uses -- and what is missing is a window that "
            "renders through DirectX",
            None,
            installable=False,
        )


def _darwin_hints(environment: Environment) -> Iterator[Hint]:
    """The gaps a macOS session can have, and what closes each one.

    Most rows are permissions rather than packages, because that is what
    macOS support is missing when it is missing: TCC has no installer. The
    others are the extra itself and one command no package manager on the
    platform supplies. `Hint.command` is already
    `str | None`, so a row that no package can fix says so with the field it
    always had -- `installable=False`, which `advice()` renders as prose
    rather than as something to run.

    No row here reuses a Linux component name, and that is load-bearing
    rather than tidy: `advice()` decides what to append by matching on them.
    "AT-SPI" pulls in the `pyguitest[atspi]` line and "membership of the
    'input' group" the whole /dev/uinput walkthrough, and either would print
    a page of Linux instructions underneath a Mac that has neither AT-SPI nor
    /dev/uinput. A test holds the two sets apart, because a comment asking
    nicely is not a check.

    The resolved path of the interpreter is named wherever a grant is
    missing, for `_darwin_notes`' reason: TCC records consent against a
    *binary*, and a reader who granted it to a different one -- the system
    Python, or a virtualenv that predates an upgrade -- otherwise reads the
    second prompt as "I already did this" and stops.
    """
    python = sys.executable
    if not (
        environment.has_pyobjc_application_services and environment.has_pyobjc_quartz
    ):
        yield Hint(
            "the PyObjC bindings",
            "the in-process half of macOS support. Element queries go "
            "through ApplicationServices and everything else -- input "
            "injection and screen geometry -- through Quartz, "
            "and both distributions arrive with this one extra. "
            "`screencapture` needs neither, so screenshots work before it "
            "is installed",
            "pip install 'pyguitest[macos]'",
            packages="pyobjc-framework-ApplicationServices, pyobjc-framework-Quartz",
        )
    if not environment.has_ax:
        yield Hint(
            "Accessibility",
            "the element tree: finding a control by role and name, reading "
            "its text, and element_at(). Denied, these calls return an "
            f"empty tree instead of raising, so grant it to {python} under "
            "System Settings > Privacy & Security > Accessibility. "
            "`tccutil reset Accessibility` withdraws an earlier answer, "
            "which is the only way back if the prompt was dismissed",
            None,
            installable=False,
        )
    if not environment.has_screen_recording:
        yield Hint(
            "Screen Recording",
            "screencapture, which is the whole capture path on a Mac and "
            "ships with the OS -- there is nothing here to install. Denied, "
            "it still exits 0 and writes a uniformly black image, so the "
            "failure looks like a test that ran and found nothing. Grant "
            f"it to {python} under System Settings > Privacy & Security > "
            "Screen Recording",
            None,
            installable=False,
        )
    if not environment.has_post_event:
        yield Hint(
            "PostEvent",
            "injected input. System Settings files this under the "
            "Accessibility pane, but it is a separate service: a Mac can "
            "hold Accessibility and still drop every posted event, with no "
            "error anywhere. Grant it under Privacy & Security > "
            "Accessibility, remembering that TCC records the answer against "
            "the app that launched this process -- Terminal, or an IDE -- or "
            "against the signed interpreter it runs, so the row to allow may "
            f"be named for either, and {python} is only this process's own "
            "path. Naming the backend asks for it; it does not raise a dialog",
            None,
            installable=False,
        )
    if not environment.has_listen_event:
        yield Hint(
            "Input Monitoring",
            "reading the user's own input (`kTCCServiceListenEvent`), which is "
            "the grant an event tap needs and nothing this package asks for "
            "yet -- no member of it reacts to input, so this row names the "
            "grant rather than closing a gap. It is the read-side twin of "
            "PostEvent, and System Settings keeps it in its own pane, Privacy "
            "& Security > Input Monitoring; whether a tap is gated on it or on "
            "Accessibility is the one TCC question ADR 004 leaves to the first "
            "machine that tries it",
            None,
            installable=False,
        )
    if not environment.image_tools:
        yield Hint(
            "ImageMagick",
            "locating a control by an image of it, for widgets no "
            "accessibility tree describes. The tool called here is "
            "`compare` -- or `magick compare`, which is what a build "
            "providing only ImageMagick 7's entry point answers to -- macOS "
            "ships no equivalent, and there is no system package manager to "
            "name either, so this is the one row on a Mac that is a command "
            "rather than a permission",
            "brew install imagemagick",
            packages="ImageMagick",
        )


def hints_for(
    environment: Environment,
    distro: str | None = None,
    capabilities: CapabilitySet | None = None,
    toolkit_accessibility: bool | None = None,
    extension_state: str | None = None,
    a11y_bus: bool | None = None,
) -> Iterator[Hint]:
    """Yield a Hint for each capability the environment is missing.

    `capabilities` is the set a live `connect()` actually assembled, which is
    the only way to know whether the pyguitest-window-control GNOME Shell
    extension is installed and enabled: that requires a real D-Bus call, and
    Environment/detect() deliberately makes none, so this is the one hint
    below that reasons from the connection already made rather than from
    `environment` alone. Passing None just skips that one hint.

    `toolkit_accessibility` is `toolkit_accessibility()`'s answer, passed in for the
    same reason and one more. Calling it here would make this function do
    I/O -- and not innocent I/O: reading a GSetting goes through dconf,
    which opens a session-bus connection that GLib then caches for the
    process. In a test run that cached connection outlives the swap
    tests/test_portal_dbusmock.py makes to DBUS_SESSION_BUS_ADDRESS, so
    those tests negotiate against the *real* portal instead of their
    private fake one -- which raises real consent dialogs on the
    developer's desktop and fails only when the whole suite runs in order.
    Keeping this function pure is what makes that impossible rather than
    merely unlikely. None means "not asked", and no hint fires for it.

    A Windows session is answered by `_windows_hints` instead, chosen before
    `distro` or this machine is read at all: Windows has no distribution to
    look up, and every row below is keyed on a Linux mechanism, a Linux
    compositor or a distribution package name. Dispatching from here keeps
    that a caller's non-question. A macOS session is answered the same way by
    `_darwin_hints`, and for a third reason: four of its rows are TCC
    permissions, which no distribution has a package name for.

    `extension_state` is `gnome_extension_state()`'s answer, passed in for the
    same purity reason as the two above -- probing it runs a subprocess. It
    only refines the window-control-extension hint (installed-but-inactive
    needs a relogin, not a reinstall); None leaves that hint's wording as it
    was.

    `a11y_bus` is `backends.atspi.a11y_bus_probe()`'s answer, which runs a
    subprocess too. False is a bus that refused the connection, which leaves
    AT-SPI installed and every element query unsupported. None means "not
    asked", and no hint fires for it.
    """
    from .session import SessionType

    if environment.session_type is SessionType.WIN32:
        return _windows_hints(environment)
    if environment.session_type is SessionType.DARWIN:
        return _darwin_hints(environment)
    return _linux_hints(
        environment,
        distro,
        capabilities,
        toolkit_accessibility,
        extension_state,
        a11y_bus,
    )


def _window_control_hint(extension_state: str | None) -> Hint:
    """The window-control-extension hint, worded for what `extension_state` says.

    The fired-ness is decided by the caller (WINDOW_PLACEMENT missing on
    Mutter); this only picks the remedy. `"inactive"` and `"error"` mean the
    extension is already there, so the advice is "log out" or "read the log",
    not "install it". Any other value -- including None, the honest "could
    not ask" answer and the genuinely-absent case -- keeps the plain
    install-by-hand wording.
    """
    if extension_state == "inactive":
        # Installed, usually enabled, but not loaded in this session.
        # Re-running `gnome-extensions enable` does nothing on GNOME 45+
        # (ReloadExtension is deprecated, Eval is locked), so the old
        # "install it by hand" advice sends someone reinstalling what is
        # already there. The remedy is a fresh login -- and until then clicks
        # land while every keyboard-focus-dependent control silently fails,
        # which reads as broken input, not a missing extension.
        return Hint(
            "window control extension (installed but not loaded)",
            "the pyguitest-window-control GNOME Shell extension is "
            "installed but not active in this session -- GNOME loads "
            "extensions only at login, and `gnome-extensions enable` does "
            "not activate one in a running session (GNOME 45+ removed the "
            "runtime reload). Log out and back in (on X11, restart the "
            "shell: Alt+F2, r), then confirm with `gnome-extensions info "
            "pyguitest-window-control@pyguitest.local` -- it should read "
            "State: ACTIVE. Until it does, clicks still work but anything "
            "needing keyboard focus silently fails",
            None,
            installable=False,
        )
    if extension_state == "error":
        return Hint(
            "window control extension (failed to load)",
            "the pyguitest-window-control GNOME Shell extension is "
            "installed but GNOME Shell could not load it (State: ERROR). "
            "Its log says why: `journalctl --user -b /usr/bin/gnome-shell`, "
            "or Looking Glass (Alt+F2, then lg)",
            None,
            installable=False,
        )
    return Hint(
        "window control extension",
        "moving, resizing, minimizing or hit-testing a window, and "
        "mapping one to its pid -- Mutter implements no foreign-toplevel "
        "protocol, so only the pyguitest-window-control GNOME Shell "
        "extension can reach this. Install it by hand: "
        "see gnome-shell-extension/README.md, then "
        "`gnome-extensions enable pyguitest-window-control@pyguitest.local`",
        None,
        installable=False,
    )


def _atspi_hints(
    environment: Environment,
    command: Callable[[str], str | None],
    toolkit_accessibility: bool | None,
    a11y_bus: bool | None,
) -> Iterator[Hint]:
    """The one row about AT-SPI: missing, unreachable, or off for GTK on KDE."""
    from .session import Compositor

    if not environment.can_use_atspi:
        yield Hint(
            "AT-SPI",
            "element automation: buttons, text boxes, dropdowns. The only "
            "backend that works on GNOME",
            command("atspi"),
            # Upstream project names rather than package names: on an
            # unrecognized distribution these are what to search that
            # distribution's own repository for.
            packages="PyGObject, pyatspi, at-spi2-core",
        )
    elif a11y_bus is False:
        # Installed, and no use. Before this row `doctor` listed at-spi among
        # the mechanisms and named nothing missing, on a session where
        # connect() had dropped the backend. Measured on GNOME: the bus's
        # socket file was gone while its launcher went on handing out the
        # address. A fresh login rather than a restarted launcher, because
        # what is already running stays attached to the old bus.
        yield Hint(
            "the accessibility bus",
            "AT-SPI is installed, but its bus refuses connections, so no "
            "element can be found in this session. Log out and back in to "
            "start a new one; the `a11y bus` line of `pyguitest debug` has "
            "the details",
            None,
            installable=False,
        )
    elif environment.compositor is Compositor.KWIN and toolkit_accessibility is False:
        # Scoped to KWin on purpose, and narrowly. The setting being off is
        # NOT evidence of a problem by itself: measured 2026-09-01, a GNOME
        # Shell session had `toolkit-accessibility` false while AT-SPI
        # worked perfectly -- every element query in that day's validation
        # runs succeeded. On KDE, the same setting being off made elements
        # invisible until it was turned on. The mechanism is not confirmed
        # (plausibly GNOME's session registers GTK applications with the
        # accessibility bus regardless), so this fires only where the failure was
        # actually observed rather than wherever the value looks wrong.
        # `debug` reports the raw value on every desktop, which is where a
        # wlroots user would see it if it turns out to matter there too.
        #
        # `is False` rather than `not ...`: the probe returns None when the
        # question cannot be asked at all, and that is not a fault.
        yield Hint(
            "the GTK accessibility bridge",
            "AT-SPI is installed and reachable, but on KDE a GTK "
            "application publishes nothing to it while "
            "toolkit-accessibility is off -- element queries come back "
            "empty, exactly as though the application had no widgets, and "
            "nothing else reports a problem",
            f"gsettings set {_INTERFACE_SCHEMA} {_TOOLKIT_ACCESSIBILITY_KEY} true",
        )


def _linux_hints(
    environment: Environment,
    distro: str | None = None,
    capabilities: CapabilitySet | None = None,
    toolkit_accessibility: bool | None = None,
    extension_state: str | None = None,
    a11y_bus: bool | None = None,
) -> Iterator[Hint]:
    """Every hint that is about Linux, which is every one there used to be.

    Split out of `hints_for` when Windows arrived, for two reasons: neither
    platform's rows are then read through the other's, and nothing here has
    to consider Windows at all -- a Windows session never reaches it.
    """
    from .session import Compositor, SessionType

    family = _PACKAGES.get(distro or detect_distro() or "", {})
    installer = family.get("install")

    def command(component: str) -> str | None:
        """The install command for a component, or None if this family has none."""
        packages = family.get(component)
        return f"{installer} {packages}" if installer and packages else None

    yield from _atspi_hints(environment, command, toolkit_accessibility, a11y_bus)
    # X11Backend is the only backend that serves any of tier 6 -- it needs a
    # real X11 connection, which XWayland still carries even though the
    # session is otherwise native Wayland. On a session with no X11
    # connection at all (pure Wayland, no XWayland), these five stay
    # NO_PATH regardless of what gets installed, so there is nothing to
    # hint there.
    if (
        environment.session_type in (SessionType.X11, SessionType.XWAYLAND)
        and not environment.has_xlib
    ):
        yield Hint(
            "tier-6 queries",
            "reading the global pointer position or keyboard/button state, "
            "rewriting another window's title, lowering a window, and "
            "querying a window's cursor -- impossible for an ordinary "
            "Wayland client on any compositor, but this session carries a "
            "real X11 connection (XWayland included), where X11Backend "
            "serves them. Pure pip, no distro package needed. (The cursor "
            "query is the weak one: it compares against the classic X "
            "cursor font, so it reads False on a themed desktop)",
            "pip install 'pyguitest[x11]'",
        )
    # WINDOW_PLACEMENT is a reliable stand-in for "the extension joined the
    # composite": AT-SPI never provides it (Mutter exposes no
    # foreign-toplevel protocol AT-SPI could read placement from), so on
    # Mutter it comes from nowhere else.
    if (
        environment.compositor is Compositor.MUTTER
        and capabilities is not None
        and Capability.WINDOW_PLACEMENT not in capabilities
    ):
        yield _window_control_hint(extension_state)
    # Capture has three routes and the advice differs sharply between them.
    # can_capture, not capture_tools: python-xlib on a real X session and
    # the Screenshot portal both capture with no tool installed, and
    # telling someone who already has either to install gnome-screenshot
    # is advice they do not need.
    captures_natively = (
        environment.has_xlib and environment.session_type is SessionType.X11
    ) or environment.compositor is Compositor.COSMIC
    if not environment.can_capture:
        # The compositor decides before the distribution does: grim on
        # wlroots and spectacle on KWin are the tools that actually capture
        # there, and the per-distro `capture` name is only right for a
        # desktop with no native tool of its own.
        capture_package: str | None = (
            _CAPTURE_TOOL_BY_COMPOSITOR.get(environment.compositor.value)
            or family.get("capture")
            or _DEFAULT_CAPTURE_TOOL
        )
        capture_command = (
            f"{installer} {capture_package}" if installer and capture_package else None
        )
        yield Hint(
            "screenshots", "screen capture", capture_command, packages=capture_package
        )
    elif not environment.capture_tools and not captures_natively:
        # Only the portal can capture here, and automatic composition never
        # reaches it -- it is opt-in because its first use prompts. Without
        # this, `doctor` is silent on a session where a plain connect()
        # cannot screenshot at all, because can_capture is satisfied by a
        # backend the caller has to ask for by name.
        #
        # Installing a tool is deliberately not offered: on this session
        # no screenshot tool can work. The root-reading ones need a real X
        # server, and gnome-screenshot has not been able to reach GNOME
        # Shell's own screenshot interface since GNOME 42.
        yield Hint(
            "screenshots",
            "screen capture: no screenshot tool can work on this session, "
            'but the Screenshot portal can -- connect(backend="portalcapture"). '
            "It prompts for consent once, then the desktop remembers it",
            None,
            installable=False,
        )
    if not environment.image_tools:
        yield Hint(
            "template matching",
            "locating a control by an image of it, for widgets AT-SPI cannot see",
            command("imagemagick"),
            packages="ImageMagick",
        )
    # The clipboard is the one gap where installing something is not
    # always the answer. wl-clipboard needs wlr-data-control, which Mutter
    # does not implement, and the X11 tools cannot see a native Wayland
    # client -- so on GNOME `clipboard_tools` is empty and stays empty, and
    # the only route is the Clipboard portal, which is a connect() argument
    # rather than a package. Nothing consulted can_use_clipboard before
    # this, so `doctor` was silent on a session with no clipboard at all.
    if not environment.can_use_clipboard:
        if environment.compositor is Compositor.MUTTER:
            yield Hint(
                "the clipboard",
                "reading and writing the clipboard: no tool can serve it on "
                "GNOME, but the Clipboard portal can -- "
                'connect(backend="portal", backend_options={"clipboard": '
                "True}). It prompts for consent once, and serves the "
                "selection only while the Session lives, where wl-copy and "
                "xclip leave a daemon behind that outlives them",
                None,
                installable=False,
            )
        else:
            # Same shape as the capture and input hints above: the session
            # decides, not the distribution. Both packages carry the same
            # name on every family in _PACKAGES, so neither needs an entry
            # there -- unlike `atspi`, whose name differs on all four.
            clipboard_package = (
                "xclip"
                if environment.session_type is SessionType.X11
                else "wl-clipboard"
            )
            yield Hint(
                "the clipboard",
                "reading and writing the clipboard, and asserting on what "
                "an application copied",
                f"{installer} {clipboard_package}" if installer else None,
                packages=clipboard_package,
            )
    # Or python-xlib, which drives XTest in-process as xdotool does.
    injects_in_process = (environment.uinput_writable and environment.has_evdev) or (
        environment.has_xlib and environment.session_type is SessionType.X11
    )
    # A family that names no input packages at all is saying this
    # distribution ships none -- measured on KaOS, which has neither
    # wtype, xdotool, ydotool nor evdev in any repository. The branches
    # below still name the right *tool* for the session, because that is
    # what a reader goes looking for, but offering an install command for a
    # package the repository has not got reads as authoritative and wastes
    # their time. Distinguished from an *unrecognized* distribution, where
    # `family` is empty and there is simply nothing known either way.
    packages_no_input_tool = "input" in family and not family["input"]
    # ydotool is ranked last in tools.py precisely because it is
    # keymap-unsafe; recommending it unconditionally here contradicts
    # that ranking on any desktop that has a better option. xdotool
    # (X11, via XTest) and wtype (wlroots, typing only) are both
    # ordinarily packaged, unlike wdotool below.
    #
    # X11 and not XWayland, deliberately -- the one place in this
    # package where that narrowing is not about capture. Discovery does
    # accept xdotool under XWayland (it carries a real X connection, and
    # it outranks ydotool), so this recommends a tool less than the
    # composite would use. That is the point: on a Wayland session
    # xdotool reaches only the X clients, so recommending it to someone
    # who has no input path at all would hand them one that silently
    # ignores every native Wayland window. ydotool is keymap-unsafe but
    # reaches everything, and the hint says so.
    input_package: str | None
    if environment.session_type is SessionType.X11:
        input_package = "xdotool"
        ydotool_is_last_resort = False
    elif environment.compositor is Compositor.WLROOTS:
        input_package = "wtype"
        ydotool_is_last_resort = False
    else:
        # Same fallback as capture: on an unrecognized distribution
        # there is no package name to give, but ydotool is still the
        # tool to go looking for -- naming it beats naming nothing.
        input_package = family.get("input") or "ydotool"
        ydotool_is_last_resort = True
    # On the X11/wlroots branches, a genuinely better, ordinarily-packaged
    # tool is being named, so "is *that one* already present" is the right
    # question -- checked against "is anything at all on PATH", a real X11
    # session with only ydotool installed (present, but keymap-unsafe and
    # needing /dev/uinput) used to pass and get no hint at all, even though
    # xdotool, which needs neither uinput nor its permissions, was one
    # apt-get away. Confirmed live on Ubuntu 24.04/Xfce.
    #
    # The fallback branch is different: there is no better packaged
    # alternative to name (wdotool exists but "no distribution packages
    # it yet"), so any already-present tool -- even a hypothetical one a
    # test pins that is not literally "ydotool" -- is the same "nothing to
    # suggest" case the original bare `not environment.input_tools` meant.
    already_adequate = (
        bool(environment.input_tools)
        if ydotool_is_last_resort
        else input_package in environment.input_tools
    )
    if not already_adequate and not injects_in_process:
        input_command = (
            f"{installer} {input_package}"
            if installer and input_package and not packages_no_input_tool
            else None
        )
        yield Hint(
            "input injection",
            "moving the pointer and typing"
            + (
                ". Both routes below go through /dev/uinput, so typed text "
                "follows the session's keyboard layout"
                if ydotool_is_last_resort
                else ""
            ),
            input_command,
            packages=input_package,
        )
        # xdotool and wtype need no /dev/uinput access at all -- only the
        # ydotool/uinput path this hint exists for does. And skip this one
        # when the device is already writable: what's missing there is
        # python-evdev, not group membership, and telling someone to
        # usermod/newgrp for a permission they already have is a dead end.
        # ...and only where there is an 'input' group to join. FreeBSD has
        # /dev/uinput (root:wheel 0600) and no such group, so this used to
        # tell a reader to join a group that does not exist, then follow it
        # with a udev rule for a system that has no udev. Read off the
        # environment rather than probed here, because hints_for is pure.
        if (
            ydotool_is_last_resort
            and not environment.uinput_writable
            and environment.has_input_group
        ):
            yield Hint(
                "membership of the 'input' group",
                "/dev/uinput is root-only by default. Groups are set at "
                "login and inherited, so a new terminal is not enough -- run "
                "`newgrp input` for the current shell, or log out and back "
                "in for the session. On some distributions (Fedora included) "
                "the group is necessary but not sufficient -- see below",
                f"sudo usermod -aG input {os.environ.get('USER', '$USER')}",
            )


_WIDTH = 78
"""Wrap column for a hint's prose. Fixed rather than read from the terminal:
`doctor` output is routinely pasted into bug reports and issue comments, and
a report that reflows to whatever width the reporter's terminal happened to
be is harder to read than one that is always the same shape."""


def _wrap(text: str, indent: str = "  ") -> str:
    """Wrap one hint's prose to `_WIDTH`, indenting every line.

    Long-standing readability problem this fixes: each hint was emitted as
    one unbroken line, and the richer ones ran to several hundred
    characters -- a wall of text in any terminal.

    Continuation lines are indented four spaces past `indent` so the
    component name at the start of the first line stays scannable when
    several hints are listed together.
    """
    return textwrap.fill(
        text,
        width=_WIDTH,
        initial_indent=indent,
        subsequent_indent=indent + "    ",
        # A hint names commands, flags and paths (`niri msg`, `pip install
        # 'pyguitest[x11]'`, /dev/uinput). Breaking those apart would turn
        # something the reader is meant to copy into two half-lines.
        break_long_words=False,
        break_on_hyphens=False,
    )


def advice(
    environment: Environment,
    distro: str | None = None,
    capabilities: CapabilitySet | None = None,
    toolkit_accessibility: bool | None = None,
    extension_state: str | None = None,
    hints: Iterable[Hint] | None = None,
    a11y_bus: bool | None = None,
) -> str:
    """Render the hints as text, or say that nothing is missing.

    `toolkit_accessibility`, `extension_state` and `a11y_bus` are threaded
    through rather than probed -- see hints_for.

    `hints` hands over an already-computed `hints_for(...)` result and skips
    probing again. The bare `pyguitest` report gates its hints section on
    that same list, and when the gate and this renderer each ran their own
    `hints_for` with hand-copied argument lists -- grown one parameter at a
    time -- updating one call but not the other made the two disagree: a
    hints section whose body said nothing was missing, or a "nothing to
    install" branch taken while a hint existed. One computed list, passed
    through, cannot.
    """
    found = (
        list(hints)
        if hints is not None
        else list(
            hints_for(
                environment,
                distro,
                capabilities=capabilities,
                toolkit_accessibility=toolkit_accessibility,
                extension_state=extension_state,
                a11y_bus=a11y_bus,
            )
        )
    )
    if not found:
        return "Nothing missing: every capability this desktop can offer is available."

    lines = ["To unlock more capabilities:"]
    for hint in found:
        lines.append("\n" + _wrap(f"{hint.component} -- {hint.why}"))
        # Blank line first: now that the prose above wraps to several
        # indented lines, a command at the same indent reads as one more
        # sentence rather than as the thing to run.
        if hint.command:
            lines.append(f"\n      {hint.command}")
        elif hint.installable:
            if hint.packages:
                lines.append(
                    f"\n      ({hint.packages} -- install through your distribution)"
                )
            else:
                lines.append("\n      (install it through your distribution)")
    # The "input" group hint only appears alongside the uinput/ydotool
    # recommendation (xdotool and wtype need no /dev/uinput access), so its
    # presence is the signal that this caveat -- specific to that path -- applies.
    if any(h.component == "membership of the 'input' group" for h in found):
        lines.append(
            "\n  For input, python3-evdev needs no daemon -- pyguitest drives"
            "\n  /dev/uinput itself. ydotool is the alternative, and needs "
            "ydotoold running."
            "\n  Neither is keymap-safe. The only keymap-safe option on GNOME "
            "is wdotool,"
            "\n  which no distribution packages yet: "
            "https://github.com/cushycush/wdotool"
        )
        # Joining the group does nothing if the device node grants that
        # group nothing, which is the Fedora default (root:root 0600) --
        # a silent dead end: `id -nG` looks right, the group is real, and
        # every write still fails. Checked and reported here rather than
        # left for the user to discover.
        lines.append(
            "\n  Check the device node itself, not just the group:"
            "\n      ls -l /dev/uinput      # want: crw-rw---- root input"
            "\n  If it is root:root 0600, the 'input' group grants nothing "
            "and a"
            "\n  udev rule is needed as well:"
            '\n      echo \'KERNEL=="uinput", GROUP="input", MODE="0660", '
            'OPTIONS+="static_node=uinput"\' \\'
            "\n          | sudo tee /etc/udev/rules.d/99-uinput.rules"
            "\n      sudo udevadm control --reload-rules"
            "\n  That applies from the next boot; for the running node now:"
            "\n      sudo chgrp input /dev/uinput && sudo chmod g+rw /dev/uinput"
        )
    if any(h.component == "AT-SPI" for h in found):
        lines.append(
            "\n  Then, for AT-SPI:  pip install 'pyguitest[atspi]'"
            "\n  (from a checkout:  pip install '.[atspi]')"
        )
    return "\n".join(lines)
